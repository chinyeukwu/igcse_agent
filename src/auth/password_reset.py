"""
Resetting a forgotten password through an emailed link.

The link holds a random single-use token. Only its hash is stored, so someone
who reads the database cannot use it to take over an account.
"""

import hashlib
import html
import logging
import secrets
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy import func
from sqlalchemy.orm import Session as SQLSession

import src.config as config
from src.auth.password_utils import hash_password, validate_password_strength
from src.database.models import LoginFailure, PasswordReset, Session, User
from src.services.notification_service import EmailNotificationService

logger = logging.getLogger(__name__)


def _hash(token: str) -> str:
    # A plain hash is enough: unlike a password, the token cannot be guessed.
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


class PasswordResetService:
    """Creating, emailing and using password reset links."""

    EXPIRY_MINUTES = 60
    MAX_ACTIVE_LINKS = 3  # per account, so nobody can flood a student's inbox

    @staticmethod
    def email_is_configured() -> bool:
        service = EmailNotificationService()
        return bool(service.sender_email and service.sender_password)

    @classmethod
    def send_link(cls, email: str) -> None:
        """
        Email a reset link to the account with this address, if there is one.

        Runs after the response has been sent, with its own database session, so
        neither the reply nor its timing shows whether the address has an account.
        """
        from src.database import get_session

        db = get_session()
        try:
            now = datetime.utcnow()
            db.query(PasswordReset).filter(
                PasswordReset.expires_at <= now).delete(synchronize_session=False)
            outgoing = []
            users = db.query(User).filter(
                func.lower(User.email) == email.strip().lower(), User.is_active.is_(True)).all()
            for user in users:
                if db.query(PasswordReset).filter_by(user_id=user.id).count() >= cls.MAX_ACTIVE_LINKS:
                    logger.warning(f"Password reset limit reached for user {user.id}")
                    continue
                token = secrets.token_urlsafe(32)
                db.add(PasswordReset(user_id=user.id, token_hash=_hash(token),
                                     expires_at=now + timedelta(minutes=cls.EXPIRY_MINUTES)))
                # The stored address, never the one typed into the form.
                outgoing.append((user.id, user.email, user.username, token))
            db.commit()
        except Exception as e:
            db.rollback()
            logger.error(f"Could not create a password reset link: {type(e).__name__}: {e}")
            return
        finally:
            db.close()

        for user_id, address, username, token in outgoing:
            if not cls._send(address, username, token):
                logger.error(f"Password reset email for user {user_id} was not sent")

    @classmethod
    def _send(cls, address: str, username: str, token: str) -> bool:
        # After "#", the token is not sent to servers, so it stays out of their logs.
        link = f"{config.public_url}/login#reset={token}"
        text = (
            f"Hello,\n\nSomeone asked to reset the password for your Agentic AI Tutor account.\n\n"
            f"Your username is: {username}\n\nChoose a new password here:\n{link}\n\n"
            f"The link works once, for {cls.EXPIRY_MINUTES} minutes. If you did not ask for this, "
            f"ignore this email and your password will stay the same.\n"
        )
        body = (
            f"<p>Hello,</p><p>Someone asked to reset the password for your Agentic AI Tutor account.</p>"
            f"<p>Your username is: <strong>{html.escape(username)}</strong></p>"
            f'<p><a href="{html.escape(link)}">Choose a new password</a></p>'
            f"<p>The link works once, for {cls.EXPIRY_MINUTES} minutes. If you did not ask for this, "
            f"ignore this email and your password will stay the same.</p>"
        )
        return EmailNotificationService().send_email(
            address, "Reset your Agentic AI Tutor password", body, text)

    @classmethod
    def reset(cls, db: SQLSession, token: str, new_password: str) -> Optional[str]:
        """Set a new password. Returns an error message, or None on success."""
        # Checked before the link is used up, so a weak password can be corrected.
        is_strong, error = validate_password_strength(new_password)
        if not is_strong:
            return error

        row = db.query(PasswordReset).filter(
            PasswordReset.token_hash == _hash(token),
            PasswordReset.expires_at > datetime.utcnow()).first()
        user = db.get(User, row.user_id) if row else None
        # Deleting claims the link: of two simultaneous uses, only one deletes it.
        if not user or not user.is_active or db.query(PasswordReset).filter_by(
                id=row.id).delete(synchronize_session=False) != 1:
            db.rollback()
            return "This link has expired or has already been used. Please ask for a new one."

        user.password_hash = hash_password(new_password)
        cls.revoke(db, user.id)
        # Sign out every device, and lift any lockout from forgotten attempts.
        db.query(Session).filter_by(user_id=user.id).delete(synchronize_session=False)
        db.query(LoginFailure).filter_by(username=user.username).delete(synchronize_session=False)
        db.commit()
        logger.info(f"Password reset for user {user.id}")
        return None

    @staticmethod
    def revoke(db: SQLSession, user_id: int) -> None:
        """Cancel the user's unused links. The caller commits."""
        db.query(PasswordReset).filter_by(user_id=user_id).delete(synchronize_session=False)
