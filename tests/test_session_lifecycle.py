"""
Database sessions are scoped to a request and always closed.

Every endpoint in src/main.py used to open a session with
`db_session = get_session()` inside a `try:` with no `finally`, so each request
leaked a Session. The engine uses a StaticPool over a single SQLite
connection, so the damage was not pool exhaustion but transactions left open
on that one shared connection: stale reads and lock contention under load.

get_current_user opened a *second* session and returned the User bound to it,
which is why this could not be fixed by adding a close() to each endpoint -
endpoints read current_user.id/.role/.created_at long after, and those reads
only worked because that session had been leaked. Both now take the same
get_db_session dependency, which FastAPI caches per request.

These tests drive the real app through TestClient with a tracking session
factory, and assert on what actually happened: how many sessions a request
opened, and whether each was closed.

Run: python tests/test_session_lifecycle.py
"""

import re
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

# Run against a throwaway database, never the development one.
from test_support import use_temp_database, unique_suffix

use_temp_database()

import src.database as src_database
import src.database.db_init as db_init
from fastapi.testclient import TestClient

import src.main as main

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


class SessionTracker:
    """Wraps get_session so every session's close() is observable."""

    def __init__(self):
        self.records = []
        self._real = db_init.get_session

    def install(self):
        # Both bindings: get_db_session resolves db_init's global, while
        # `from src.database import get_session` reads the package attribute.
        db_init.get_session = self._make
        src_database.get_session = self._make
        return self

    def remove(self):
        db_init.get_session = self._real
        src_database.get_session = self._real

    def _make(self):
        session = self._real()
        record = {"session": session, "closed": False}
        original_close = session.close

        def close(*args, **kwargs):
            record["closed"] = True
            return original_close(*args, **kwargs)

        session.close = close
        self.records.append(record)
        return session

    def reset(self):
        self.records = []

    @property
    def opened(self):
        return len(self.records)

    @property
    def all_closed(self):
        return all(r["closed"] for r in self.records)

    @property
    def leaked(self):
        return sum(1 for r in self.records if not r["closed"])


tracker = SessionTracker().install()
client = TestClient(main.app)


def register_and_login():
    """Create a user through the API and return its auth token."""
    # The register endpoint requires an alphanumeric username, so no separator.
    username = "session" + unique_suffix()
    password = "TestPassword123"
    r = client.post("/auth/register", json={
        "username": username, "email": f"{username}@example.com",
        "password": password, "full_name": "Session Probe", "consent": True,
    })
    assert r.status_code in (200, 201), r.text
    r = client.post("/auth/login", json={"username": username, "password": password})
    assert r.status_code == 200, r.text
    return r.json()["token"]


TOKEN = register_and_login()
AUTH = {"Authorization": f"Bearer {TOKEN}"}


# ------------------------------------------------------------- the leak

def test_requests_close_their_sessions():
    cases = [
        ("GET /api/user/profile", lambda: client.get("/api/user/profile", headers=AUTH)),
        ("GET /quiz/statistics", lambda: client.get("/quiz/statistics", headers=AUTH)),
        ("GET /quiz/history", lambda: client.get("/quiz/history", headers=AUTH)),
        ("POST /auth/logout", lambda: client.post("/auth/logout", headers=AUTH)),
    ]
    for label, call in cases:
        tracker.reset()
        response = call()
        check(f"{label} succeeded", response.status_code == 200)
        check(f"{label} opened at least one session", tracker.opened >= 1)
        check(f"{label} leaked no sessions ({tracker.leaked} of {tracker.opened})",
              tracker.all_closed)


def test_one_session_per_request():
    """get_current_user and the endpoint must share a single session."""
    token = register_and_login()
    auth = {"Authorization": f"Bearer {token}"}

    tracker.reset()
    response = client.get("/api/user/profile", headers=auth)
    check("authenticated request succeeded", response.status_code == 200)
    check(f"exactly one session per request (opened {tracker.opened})",
          tracker.opened == 1)


