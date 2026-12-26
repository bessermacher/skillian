"""Tests for API endpoints."""

from datetime import datetime
from unittest.mock import AsyncMock, MagicMock

import pytest
from fastapi.testclient import TestClient

from app.api.routes import _failure_message
from app.api.sessions import SessionStore
from app.config import Settings, get_settings
from app.dependencies import (
    get_datasphere_connector,
    get_llm_provider,
    get_session_store,
    get_skill_loader,
    get_skill_registry,
)
from main import app

# Base API path
API_V1 = "/api/v1"


@pytest.fixture
def client():
    return TestClient(app)


class TestHealthEndpoint:
    def test_health_check(self, client):
        response = client.get(f"{API_V1}/health")
        assert response.status_code == 200

        data = response.json()
        assert data["status"] in ["healthy", "degraded"]
        assert "version" in data
        assert "llm_provider" in data


class TestSkillsEndpoint:
    def test_list_skills(self, client):
        response = client.get(f"{API_V1}/skills")
        assert response.status_code == 200

        data = response.json()
        assert "skills" in data
        # Skills list should be present (may be empty until skills are implemented)
        assert isinstance(data["skills"], list)

    def test_skill_has_tools(self, client):
        response = client.get(f"{API_V1}/skills")
        data = response.json()

        for skill in data["skills"]:
            assert "name" in skill
            assert "description" in skill
            assert "tools" in skill
            assert isinstance(skill["tools"], list)


class TestChatEndpoint:
    def test_chat_success(self, client):
        from app.api.sessions import SessionStore
        from app.dependencies import get_session_store

        # Mock session with agent
        mock_agent = MagicMock()
        mock_response = MagicMock()
        mock_response.content = "Test response"
        mock_response.tool_calls_made = []
        mock_response.finished = True
        mock_response.timing = {}
        mock_agent.process = AsyncMock(return_value=mock_response)

        mock_session = MagicMock()
        mock_session.session_id = "test-session-123"
        mock_session.agent = mock_agent
        mock_session.increment_messages = MagicMock()

        mock_session_store = MagicMock(spec=SessionStore)
        mock_session_store.get = AsyncMock(return_value=None)
        mock_session_store.create = AsyncMock(return_value=mock_session)
        mock_session_store.update = AsyncMock()

        # Use FastAPI's dependency override
        app.dependency_overrides[get_session_store] = lambda: mock_session_store

        try:
            response = client.post(
                f"{API_V1}/chat",
                json={"message": "Hello"},
            )

            assert response.status_code == 200
            data = response.json()
            assert data["response"] == "Test response"
            assert data["finished"] is True
            assert data["session_id"] == "test-session-123"
        finally:
            # Clean up override
            app.dependency_overrides.pop(get_session_store, None)

    def test_chat_with_session_id(self, client):
        """Test that passing session_id reuses the existing session."""
        from app.api.sessions import SessionStore
        from app.dependencies import get_session_store

        # Mock session with agent
        mock_agent = MagicMock()
        mock_response = MagicMock()
        mock_response.content = "Continued conversation"
        mock_response.tool_calls_made = []
        mock_response.finished = True
        mock_response.timing = {}
        mock_agent.process = AsyncMock(return_value=mock_response)

        mock_session = MagicMock()
        mock_session.session_id = "existing-session-456"
        mock_session.agent = mock_agent
        mock_session.increment_messages = MagicMock()

        mock_session_store = MagicMock(spec=SessionStore)
        # Return the session when getting by ID (not creating new)
        mock_session_store.get = AsyncMock(return_value=mock_session)
        mock_session_store.create = AsyncMock()  # Should not be called
        mock_session_store.update = AsyncMock()

        app.dependency_overrides[get_session_store] = lambda: mock_session_store

        try:
            response = client.post(
                f"{API_V1}/chat",
                json={"message": "Continue", "session_id": "existing-session-456"},
            )

            assert response.status_code == 200
            data = response.json()
            assert data["response"] == "Continued conversation"
            assert data["session_id"] == "existing-session-456"
            # Verify create was not called (existing session reused)
            mock_session_store.create.assert_not_called()
        finally:
            app.dependency_overrides.pop(get_session_store, None)

    def test_chat_empty_message(self, client):
        response = client.post(
            f"{API_V1}/chat",
            json={"message": ""},
        )
        assert response.status_code == 422  # Validation error


