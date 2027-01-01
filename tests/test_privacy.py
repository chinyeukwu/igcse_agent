"""
Personal data: agreeing to the policy, deleting an account completely, deleting
expired records, and the privacy policy page.

Run: python tests/test_privacy.py
"""

import sys
from datetime import date, datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from test_support import use_temp_database, unique_suffix

use_temp_database()

from fastapi.testclient import TestClient
from sqlalchemy import Boolean, Date, DateTime, Float, Integer, func, select

import src.config as config
import src.main as main
import src.privacy as privacy
from src.admin import AdminService
from src.database import get_session
from src.database.models import AdminSettings, Base, Consent, InviteCode, User

passed = 0
failed = 0
client = TestClient(main.app)
TABLES = Base.metadata.tables


def check(label, cond):
    global passed, failed
    if cond:
        passed += 1
        print(f"PASS - {label}")
    else:
        failed += 1
        print(f"FAIL - {label}")


def register(**extra):
    name = "priv" + unique_suffix()
    r = client.post("/auth/register", json={
        "username": name, "email": f"{name}@example.com", "password": "Passw0rd1", "consent": True, **extra})
    return name, r


def login(name):
    r = client.post("/auth/login", json={"username": name, "password": "Passw0rd1"})
    return {"Authorization": "Bearer " + r.json()["token"]} if r.status_code == 200 else None


def student():
    name, r = register()
    return name, r.json()["user"]["id"], login(name)


def remove(headers, password="Passw0rd1"):
    return client.post("/api/user/delete", headers=headers, json={"password": password})


def add_row(db, table, when=None, **known):
    """Insert a row, inventing a value for every required column not given."""
    when = when or datetime.utcnow() + timedelta(hours=1)
    for column in table.columns:
        if column.name in known or column.primary_key:
            continue
        if isinstance(column.type, DateTime):
            known[column.name] = when
        elif column.nullable:
            continue
        elif isinstance(column.type, Date):
            known[column.name] = date(2020, 1, 1)
        elif isinstance(column.type, Boolean):
            known[column.name] = False
        elif isinstance(column.type, (Integer, Float)):
            known[column.name] = 1
        else:
            known[column.name] = unique_suffix()[:column.type.length or 8]
    return db.execute(table.insert().values(**known)).inserted_primary_key[0]


def user_column(table):
    return next((c for c in table.columns for k in c.foreign_keys if k.column.table.name == "users"), None)


def fill_every_table(db, user_id, name):
    """Give a user a row, containing their name where possible, in every table that can hold one."""
    for table in Base.metadata.sorted_tables:
        column = user_column(table)
        if column is None:
            continue
        text = {c.name: name for c in table.columns
                if c.name in ("query_text", "message", "summary", "recipient", "questions_json")}
        row = add_row(db, table, **{column.name: user_id}, **text)
        if table.name == "quiz_attempts":
            add_row(db, TABLES["student_answers"], quiz_attempt_id=row, question_id=None, student_answer=name)
    add_row(db, TABLES["login_failures"], username=name)
    add_row(db, TABLES["admin_settings"], setting_key=f"admin_role_{user_id}", setting_value="true")
    db.commit()


def rows_mentioning(db, user_id, name):
    """Which tables still hold anything about this user."""
    found = set()
    for table in Base.metadata.sorted_tables:
        column = user_column(table)
        for row in db.execute(select(table)).mappings():
            if (column is not None and row[column.name] == user_id) or any(
                    isinstance(v, str) and (name in v or v == f"admin_role_{user_id}") for v in row.values()):
                found.add(table.name)
    return found


def test_consent():
    name, r = register(consent=False)
    check("sign-up is refused without agreement", r.status_code == 400 and login(name) is None)
    db = get_session()
    code = add_row(db, TABLES["invite_codes"], code="ABCDEFGHJKMN", max_uses=1, use_count=0)
    db.commit()
    config.invite_only = True
    register(consent=False, invite_code="ABCDEFGHJKMN")
    check("and does not use up the invite", db.get(InviteCode, code).use_count == 0)
    config.invite_only = False
    name, r = register()
    row = db.query(Consent).filter_by(user_id=r.json()["user"]["id"]).all()
    check("agreement is recorded with the policy version",
          len(row) == 1 and row[0].policy_version == privacy.POLICY_VERSION and row[0].agreed_at is not None)
    db.close()


