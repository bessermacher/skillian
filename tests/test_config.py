"""Tests for configuration module."""

import pytest

from app.config import Settings, get_settings


class TestSettings:
    def test_default_values(self):
        settings = Settings()
        assert settings.env == "development"
        assert settings.debug is False
        assert settings.llm_provider == "ollama"

    def test_is_development(self):
        settings = Settings(env="development")
        assert settings.is_development is True
        assert settings.is_production is False

    def test_is_production(self):
        settings = Settings(env="production", api_key="secret")
        assert settings.is_production is True
        assert settings.is_development is False

    def test_from_environment(self, monkeypatch):
        monkeypatch.setenv("ENV", "staging")
        monkeypatch.setenv("DEBUG", "false")
        monkeypatch.setenv("LLM_PROVIDER", "anthropic")
        monkeypatch.setenv("ANTHROPIC_API_KEY", "test-api-key")

        # Clear cached settings
        get_settings.cache_clear()

        settings = Settings()
        assert settings.env == "staging"
        assert settings.debug is False
        assert settings.llm_provider == "anthropic"
        assert settings.anthropic_api_key == "test-api-key"

        # Restore cache
        get_settings.cache_clear()

    def test_anthropic_requires_api_key(self):
        """Test that anthropic provider requires API key."""
        with pytest.raises(ValueError, match="ANTHROPIC_API_KEY is required"):
            Settings(llm_provider="anthropic", anthropic_api_key=None)

    def test_openai_requires_api_key(self):
        """Test that openai provider requires API key."""
        with pytest.raises(ValueError, match="OPENAI_API_KEY is required"):
            Settings(llm_provider="openai", openai_api_key=None)

    def test_production_requires_api_key(self):
        with pytest.raises(ValueError, match="API_KEY is required"):
            Settings(env="production")

    def test_production_refuses_demo_mode(self):
        with pytest.raises(ValueError, match="DEMO_MODE"):
            Settings(env="production", api_key="secret", demo_mode=True)

    def test_tool_timeout_covers_a_whole_investigation(self):
        """An investigation makes two sequential queries, and each may use its full timeout."""
        settings = Settings()
        assert settings.tool_timeout > 2 * settings.datasphere_timeout


class TestGetSettings:
    def test_returns_settings_instance(self):
        settings = get_settings()
        assert isinstance(settings, Settings)

    def test_caches_result(self):
        settings1 = get_settings()
        settings2 = get_settings()
        assert settings1 is settings2
