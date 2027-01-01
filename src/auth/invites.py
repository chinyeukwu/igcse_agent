"""
Invite codes: while sign-up is invite-only, an account needs one.

Codes are stored readable, because admins need to look them up and resend them.
They only allow creating a student account, and they expire.
"""

import secrets
from datetime import datetime, timedelta
from typing import Dict, List, Optional

from sqlalchemy.orm import Session as SQLSession

from src.database.models import InviteCode

# No 0/O, 1/I/L: codes get read aloud and typed by hand.
ALPHABET = "23456789ABCDEFGHJKMNPQRSTUVWXYZ"
CODE_LENGTH = 12  # about 59 bits, far too many to guess over the network


class InviteService:
    """Creating, listing, cancelling and using invite codes."""

    @staticmethod
    def _normalise(code: str) -> str:
        return "".join(ch for ch in code.upper() if ch.isalnum())

    @staticmethod
    def _to_dict(invite: InviteCode) -> Dict:
        if invite.use_count >= invite.max_uses:
            state = "used"
        elif invite.expires_at <= datetime.utcnow():
            state = "expired"
        else:
            state = "active"
        return {
            "id": invite.id,
            "code": "-".join(invite.code[i:i + 4] for i in range(0, CODE_LENGTH, 4)),
            "label": invite.label,
            "max_uses": invite.max_uses,
            "use_count": invite.use_count,
            "expires_at": invite.expires_at.isoformat(),
            "state": state,
        }

    @classmethod
    def create(cls, db: SQLSession, label: str, max_uses: int, expires_in_days: int) -> Dict:
        invite = InviteCode(
            code="".join(secrets.choice(ALPHABET) for _ in range(CODE_LENGTH)),
            label=label.strip(),
            max_uses=max_uses,
            expires_at=datetime.utcnow() + timedelta(days=expires_in_days),
        )
        db.add(invite)
        db.commit()
        return cls._to_dict(invite)

    @classmethod
    def list_all(cls, db: SQLSession) -> List[Dict]:
        """Every invite, newest first."""
        return [cls._to_dict(i) for i in db.query(InviteCode).order_by(InviteCode.id.desc()).all()]

    @staticmethod
    def cancel(db: SQLSession, invite_id: int) -> bool:
        """Delete an invite. Accounts already created with it are not affected."""
        deleted = db.query(InviteCode).filter_by(id=invite_id).delete(synchronize_session=False)
        db.commit()
        return deleted == 1

    @classmethod
    def claim(cls, db: SQLSession, code: Optional[str]) -> bool:
        """
        Use the code once. The caller commits together with the new account, or
        rolls back, so a failed sign-up does not use up an invite.
        """
        # One conditional UPDATE, so parallel sign-ups cannot pass the limit.
        return db.query(InviteCode).filter(
            InviteCode.code == cls._normalise(code or ""),
            InviteCode.use_count < InviteCode.max_uses,
            InviteCode.expires_at > datetime.utcnow(),
        ).update({InviteCode.use_count: InviteCode.use_count + 1}, synchronize_session=False) == 1
