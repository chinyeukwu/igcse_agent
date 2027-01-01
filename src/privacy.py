"""
Personal data: deleting accounts, deleting expired records, the privacy policy.

When you change what is stored or for how long, update frontend/privacy.html too.
"""

import html
import logging
from datetime import datetime, timedelta
from pathlib import Path

from sqlalchemy import delete, select
from sqlalchemy.orm import Session as SQLSession

import src.config as config
from src.chat_service import ChatService
from src.database.models import (
    AdminSettings, AuditLog, Base, LoginFailure, OfflineCache, PasswordReset,
    QuizAttempt, Session, StudentAnswer, User,
)

logger = logging.getLogger(__name__)

# Recorded with each person's agreement. Change it when the policy changes.
POLICY_VERSION = "January 2027"

_POLICY_PAGE = Path(__file__).parent / "frontend" / "privacy.html"


def delete_account(db: SQLSession, user: User) -> None:
    """
    Permanently delete a user and everything stored about them.

    Nothing may be left behind: SQLite can give a deleted user's id to the next
    person who signs up, who would inherit whatever still points at it.
    """
    user_id, username = user.id, user.username
    try:
        db.execute(delete(StudentAnswer).where(StudentAnswer.quiz_attempt_id.in_(
            select(QuizAttempt.id).where(QuizAttempt.user_id == user_id))))
        # Every table that refers to a user, so new ones are covered as well.
        for table in reversed(Base.metadata.sorted_tables):
            for column in table.columns:
                if any(key.column is User.__table__.c.id for key in column.foreign_keys):
                    db.execute(table.delete().where(column == user_id))
        db.execute(delete(LoginFailure).where(LoginFailure.username == username))
        db.execute(delete(AdminSettings).where(AdminSettings.setting_key == f"admin_role_{user_id}"))
        db.execute(User.__table__.delete().where(User.__table__.c.id == user_id))
        db.commit()
    except Exception:
        db.rollback()
        raise
    logger.info(f"Deleted account {user_id}")


def delete_expired() -> None:
    """Delete records past their retention period. Runs daily, outside any request."""
    from src.database import get_session

    ChatService.delete_expired()
    now = datetime.utcnow()
    db = get_session()
    try:
        db.execute(delete(Session).where(Session.expires_at < now))
        db.execute(delete(PasswordReset).where(PasswordReset.expires_at < now))
        db.execute(delete(OfflineCache).where(OfflineCache.expires_at < now))
        db.execute(delete(LoginFailure).where(
            LoginFailure.attempted_at < now - timedelta(minutes=config.login_lockout_minutes)))
        db.execute(delete(AuditLog).where(
            AuditLog.created_at < now - timedelta(days=config.audit_log_retention_days)))
        db.commit()
    finally:
        db.close()


def policy_page() -> str:
    """The privacy policy, with this installation's details filled in."""
    def detail(value: str, missing: str) -> str:
        return html.escape(value) if value else f"<mark>[{missing}]</mark>"

    page = _POLICY_PAGE.read_text(encoding="utf-8")
    for name, value in {
        "VERSION": POLICY_VERSION,
        "DRAFT_HIDDEN": "hidden" if config.privacy_policy_reviewed else "",
        "OPERATOR": detail(config.operator_name, "your name or organisation"),
        "EMAIL": detail(config.privacy_email, "contact email"),
        "HOSTING": detail(config.hosting_details, "hosting company and country"),
        "CHAT_DAYS": str(config.chat_retention_days),
        "LOG_DAYS": str(config.audit_log_retention_days),
    }.items():
        page = page.replace("{{" + name + "}}", value)
    return page
