"""
PostgreSQL support: URLs, migrations, pooling, and copying data from SQLite.

The database checks need a server and are skipped without one:

    TEST_DATABASE_URL=postgresql://user:password@host/postgres python tests/test_postgres.py

With that variable set, every other suite runs on PostgreSQL too. Each run
creates its own database and drops it afterwards.
"""

import os
import subprocess
import sys
import tempfile
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from test_support import use_temp_database, unique_suffix

use_temp_database()

from sqlalchemy import create_engine, text
from sqlalchemy.orm import Session

import src.config as config
import src.database as database
from src.database.db_init import DatabaseManager, get_db_manager, postgres_url
from src.database.models import AIUsage, Base, PaperQuestion, User

ON_POSTGRES = bool(os.getenv("TEST_DATABASE_URL"))
passed = 0
failed = 0


def check(label, cond):
    global passed, failed
    if cond:
        passed += 1
        print(f"PASS - {label}")
    else:
        failed += 1
        print(f"FAIL - {label}")


def raises(kind, action):
    try:
        action()
    except kind:
        return True
    return False


def make_user(db, name=None):
    name = name or "pg" + unique_suffix()
    user = User(username=name, email=f"{name}@example.com", password_hash="x")
    db.add(user)
    db.commit()
    return user.id


def test_urls():
    for scheme in ("postgres", "postgresql"):
        url = postgres_url(f"{scheme}://u:secret@h:5432/d?sslmode=require")
        check(f"{scheme}:// uses the installed driver and keeps its options",
              url.drivername == "postgresql+psycopg" and url.query["sslmode"] == "require")
    check("other databases are refused", raises(ValueError, lambda: postgres_url("mysql://h/d")))

    original_url, original_path = config.database_url, os.environ.get("IGCSE_DB_PATH")
    try:
        config.database_url = "postgresql://u:secret@h/d"
        os.environ["IGCSE_DB_PATH"] = ":memory:"
        check("IGCSE_DB_PATH keeps tests off a configured server", not DatabaseManager().is_postgres)
        del os.environ["IGCSE_DB_PATH"]
        manager = DatabaseManager()
        check("DATABASE_URL selects PostgreSQL", manager.is_postgres)
        check("the loggable location hides the password", "secret" not in manager.db_path)
        config.database_url = ""
        original_file = config.database_path
        config.database_path = os.path.join(tempfile.gettempdir(), "custom.db")
        check("DATABASE_PATH is honoured", DatabaseManager().db_path == config.database_path)
        config.database_path = original_file
    finally:
        config.database_url = original_url
        os.environ.pop("IGCSE_DB_PATH", None)
        if original_path is not None:
            os.environ["IGCSE_DB_PATH"] = original_path


def test_questions_come_from_the_database():
    from src.quiz.quiz_generator import QuizGenerator
    db = database.get_session()
    db.add(PaperQuestion(paper_code="4ma1", paper_number=1, subject="Maths", question_number=1,
                         question_text="Solve x + 1 = 2", source_filename="f.pdf", marks_total=3,
                         options_json='{"command_word": "solve"}'))
    db.commit()
    db.close()
    questions = QuizGenerator._pearson_questions_from_database()
    check("quiz generation can read the question bank", questions == {
        "maths": [{"question_text": "Solve x + 1 = 2", "command_word": "solve", "marks": 3}]})


def test_readiness():
    from fastapi.testclient import TestClient
    import src.main as main
    client = TestClient(main.app)
    check("/ready is 200 with a database", client.get("/ready").status_code == 200)
    manager = get_db_manager()
    manager.ping = lambda: (_ for _ in ()).throw(RuntimeError("secret detail"))
    r = client.get("/ready")
    check("/ready is 503 without one, and gives no detail",
          r.status_code == 503 and "secret" not in r.text)
    check("/health does not depend on the database", client.get("/health").status_code == 200)
    del manager.ping


def test_migrations():
    from alembic.autogenerate import compare_metadata
    from alembic.migration import MigrationContext
    manager = get_db_manager()
    with manager.engine.connect() as connection:
        context = MigrationContext.configure(connection, opts={"compare_type": True})
        difference = compare_metadata(context, Base.metadata)
    check(f"migrations match the models {difference or ''}", difference == [])
    with ThreadPoolExecutor(3) as pool:
        list(pool.map(lambda _: manager.init_db(), range(3)))
    check("instances starting together migrate safely", True)