def test_delete_account():
    (name, user_id, headers), (other, other_id, other_headers) = student(), student()
    db = get_session()
    fill_every_table(db, user_id, name)
    fill_every_table(db, other_id, other)
    before = rows_mentioning(db, user_id, name)
    others = rows_mentioning(db, other_id, other)
    owned = {t.name for t in Base.metadata.sorted_tables if user_column(t) is not None}
    check(f"the test covers every table that can hold user data ({len(before)})",
          before == owned | {"users", "student_answers", "login_failures", "admin_settings"})
    db.rollback()

    check("a wrong password deletes nothing",
          remove(headers, "Wrong1Pass").status_code == 400 and rows_mentioning(db, user_id, name) == before)
    db.rollback()
    check("deleting needs a login", remove({}).status_code == 401)
    check("the right password deletes the account", remove(headers).status_code == 200)
    left = rows_mentioning(db, user_id, name)
    check(f"nothing about the user is left {left or ''}", not left)
    check("other students keep everything", rows_mentioning(db, other_id, other) == others)
    db.rollback()
    check("the session ends and the login is gone",
          client.get("/api/user/profile", headers=headers).status_code == 401 and login(name) is None)

    # SQLite may hand the freed id to the next person who signs up.
    _, next_id, next_headers = student()
    check("the next person to sign up inherits nothing",
          client.get("/admin/users", headers=next_headers).status_code == 403)
    name2, r = register(username=name, email=f"{name}@example.com")
    check("the username and email can be used again", r.status_code == 201)

    def fail(*args, **kwargs):
        raise RuntimeError("database problem")

    original, db.commit = db.commit, fail
    user = db.get(User, other_id)
    try:
        privacy.delete_account(db, user)
    except RuntimeError:
        pass
    db.commit = original
    check("a failure part-way deletes nothing", rows_mentioning(db, other_id, other) == others)
    db.close()


def test_admin_delete():
    (_, boss_id, boss), (name, user_id, headers) = student(), student()
    db = get_session()
    db.query(User).filter_by(id=boss_id).update({"role": "admin"})
    db.commit()

    def act(who, target):
        return client.post(f"/admin/user/{target}/action", headers=who, json={"action": "delete", "reason": None})

    check("students cannot delete others", act(headers, boss_id).status_code == 403)
    check("admin accounts are protected", act(boss, boss_id).status_code == 404 and db.get(User, boss_id) is not None)
    check("an admin can delete a student", act(boss, user_id).status_code == 200)
    check("completely", not rows_mentioning(db, user_id, name))
    db.close()


def test_expired_records():
    name, user_id, headers = student()
    db = get_session()
    old = datetime.utcnow() - timedelta(days=400)
    tables = ("sessions", "password_resets", "login_failures", "offline_cache",
              "audit_logs", "chat_history", "chat_conversations")
    kept = ("quiz_history", "quiz_attempts")

    def counts(names):
        return [db.execute(select(func.count()).select_from(TABLES[n])).scalar() for n in names]

    before = counts(tables)
    for n in tables + kept:
        add_row(db, TABLES[n], when=old, **({"user_id": user_id} if "user_id" in TABLES[n].columns else {}))
    db.commit()
    results = counts(kept)
    privacy.delete_expired()
    db.rollback()
    check("expired records are deleted and current ones kept", counts(tables) == before)
    check("quiz results are kept", counts(kept) == results)
    check("a current login still works", client.get("/api/user/profile", headers=headers).status_code == 200)
    db.close()


def test_policy_page():
    page = client.get("/privacy").text
    check("the page opens without a login, marked as a draft",
          "[contact email]" in page and '<p class="draft" >' in page and "{{" not in page)
    check("it gives the retention periods in use",
          f"{config.chat_retention_days} days, or until" in page and f"<td>{config.audit_log_retention_days} days" in page)
    config.operator_name, config.privacy_email = "Tutor & <Co>", "privacy@example.com"
    config.hosting_details, config.privacy_policy_reviewed = "Example Cloud, Germany", True
    page = client.get("/privacy").text
    check("details are filled in safely", "Tutor &amp; &lt;Co&gt;" in page and "<mark>[" not in page)
    check("the draft notice goes once it is reviewed", '<p class="draft" hidden>' in page)


if __name__ == "__main__":
    for test in (test_consent, test_delete_account, test_admin_delete, test_expired_records, test_policy_page):
        print(f"\n-- {test.__name__}")
        test()
    print(f"\nResult: {passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
