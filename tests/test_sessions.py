"""Tests for the session store, on SQLite or on TEST_DATABASE_URL."""

from datetime import timedelta
from unittest.mock import MagicMock

import pytest

from app.api.sessions import SessionStore
from app.core import Agent, SkillRegistry
from app.db import close_db, get_session_factory, init_db


@pytest.fixture
async def make_store():
    """Create stores whose agents use a given model name."""
    await init_db()

    def make(model_name: str = "model-a") -> SessionStore:
        return SessionStore(
            get_session_factory(),
            lambda: Agent(MagicMock(), SkillRegistry(), model_name=model_name),
        )

    yield make
    await close_db()


async def test_store_and_resume(make_store):
    store = make_store()
    session = await store.create()
    blocks = [{"type": "thinking", "thinking": "", "signature": "s"}, {"type": "text", "text": "A"}]
    session.agent.conversation.add_user("Q")
    session.agent.conversation.add_assistant(blocks)
    session.increment_messages()
    await store.update(session)

    resumed = await store.get(session.session_id)
    assert abs(resumed.created_at - session.created_at) < timedelta(minutes=1)
    assert resumed.message_count == 1
    assert resumed.agent.conversation == session.agent.conversation
    assert session.session_id in [s.session_id for s in await store.list_all()]

    resumed.agent.conversation.add_user("Q2")
    await store.update(resumed)
    assert len((await store.get(session.session_id)).agent.conversation) == 4
    assert await store.delete(session.session_id) is True


async def test_unsaved_session_is_not_stored(make_store):
    store = make_store()
    session = await store.create()
    assert await store.get(session.session_id) is None


async def test_session_from_another_agent_setup_is_not_resumed(make_store):
    store = make_store("model-a")
    session = await store.create()
    await store.update(session)
    try:
        assert await make_store("model-b").get(session.session_id) is None
        assert await store.get(session.session_id) is not None
    finally:
        await store.delete(session.session_id)


async def test_deleted_session_is_not_recreated(make_store):
    store = make_store()
    session = await store.create()
    await store.update(session)
    assert await store.delete(session.session_id) is True
    await store.update(session)
    assert await store.get(session.session_id) is None
    assert await store.delete(session.session_id) is False
