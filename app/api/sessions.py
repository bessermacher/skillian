"""Session management for conversations, stored in the database."""

import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.core import Agent
from app.core.messages import Conversation, Message, MessageRole
from app.db.models import SessionModel

logger = logging.getLogger(__name__)


def _serialize_conversation(conversation: Conversation) -> dict[str, Any]:
    """Serialize a Conversation to a dict for JSON storage."""
    return {
        "messages": [
            {
                "role": msg.role.value,
                "content": msg.content,
                "tool_call_id": msg.tool_call_id,
                "tool_calls": msg.tool_calls,
            }
            for msg in conversation.messages
        ]
    }


def _deserialize_conversation(data: dict[str, Any]) -> Conversation:
    """Deserialize a dict from JSON to a Conversation."""
    conversation = Conversation()
    for msg_data in data.get("messages", []):
        message = Message(
            role=MessageRole(msg_data["role"]),
            content=msg_data["content"],
            tool_call_id=msg_data.get("tool_call_id"),
            tool_calls=msg_data.get("tool_calls"),
        )
        conversation.add(message)
    return conversation


@dataclass
class SessionInfo:
    """Lightweight session metadata (no agent attached)."""

    session_id: str
    created_at: datetime = field(default_factory=datetime.now)
    last_accessed: datetime = field(default_factory=datetime.now)
    message_count: int = 0


@dataclass
class Session:
    """A conversation session with an active agent."""

    session_id: str
    agent: Agent
    created_at: datetime = field(default_factory=datetime.now)
    last_accessed: datetime = field(default_factory=datetime.now)
    message_count: int = 0
    stored: bool = False  # whether the database already has this session

    def increment_messages(self) -> None:
        """Increment message count."""
        self.message_count += 1


class SessionStore:
    """Session store in SQLite or PostgreSQL.

    Each method uses its own short transaction. Holding one open while the agent runs
    would tie up a pooled connection for minutes.
    """

    def __init__(
        self, session_factory: async_sessionmaker[AsyncSession], agent_factory: Callable[[], Agent]
    ):
        """Initialize the session store.

        Args:
            session_factory: Creates SQLAlchemy async sessions.
            agent_factory: Callable that creates a new Agent instance.
        """
        self._session_factory = session_factory
        self._agent_factory = agent_factory

    async def create(self) -> Session:
        """Start a new session with a fresh agent. ``update()`` stores it."""
        now = datetime.now(UTC)
        return Session(
            session_id=str(uuid.uuid4()),
            agent=self._agent_factory(),
            created_at=now,
            last_accessed=now,
        )

    async def get(self, session_id: str) -> Session | None:
        """Get a session by ID.

        Returns:
            The session, or None if it does not exist or was created with a different model,
            prompt or tool set. Such a conversation refers to tools that may be gone, and
            Claude rejects its earlier thinking blocks.
        """
        try:
            session_uuid = UUID(session_id)
        except ValueError:
            return None

        async with self._session_factory() as db:
            row = await db.get(SessionModel, session_uuid)

        if row is None:
            return None

        agent = self._agent_factory()
        if row.conversation_data.get("agent_fingerprint") != agent.fingerprint:
            logger.info("Session %s was created with a different agent setup", session_id)
            return None
        agent.conversation = _deserialize_conversation(row.conversation_data)

        return Session(
            session_id=session_id,
            agent=agent,
            created_at=row.created_at,
            last_accessed=row.last_accessed,
            message_count=row.message_count,
            stored=True,
        )

    async def update(self, session: Session) -> None:
        """Store a session."""
        session_uuid = UUID(session.session_id)
        async with self._session_factory.begin() as db:
            row = await db.get(SessionModel, session_uuid)
            if row is None:
                if session.stored:
                    return  # deleted while the agent was running
                row = SessionModel(id=session_uuid)
                db.add(row)
            row.message_count = session.message_count
            row.conversation_data = {
                "agent_fingerprint": session.agent.fingerprint,
                **_serialize_conversation(session.agent.conversation),
            }
        session.stored = True

    async def delete(self, session_id: str) -> bool:
        """Delete a session.

        Args:
            session_id: Session to delete.

        Returns:
            True if deleted, False if not found.
        """
        try:
            session_uuid = UUID(session_id)
        except ValueError:
            return False

        async with self._session_factory.begin() as db:
            row = await db.get(SessionModel, session_uuid)
            if row is None:
                return False
            await db.delete(row)
        return True

    async def list_all(self) -> list[SessionInfo]:
        """List all sessions (metadata only, without loading conversations)."""
        query = select(
            SessionModel.id,
            SessionModel.created_at,
            SessionModel.last_accessed,
            SessionModel.message_count,
        )
        async with self._session_factory() as db:
            rows = (await db.execute(query)).all()

        return [
            SessionInfo(
                session_id=str(row.id),
                created_at=row.created_at,
                last_accessed=row.last_accessed,
                message_count=row.message_count,
            )
            for row in rows
        ]

    async def count(self) -> int:
        """Get the number of active sessions."""
        async with self._session_factory() as db:
            return await db.scalar(select(func.count()).select_from(SessionModel)) or 0
