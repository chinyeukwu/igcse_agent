"""
Stored chat conversations: what is kept, what Claude is shown, and deletion.

Claude remembers nothing between calls, so each request carries the earlier
messages. To keep that cheap, recent messages are sent in full and older ones
are folded, a batch at a time, into a short note. Folding in batches rather than
on every message also keeps the start of the request unchanged between turns,
which is what lets Claude's prompt caching work.
"""

import logging
import uuid
from datetime import datetime, timedelta
from typing import Dict, List, Optional, Tuple

from sqlalchemy.orm import Session

import src.config as config
from src.database.models import ChatConversation, ChatHistory

logger = logging.getLogger(__name__)

Message = Dict[str, str]


def estimate_tokens(text: str) -> int:
    """Rough, deliberately high token count; exact counting needs an API call."""
    return len(text) // 3 + 1


class ChatService:
    """Saving, reading, folding and deleting a user's conversations."""

    FOLD_AT_MESSAGES = 20   # fold once this many are being sent in full
    KEEP_MESSAGES = 10      # and keep this many of the newest

    @staticmethod
    def _find(db: Session, user_id: int, session_id: Optional[str]) -> Optional[ChatConversation]:
        # Always filtered by owner, so a guessed id reveals nothing.
        return db.query(ChatConversation).filter_by(user_id=user_id, session_id=session_id).first()

    @classmethod
    def open(cls, db: Session, user_id: int, session_id: Optional[str]) -> str:
        """Return the id of the user's conversation, starting one if needed."""
        if session_id and cls._find(db, user_id, session_id):
            return session_id
        conversation = ChatConversation(user_id=user_id, session_id=uuid.uuid4().hex)
        db.add(conversation)
        db.commit()
        return conversation.session_id

    @classmethod
    def _unfolded(cls, db: Session, conversation: ChatConversation) -> List[ChatHistory]:
        """Messages not yet covered by the note, oldest first."""
        return db.query(ChatHistory).filter(
            ChatHistory.user_id == conversation.user_id,
            ChatHistory.session_id == conversation.session_id,
            ChatHistory.id > conversation.summarized_through_id,
        ).order_by(ChatHistory.id).all()

    @classmethod
    def context(cls, db: Session, user_id: int, session_id: str) -> Tuple[str, List[Message]]:
        """
        Return (note, recent messages) to send with the next question.

        The token limit holds even if folding has been failing: the oldest
        messages are then left out.
        """
        conversation = cls._find(db, user_id, session_id)
        if conversation is None:
            return "", []
        kept: List[Message] = []
        budget = config.chat_history_token_limit - estimate_tokens(conversation.summary)
        for row in reversed(cls._unfolded(db, conversation)):
            budget -= estimate_tokens(row.message)
            if budget < 0:
                break
            kept.append({"role": row.role, "content": row.message})
        kept.reverse()
        # A conversation sent to Claude has to open with the student.
        while kept and kept[0]["role"] != "user":
            kept.pop(0)
        return conversation.summary, kept

    @classmethod
    def save_exchange(cls, db: Session, user_id: int, session_id: str, question: str, answer: str) -> bool:
        """
        Store a question with its answer, so history never holds half of one.

        Returns False if the conversation was cleared while Claude was
        answering; saving then would bring back what the student deleted.
        """
        conversation = cls._find(db, user_id, session_id)
        if conversation is None:
            return False
        for role, message in (("user", question), ("assistant", answer)):
            db.add(ChatHistory(user_id=user_id, session_id=session_id, role=role, message=message))
            db.flush()  # fixes the order of the ids
        conversation.updated_at = datetime.utcnow()
        db.commit()
        return True

    @classmethod
    def latest(cls, db: Session, user_id: int, limit: int = 50) -> Tuple[Optional[str], List[Message]]:
        """The conversation to show when the chat page opens."""
        conversation = db.query(ChatConversation).filter_by(user_id=user_id).order_by(
            ChatConversation.updated_at.desc(), ChatConversation.id.desc()).first()
        if conversation is None:
            return None, []
        rows = db.query(ChatHistory).filter_by(
            user_id=user_id, session_id=conversation.session_id
        ).order_by(ChatHistory.id.desc()).limit(limit).all()
        return conversation.session_id, [
            {"role": row.role, "content": row.message} for row in reversed(rows)]

    @classmethod
    def fold_older_messages(cls, user_id: int, session_id: str) -> bool:
        """
        Fold the oldest messages into the note when a conversation has grown.

        Runs after the reply has been sent, with its own database session. If it
        fails the messages stay as they are and the next message tries again.
        """
        from src.chat_tutor import summarise
        from src.database import get_session

        db = get_session()
        try:
            conversation = cls._find(db, user_id, session_id)
            if conversation is None:
                return False
            rows = cls._unfolded(db, conversation)
            size = sum(estimate_tokens(row.message) for row in rows)
            # Fold before the hard limit in context() starts leaving messages out.
            soft_limit = config.chat_history_token_limit * 3 // 4
            if len(rows) < cls.FOLD_AT_MESSAGES and size <= soft_limit:
                return False

            fold = max(0, len(rows) - cls.KEEP_MESSAGES)
            size -= sum(estimate_tokens(row.message) for row in rows[:fold])
            while size > soft_limit // 2 and fold < len(rows) - 2:
                size -= estimate_tokens(rows[fold].message)
                fold += 1
            fold -= fold % 2  # keep each question with its answer
            if fold == 0:
                return False

            previous = conversation.summarized_through_id
            last_id = rows[fold - 1].id
            note = conversation.summary
            messages = [{"role": row.role, "content": row.message} for row in rows[:fold]]
            db.commit()  # hold no connection while waiting for Claude

            note = summarise(note, messages)
            # Only if nothing else folded this conversation in the meantime.
            changed = db.query(ChatConversation).filter_by(
                user_id=user_id, session_id=session_id, summarized_through_id=previous,
            ).update({"summary": note, "summarized_through_id": last_id}, synchronize_session=False)
            db.commit()
            return changed == 1
        except Exception as e:
            db.rollback()
            logger.warning(f"Could not fold chat history: {type(e).__name__}: {e}")
            return False
        finally:
            db.close()

    @staticmethod
    def delete_all(db: Session, user_id: int) -> None:
        """Delete every message and note the user has."""
        db.query(ChatHistory).filter_by(user_id=user_id).delete(synchronize_session=False)
        db.query(ChatConversation).filter_by(user_id=user_id).delete(synchronize_session=False)
        db.commit()

    @staticmethod
    def delete_expired() -> int:
        """
        Delete messages and idle conversations past the retention period.

        Runs daily outside any request, so it uses its own database session.
        """
        from src.database import get_session

        cutoff = datetime.utcnow() - timedelta(days=config.chat_retention_days)
        db = get_session()
        try:
            deleted = db.query(ChatHistory).filter(
                ChatHistory.created_at < cutoff).delete(synchronize_session=False)
            db.query(ChatConversation).filter(
                ChatConversation.updated_at < cutoff).delete(synchronize_session=False)
            db.commit()
        finally:
            db.close()
        if deleted:
            logger.info(f"Deleted {deleted} chat messages past the retention period")
        return deleted
