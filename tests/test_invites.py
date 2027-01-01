"""
Invite-only sign-up: who can create an account, when a code stops working, who
can manage codes, and creating the first admin from the command line.

Run: python tests/test_invites.py
"""

import os
import sys
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))

from test_support import use_temp_database, unique_suffix

use_temp_database()

from fastapi.testclient import TestClient

import scripts.create_admin as create_admin
import src.config as config
import src.main as main
from src.database import get_session
from src.database.models import InviteCode, User

config.invite_only = True

passed = 0
failed = 0
client = TestClient(main.app)


def check(label, cond):
    global passed, failed
    if cond:
        passed += 1
        print(f"PASS - {label}")
    else:
        failed += 1
        print(f"FAIL - {label}")


def register(code=None, name=None):
    name = name or "invite" + unique_suffix()
    return client.post("/auth/register", json={
        "username": name, "email": f"{name}@example.com", "password": "Passw0rd1", "invite_code": code, "consent": True})


def login(name, password="Passw0rd1"):
    r = client.post("/auth/login", json={"username": name, "password": password})
    return {"Authorization": "Bearer " + r.json()["token"]} if r.status_code == 200 else None


def run_create_admin(args, *passwords):
    """Run the command with typed passwords; returns its exit code."""
    answers = iter(passwords)
    create_admin.getpass = lambda prompt: next(answers)
    sys.argv = ["create_admin", *args]
    return create_admin.main()


def test_create_admin():
    name = "boss" + unique_suffix()
    check("a new admin needs an email", run_create_admin([name]) == 1)
    args = [name, "--email", f"{name}@example.com"]
    check("a weak password is refused", run_create_admin(args, "weak") == 1)
    check("so are two different ones", run_create_admin(args, "Passw0rd1", "Passw0rd2") == 1)
    check("refusals create nothing", login(name) is None)
    check("the first admin can be created without an invite", run_create_admin(args, "Passw0rd1", "Passw0rd1") == 0)
    admin = login(name)
    check("and can open the admin panel", client.get("/admin/invites", headers=admin).status_code == 200)

    for _ in range(config.max_login_attempts):
        login(name, "Forgotten1")
    check("an existing admin can set a new password",
          run_create_admin([name], "Changed1Pass", "Changed1Pass") == 0)
    check("which signs out old sessions", client.get("/admin/invites", headers=admin).status_code == 401)
    admin = login(name, "Changed1Pass")
    check("and lifts a lockout", admin is not None)
    return admin


def invite(admin, **body):
    r = client.post("/admin/invites", headers=admin, json=body)
    assert r.status_code == 201, r.text
    return r.json()["invite"]


def uses(invite_id):
    db = get_session()
    try:
        return db.get(InviteCode, invite_id).use_count
    finally:
        db.close()


def test_sign_up(admin):
    check("the login page is told to ask for a code", client.get("/auth/signup-info").json() == {"invite_required": True})
    check("no code, no account", register().status_code == 403)
    check("a made-up code is refused", register("AAAA-BBBB-CCCC").status_code == 403)

    one = invite(admin, label="Zara")
    name = "invite" + unique_suffix()
    r = register(f" {one['code'].lower().replace('-', ' ')} ", name)
    check("a code works however it is typed", r.status_code == 201)
    db = get_session()
    check("it creates a student, not an admin", db.query(User).filter_by(username=name).one().role == "student")
    check("a single-use code works once", register(one["code"]).status_code == 403)

    two = invite(admin, max_uses=2)
    check("a taken username is refused", register(two["code"], name).status_code == 400)
    check("without using up the invite", uses(two["id"]) == 0)
    check("a stranger cannot find out which usernames exist", register("WRONG", name).status_code == 403)
    check("a code for two works twice", [register(two["code"]).status_code for _ in range(3)] == [201, 201, 403])

    old = invite(admin)
    db.query(InviteCode).filter_by(id=old["id"]).update({"expires_at": datetime.utcnow() - timedelta(seconds=1)})
    db.commit()
    db.close()
    check("an expired code is refused", register(old["code"]).status_code == 403)
    states = {i["id"]: i["state"] for i in client.get("/admin/invites", headers=admin).json()["invites"]}
    check("the list shows used and expired codes",
          (states[one["id"]], states[two["id"]], states[old["id"]]) == ("used", "used", "expired"))

    gone = invite(admin)
    check("a code can be cancelled", client.delete(f"/admin/invites/{gone['id']}", headers=admin).status_code == 200)
    check("and then stops working", register(gone["code"]).status_code == 403)
    check("cancelling twice says so", client.delete(f"/admin/invites/{gone['id']}", headers=admin).status_code == 404)
    return login(name)


def test_only_admins(admin, student):
    target = invite(admin)
    for who, headers, code in (("students", student, 403), ("strangers", {}, 401)):
        got = {client.get("/admin/invites", headers=headers).status_code,
               client.post("/admin/invites", headers=headers, json={}).status_code,
               client.delete(f"/admin/invites/{target['id']}", headers=headers).status_code}
        check(f"{who} cannot manage invites", got == {code})
    bad = [client.post("/admin/invites", headers=admin, json=b).status_code
           for b in ({"max_uses": 0}, {"max_uses": 501}, {"expires_in_days": 0}, {"label": "x" * 101})]
    check("out-of-range settings are refused", bad == [422] * 4)


def test_simultaneous_use(admin):
    if not os.getenv("TEST_DATABASE_URL"):
        print("SKIP - simultaneous use (needs PostgreSQL)")
        return
    code = invite(admin, max_uses=2)["code"]
    # Separate event loops, so the requests really overlap.
    with ThreadPoolExecutor(6) as pool:
        codes = sorted(r.status_code for r in pool.map(lambda _: register(code), range(6)))
    check(f"six people sharing a code for two: two get in {codes}", codes == [201] * 2 + [403] * 4)


def test_pages_are_not_stale():
    paths = ("/login", "/admin", "/static/auth.js")
    check("browsers check for updated pages",
          all(client.get(p).headers.get("cache-control") == "no-cache" for p in paths))


def test_open_sign_up():
    config.invite_only = False
    check("INVITE_ONLY=false opens sign-up", register().status_code == 201
          and client.get("/auth/signup-info").json() == {"invite_required": False})
    config.invite_only = True


if __name__ == "__main__":
    print("\n-- create admin")
    admin_headers = test_create_admin()
    print("\n-- sign-up")
    student_headers = test_sign_up(admin_headers)
    print("\n-- permissions")
    test_only_admins(admin_headers, student_headers)
    test_simultaneous_use(admin_headers)
    test_pages_are_not_stale()
    test_open_sign_up()
    print(f"\nResult: {passed} passed, {failed} failed")
    sys.exit(1 if failed else 0)
