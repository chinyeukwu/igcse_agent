"""
Limits on failed logins and on requests that spend Claude credit.

Both are stored in the database rather than in memory, so they survive a
restart and are shared if the app ever runs as more than one process.
"""

import logging
from datetime import datetime, timedelta
from typing import Optional

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session as SQLSession

import src.config as config
from src.database.models import AIUsage, LoginFailure

logger = logging.getLogger(__name__)


class LoginLimiter:
    """
    Blocks password guessing.

    The main limit is per username *and* address, so a stranger cannot lock a
    student out from elsewhere. A higher per-username limit still stops guesses
    spread across many addresses.
    """

    ANY_ADDRESS_MULTIPLIER = 10

    @staticmethod
    def _key(username: str, ip_address: Optional[str]) -> tuple[str, str]:
        return username.strip()[:50], (ip_address or "unknown")[:45]

    @staticmethod
    def _window_start() -> datetime:
        return datetime.utcnow() - timedelta(minutes=config.login_lockout_minutes)

    @classmethod
    def is_blocked(cls, db: SQLSession, username: str, ip_address: Optional[str]) -> bool:
        """True if this username has had too many recent failures."""
        name, address = cls._key(username, ip_address)
        recent = db.query(LoginFailure).filter(
            LoginFailure.username == name,
            LoginFailure.attempted_at > cls._window_start(),
        )
        if recent.filter(LoginFailure.ip_address == address).count() >= config.max_login_attempts:
            return True
        return recent.count() >= config.max_login_attempts * cls.ANY_ADDRESS_MULTIPLIER

    @classmethod
    def record_failure(cls, db: SQLSession, username: str, ip_address: Optional[str]) -> None:
        """Record a failed login and drop failures that no longer count."""
        name, address = cls._key(username, ip_address)
        db.query(LoginFailure).filter(
            LoginFailure.attempted_at <= cls._window_start()
        ).delete(synchronize_session=False)
        db.add(LoginFailure(username=name, ip_address=address))
        db.commit()

    @classmethod
    def clear(cls, db: SQLSession, username: str, ip_address: Optional[str]) -> None:
        """Forget this address's failures after a successful login."""
        name, address = cls._key(username, ip_address)
        db.query(LoginFailure).filter(
            LoginFailure.username == name, LoginFailure.ip_address == address
        ).delete(synchronize_session=False)
        db.commit()


class AIQuota:
    """Daily cap, per user, on requests that call Claude. Resets at 00:00 UTC."""

    @staticmethod
    def try_consume(db: SQLSession, user_id: int) -> bool:
        """Count one request. Returns False if today's limit is already used."""
        limit = config.ai_daily_request_limit
        if limit <= 0:
            return False
        today = datetime.utcnow().date()

        def increment() -> bool:
            # One conditional UPDATE, so parallel requests cannot pass the cap.
            changed = db.query(AIUsage).filter(
                AIUsage.user_id == user_id,
                AIUsage.usage_date == today,
                AIUsage.request_count < limit,
            ).update(
                {AIUsage.request_count: AIUsage.request_count + 1},
                synchronize_session=False,
            )
            db.commit()
            return changed == 1

        if increment():
            return True
        exists = db.query(AIUsage.id).filter(
            AIUsage.user_id == user_id, AIUsage.usage_date == today
        ).first()
        if exists:
            logger.warning(f"User {user_id} reached the daily AI limit of {limit}")
            return False
        try:
            db.add(AIUsage(user_id=user_id, usage_date=today, request_count=1))
            db.commit()
            return True
        except IntegrityError:
            # A parallel request created today's row first.
            db.rollback()
            return increment()