def test_current_user_attributes_are_readable():
    """
    The regression a naive fix would introduce: closing the auth session while
    endpoints still read lazy attributes off the User it returned.
    """
    token = register_and_login()
    auth = {"Authorization": f"Bearer {token}"}

    response = client.get("/api/user/profile", headers=auth)
    check("profile endpoint returns 200, not DetachedInstanceError",
          response.status_code == 200)
    if response.status_code == 200:
        user = response.json().get("user", {})
        # These are read off current_user inside the handler, after the
        # dependency returned - the exact reads a detached User would break.
        check("profile includes username read from the ORM user",
              bool(user.get("username")))
        check("profile includes created_at read from the ORM user",
              "created_at" in user)


def test_failed_requests_close_sessions():
    """A rejected request must not leak the session it opened."""
    tracker.reset()
    response = client.get("/api/user/profile",
                          headers={"Authorization": "Bearer " + "0" * 64})
    check("invalid token is rejected", response.status_code == 401)
    check(f"rejected request leaked no sessions ({tracker.leaked} of {tracker.opened})",
          tracker.all_closed)

    tracker.reset()
    response = client.get("/quiz/detail/999999", headers=AUTH)
    check("missing resource returns an error status", response.status_code >= 400)
    check(f"error path leaked no sessions ({tracker.leaked} of {tracker.opened})",
          tracker.all_closed)


def test_many_requests_do_not_accumulate():
    tracker.reset()
    for _ in range(15):
        client.get("/quiz/statistics", headers=AUTH)
    check(f"15 requests opened 15 sessions (opened {tracker.opened})",
          tracker.opened == 15)
    check(f"15 requests leaked none ({tracker.leaked} still open)",
          tracker.all_closed)


# ------------------------------------------------------------ regression

def test_no_unscoped_sessions_in_main():
    """
    src/main.py must not call get_session() directly again - that is the
    pattern that leaked. Endpoints take Depends(get_db_session) instead.
    """
    text = (Path(__file__).parent.parent / "src" / "main.py").read_text(encoding="utf-8")
    offenders = [
        i for i, line in enumerate(text.splitlines(), 1)
        if re.search(r"(?<!db_)get_session\(\)", line)
    ]
    check("no endpoint calls get_session() directly"
          + (f" (lines: {offenders})" if offenders else ""),
          offenders == [])

    endpoints = text.count("db_session: DBSession = Depends(get_db_session)")
    check(f"every session user takes the dependency ({endpoints} found)",
          endpoints >= 54)


def test_scheduler_closes_what_it_opens():
    """
    The scheduler jobs run on a background thread, so they cannot use the
    request dependency - they must close their own session, but only when
    they created it.
    """
    from src.services.notification_scheduler import NotificationScheduler

    scheduler = NotificationScheduler()

    tracker.reset()
    scheduler.send_daily_digests()
    check(f"daily digest closed the session it opened ({tracker.leaked} leaked)",
          tracker.opened >= 1 and tracker.all_closed)

    tracker.reset()
    scheduler.send_weekly_summaries()
    check(f"weekly summary closed the session it opened ({tracker.leaked} leaked)",
          tracker.opened >= 1 and tracker.all_closed)

    # A caller-supplied session must be left open - it belongs to the caller.
    tracker.reset()
    borrowed = db_init.get_session()
    scheduler.send_daily_digests(db=borrowed)
    check("a caller-supplied session is not closed by the job",
          tracker.records[0]["closed"] is False)
    borrowed.close()


def main_():
    print("=" * 62)
    print("SESSION LIFECYCLE TESTS")
    print("=" * 62)

    for test in (
        test_requests_close_their_sessions,
        test_one_session_per_request,
        test_current_user_attributes_are_readable,
        test_failed_requests_close_sessions,
        test_many_requests_do_not_accumulate,
        test_no_unscoped_sessions_in_main,
        test_scheduler_closes_what_it_opens,
    ):
        print(f"\n-- {test.__name__}")
        test()

    tracker.remove()
    print("\n" + "=" * 62)
    print(f"Result: {passed} passed, {failed} failed")
    print("=" * 62)
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main_())