def test_parallel_quota():
    from src.security.usage_limits import AIQuota
    db = database.get_session()
    user_id = make_user(db)
    original, config.ai_daily_request_limit = config.ai_daily_request_limit, 5

    def consume(_):
        session = database.get_session()
        try:
            return AIQuota.try_consume(session, user_id)
        finally:
            session.close()

    try:
        with ThreadPoolExecutor(10) as pool:
            allowed = sum(pool.map(consume, range(30)))
        used = db.query(AIUsage).filter_by(user_id=user_id).one().request_count
    finally:
        config.ai_daily_request_limit = original
        db.close()
    check(f"parallel requests cannot pass the daily limit ({allowed})", allowed == used == 5)


def test_waiting_for_claude_frees_the_connection():
    """With a single connection, the app must stay usable during a slow quiz."""
    from fastapi.testclient import TestClient
    import src.main as main
    from src.quiz.quiz_generator import QuizGenerator

    started, finish = threading.Event(), threading.Event()

    def slow(cls, **kwargs):
        started.set()
        finish.wait(8)
        return True, [{"question": "q"}], ""

    original = QuizGenerator.generate_quiz
    QuizGenerator.generate_quiz = classmethod(slow)
    manager = get_db_manager()
    with TestClient(main.app) as client:
        name = "pg" + unique_suffix()
        client.post("/auth/register", json={"username": name, "email": f"{name}@example.com", "password": "Passw0rd1", "consent": True})
        token = client.post("/auth/login", json={"username": name, "password": "Passw0rd1"}).json()["token"]
        headers = {"Authorization": f"Bearer {token}"}
        for path in ("/quiz/generate", "/quiz/attempt/start"):
            started.clear()
            finish.clear()
            with ThreadPoolExecutor(1) as pool:
                future = pool.submit(client.post, path, json={"subject": "maths", "question_count": 3}, headers=headers)
                started.wait(5)
                held = manager.engine.pool.checkedout()
                finish.set()
                code = future.result().status_code
            check(f"{path} holds no connection while waiting ({held} held)", held == 0 and code < 300)
    QuizGenerator.generate_quiz = original


def test_copy_from_sqlite():
    from src.database.db_init import close_database
    folder = tempfile.mkdtemp(prefix="igcse-copy-")
    source = Path(folder) / "source.db"
    engine = create_engine(f"sqlite:///{source.as_posix()}")
    Base.metadata.create_all(engine)
    with Session(engine) as db:
        make_user(db, "copied")
        db.add(PaperQuestion(id=40, paper_code="4ma1", paper_number=1, subject="Maths", question_number=1,
                             question_text="Prove it’s √2", source_filename="f.pdf"))
        db.commit()
    engine.dispose()

    server = postgres_url(os.environ["TEST_DATABASE_URL"])
    name = f"igcse_test_{unique_suffix()}"
    admin = create_engine(server, isolation_level="AUTOCOMMIT")
    with admin.connect() as connection:
        connection.execute(text(f"CREATE DATABASE {name}"))
    url = server.set(database=name)
    env = {**os.environ, "DATABASE_URL": url.render_as_string(hide_password=False)}

    def run(*args):
        return subprocess.run(
            [sys.executable, "-m", "scripts.copy_sqlite_to_postgres", "--source", str(source), *args],
            env=env, capture_output=True, text=True, cwd=Path(__file__).parent.parent)

    target = create_engine(url)
    try:
        first = run("--questions-only")
        with Session(target) as db:
            row = db.query(PaperQuestion).one()
            check(f"questions are copied {first.stderr[-300:]}", first.returncode == 0 and row.question_text == "Prove it’s √2")
            check("accounts are not copied with --questions-only", db.query(User).count() == 0)
            db.add(PaperQuestion(paper_code="new", paper_number=1, subject="Maths", question_number=2,
                                 question_text="q", source_filename="f"))
            db.commit()
            check("new rows get ids after the copied ones", db.query(PaperQuestion).filter_by(paper_code="new").one().id == 41)
        second = run()
        with Session(target) as db:
            check("a table with rows is refused and nothing is copied",
                  second.returncode != 0 and "Nothing was copied" in second.stderr and db.query(User).count() == 0)
    finally:
        target.dispose()
        with admin.connect() as connection:
            connection.execute(text(f"DROP DATABASE {name} WITH (FORCE)"))
        admin.dispose()
        source.unlink()
        os.rmdir(folder)


def main():
    tests = [test_urls, test_questions_come_from_the_database, test_readiness]
    if ON_POSTGRES:
        tests += [test_migrations, test_parallel_quota, test_waiting_for_claude_frees_the_connection, test_copy_from_sqlite]
    else:
        print("SKIP - PostgreSQL server checks (TEST_DATABASE_URL not set)")
    for test in tests:
        print(f"\n-- {test.__name__}")
        test()
    print(f"\nResult: {passed} passed, {failed} failed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