class TestListSessionsEndpoint:
    def test_list_sessions_empty(self, client):
        """List sessions returns empty list when no sessions exist."""
        from app.api.sessions import SessionStore
        from app.dependencies import get_session_store

        mock_session_store = MagicMock(spec=SessionStore)
        mock_session_store.list_all = AsyncMock(return_value=[])

        app.dependency_overrides[get_session_store] = lambda: mock_session_store

        try:
            response = client.get(f"{API_V1}/sessions")

            assert response.status_code == 200
            data = response.json()
            assert data["sessions"] == []
        finally:
            app.dependency_overrides.pop(get_session_store, None)

    def test_list_sessions_returns_sessions(self, client):
        """List sessions returns all sessions with correct fields."""
        from app.api.sessions import SessionInfo, SessionStore
        from app.dependencies import get_session_store

        now = datetime(2026, 1, 15, 10, 30, 0)
        mock_sessions = [
            SessionInfo(
                session_id="session-aaa",
                created_at=now,
                message_count=3,
            ),
            SessionInfo(
                session_id="session-bbb",
                created_at=now,
                message_count=0,
            ),
        ]

        mock_session_store = MagicMock(spec=SessionStore)
        mock_session_store.list_all = AsyncMock(return_value=mock_sessions)

        app.dependency_overrides[get_session_store] = lambda: mock_session_store

        try:
            response = client.get(f"{API_V1}/sessions")

            assert response.status_code == 200
            data = response.json()
            assert len(data["sessions"]) == 2

            first = data["sessions"][0]
            assert first["session_id"] == "session-aaa"
            assert first["message_count"] == 3
            assert first["created_at"] == now.isoformat()

            second = data["sessions"][1]
            assert second["session_id"] == "session-bbb"
            assert second["message_count"] == 0
        finally:
            app.dependency_overrides.pop(get_session_store, None)

    def test_list_sessions_calls_list_all(self, client):
        """Verify the endpoint calls session_store.list_all exactly once."""
        from app.api.sessions import SessionStore
        from app.dependencies import get_session_store

        mock_session_store = MagicMock(spec=SessionStore)
        mock_session_store.list_all = AsyncMock(return_value=[])

        app.dependency_overrides[get_session_store] = lambda: mock_session_store

        try:
            client.get(f"{API_V1}/sessions")
            mock_session_store.list_all.assert_awaited_once()
        finally:
            app.dependency_overrides.pop(get_session_store, None)


class TestDemo:
    """The whole program on offline data, with the scripted stand-in for a model."""

    @pytest.fixture
    def demo_client(self, monkeypatch):
        cached = (get_settings, get_llm_provider, get_datasphere_connector)
        cached += (get_skill_loader, get_skill_registry)
        monkeypatch.setenv("DEMO_MODE", "true")
        monkeypatch.setenv("LLM_PROVIDER", "scripted")
        for function in cached:
            function.cache_clear()
        with TestClient(app) as client:
            yield client
        for function in cached:
            function.cache_clear()

    def test_conversation_is_stored_resumed_and_deleted(self, demo_client):
        def ask(message, session_id=None):
            payload = {"message": message, "session_id": session_id}
            return demo_client.post(f"{API_V1}/chat", json=payload).json()

        first = ask("No data for company 2200")
        assert "Which period" in first["response"]
        second = ask("January 2025", first["session_id"])
        assert second["session_id"] == first["session_id"]
        assert "no ownership record" in second["response"]

        listed = demo_client.get(f"{API_V1}/sessions").json()["sessions"]
        assert [(s["session_id"], s["message_count"]) for s in listed] == [(first["session_id"], 2)]
        url = f"{API_V1}/sessions/{first['session_id']}"
        assert demo_client.delete(url).status_code == 200
        assert demo_client.post(f"{url}/chat", json={"message": "Hi"}).status_code == 404

    def test_health_shows_that_nothing_is_real(self, demo_client):
        health = demo_client.get(f"{API_V1}/health").json()
        assert health["demo_mode"] is True
        assert health["llm_provider"] == "scripted"


class TestFailureMessage:
    @pytest.mark.parametrize(
        ("status", "text", "expected"),
        [
            (400, "Your credit balance is too low to access the Anthropic API.", "no credit left"),
            (401, "invalid x-api-key", "rejected the API key"),
            (404, "model: claude-old", "does not know the configured model"),
            (429, "rate_limit_error", "rate limit"),
            (500, "secret detail", "Please try again"),
        ],
    )
    def test_names_causes_the_user_can_fix(self, status, text, expected):
        error = Exception(text)
        error.status_code = status
        message = _failure_message(error)
        assert expected in message
        assert text not in message


class TestAuthentication:
    @pytest.fixture
    def settings(self, monkeypatch):
        settings = Settings(api_key="secret")
        monkeypatch.setattr("app.dependencies.get_settings", lambda: settings)

    @pytest.mark.parametrize(
        ("method", "path"),
        [
            ("GET", "/sessions"),
            ("DELETE", "/sessions/x"),
            ("GET", "/skills"),
            ("POST", "/chat"),
            ("POST", "/chat/stream"),
            ("POST", "/sessions"),
            ("POST", "/sessions/x/chat"),
        ],
    )
    @pytest.mark.parametrize("headers", [{}, {"Authorization": "Bearer wrong"}])
    def test_rejected_without_the_key(self, client, settings, method, path, headers):
        response = client.request(method, f"{API_V1}{path}", headers=headers)
        assert response.status_code == 401

    def test_accepted_with_the_key(self, client, settings):
        response = client.get(f"{API_V1}/skills", headers={"Authorization": "Bearer secret"})
        assert response.status_code == 200

    def test_health_stays_open(self, client, settings):
        assert client.get(f"{API_V1}/health").status_code == 200


def test_stream_error_does_not_leak_details(client):
    async def fail(_message):
        raise RuntimeError("password=hunter2")
        yield

    store = MagicMock(spec=SessionStore)
    store.create = AsyncMock(return_value=MagicMock(agent=MagicMock(process_stream=fail)))
    app.dependency_overrides[get_session_store] = lambda: store
    try:
        response = client.post(f"{API_V1}/chat/stream", json={"message": "Hello"})
    finally:
        app.dependency_overrides.pop(get_session_store, None)

    assert "event: error" in response.text
    assert "hunter2" not in response.text
