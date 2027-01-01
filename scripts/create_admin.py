"""
Create an admin, or make an existing account an admin with a new password.

Usage (from the repo root):
    python -m scripts.create_admin USERNAME --email you@example.com
    python -m scripts.create_admin EXISTING_USERNAME

A new server has no accounts and sign-up needs an invite, so its first admin is
made here. It is also the way back in for an admin who cannot get a reset email.
Uses the database in DATABASE_URL, or the local SQLite file.
"""

import argparse
import sys
from getpass import getpass

from src.auth import UserService, hash_password, validate_password_strength
from src.auth.password_reset import PasswordResetService
from src.database import get_db_manager, get_session, init_database
from src.database.models import LoginFailure, Session, User


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("username")
    parser.add_argument("--email", help="needed for a new account")
    args = parser.parse_args()

    init_database()
    db = get_session()
    try:
        print("Database:", "PostgreSQL" if get_db_manager().is_postgres else "local SQLite file")
        user = db.query(User).filter_by(username=args.username).first()
        if user is None and not args.email:
            print(f"There is no account called {args.username}. To create it, add --email.")
            return 1
        if user is None and not args.username.isalnum():
            print("A username can only contain letters and numbers.")
            return 1
        print(f"{'Updating' if user else 'Creating'} {args.username}. The password does not show as you type.")
        password = getpass("New password: ")
        strong, error = validate_password_strength(password)
        if not strong:
            print(error)
            return 1
        if password != getpass("Type it again: "):
            print("The two passwords do not match. Nothing was changed.")
            return 1

        if user is None:
            ok, error, user = UserService.register_user(db, args.username, args.email, password)
            if not ok:
                print(error)
                return 1
        else:
            user.password_hash = hash_password(password)
            PasswordResetService.revoke(db, user.id)
            db.query(Session).filter_by(user_id=user.id).delete(synchronize_session=False)
            db.query(LoginFailure).filter_by(username=user.username).delete(synchronize_session=False)
        user.role = "admin"
        user.is_active = True
        db.commit()
        print(f"Done. {user.username} is an admin and can sign in now.")
        return 0
    finally:
        db.close()


if __name__ == "__main__":
    sys.exit(main())
