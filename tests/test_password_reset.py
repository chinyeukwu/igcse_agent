"""
Forgotten passwords: who gets a link, what it can do, and when it stops working.
Email is captured, so nothing is sent.

Run: python tests/test_password_reset.py
"""

import os
import re
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from test_support import use_temp_database, unique_suffix

use_temp_database()

os.environ["SENDER_EMAIL"] = "tutor@example.com"
os.environ["SENDER_PASSWORD"] = "not-a-real-password"

from fastapi.testclient import TestClient

import src.config as config
import src.main as main
from src.auth.password_reset import PasswordResetService
from src.database import get_session
from src.database.models import PasswordReset, User
from src.services.notification_service import EmailNotificationService

passed = 0
failed = 0
client = TestClient(main.app)
emails = []


def capture(self, recipient_email, subject, html_body, text_body=None):
    emails.append({"to": recipient_email, "html": html_body, "text": text_body})
    return True


EmailNotificationService.send_email = capture


def check(label, cond):
    global passed, failed
    if cond:
        passed += 1
        print(f"PASS - {label}")
    else:
        failed += 1
        print(f"FAIL - {label}")


def register():
    name = "reset" + unique_suffix()
    email = f"{name}@example.com"
    r = client.post("/auth/register", json={"username": name, "email": email, "password": "OldPassw0rd", "consent": True})
    assert r.status_code == 201, r.text
    return name, email


def login(name, password):
    return client.post("/auth/login", json={"username": name, "password": password})


def forgot(email, **kwargs):
    emails.clear()
    return client.post("/auth/forgot-password", json={"email": email}, **kwargs)


def token():
    return re.search(r"#reset=([\w-]+)", emails[-1]["text"]).group(1)


def reset(tok, password="NewPassw0rd"):
    return client.post("/auth/reset-password", json={"token": tok, "password": password})


def test_reset():
    name, email = register()
    session = {"Authorization": "Bearer " + login(name, "OldPassw0rd").json()["token"]}
    for _ in range(config.max_login_attempts):
        login(name, "Forgotten1")
    check("too many wrong passwords lock the login", login(name, "OldPassw0rd").status_code == 429)

    r = forgot(email.upper(), headers={"Host": "evil.example"})
    check("the address is matched whatever its capitals", r.status_code == 200 and len(emails) == 1)
    check("the email goes to the stored address", emails[0]["to"] == email)
    check("it includes the username", name in emails[0]["text"] and name in emails[0]["html"])
    check("the link uses the configured address, not the request's",
          f"{config.public_url}/login#reset=" in emails[0]["text"] and "evil" not in str(emails))
    tok = token()
    db = get_session()
    stored = [row.token_hash for row in db.query(PasswordReset).all()]
    db.close()
    check("the token itself is not stored", stored and tok not in stored)

    check("a weak password is refused", reset(tok, "weak").status_code == 400)
    check("an unusably long one is refused", reset(tok, "Aa1" * 100).status_code == 400)
    r = reset(tok)
    check("and the link still works afterwards", r.status_code == 200)
    check("the new password works, and the lockout is lifted", login(name, "NewPassw0rd").status_code == 200)
    check("the old password does not", login(name, "OldPassw0rd").status_code == 401)
    check("existing sessions are signed out", client.get("/api/user/profile", headers=session).status_code == 401)
    check("a link works only once", reset(tok, "Another1Pass").status_code == 400)


def test_nothing_is_revealed():
    name, email = register()
    known, sent = forgot(email), len(emails)
    unknown = forgot(f"nobody{unique_suffix()}@example.com")
    check("unknown addresses get the same reply and no email",
          sent == 1 and not emails and (known.status_code, known.json()) == (unknown.status_code, unknown.json()))
    db = get_session()
    db.query(User).filter_by(username=name).update({"is_active": False})
    db.commit()
    db.close()
    forgot(email)
    check("closed accounts get no email", not emails)
    check("a made-up link is refused", reset("made-up").status_code == 400)


def test_links_stop_working():
    name, email = register()
    tokens = []
    for _ in range(PasswordResetService.MAX_ACTIVE_LINKS):
        forgot(email)
        tokens.append(token())
    forgot(email)
    check("repeated requests stop sending email", not emails)
    reset(tokens[0])
    check("using one link cancels the others", reset(tokens[1], "Another1Pass").status_code == 400)

    forgot(email)
    tok = token()
    headers = {"Authorization": "Bearer " + login(name, "NewPassw0rd").json()["token"]}
    r = client.patch("/api/user/profile", headers=headers,
                     json={"password": "Changed1Pass", "current_password": "NewPassw0rd"})
    check("changing the password in the profile cancels links",
          r.status_code == 200 and reset(tok).status_code == 400)

    forgot(email)
    tok = token()
    db = get_session()
    db.query(PasswordReset).update({"expires_at": datetime.utcnow() - timedelta(seconds=1)})
    db.commit()
    check("an expired link is refused", reset(tok).status_code == 400)
    forgot(email)
    check("expired links are cleaned up", len(emails) == 1 and db.query(PasswordReset).count() == 1)
    db.close()


def test_simultaneous_use():
    if not os.getenv("TEST_DATABASE_URL"):
        print("SKIP - simultaneous use (needs PostgreSQL)")
        return
    _, email = register()
    forgot(email)
    tok = token()
    with ThreadPoolExecutor(5) as pool:
        codes = sorted(r.status_code for r in pool.map(lambda i: reset(tok, f"Parallel{i}Pass"), range(5)))
    check(f"of five simultaneous uses, one succeeds {codes}", codes == [200, 400, 400, 400, 400])


def test_email_not_set_up():
    _, email = register()
    password = os.environ.pop("SENDER_PASSWORD")
    check("without email settings the user is told", forgot(email).status_code == 503)
    os.environ["SENDER_PASSWORD"] = password


if __name__ == "__main__":
    for test in (test_reset, test_nothing_is_revealed, test_links_stop_working,
                 test_simultaneous_use, test_email_not_set_up):
        print(f"\n-- {test.__name__}")
        test()
    print(f"\nResult: {passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
