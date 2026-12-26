"""Tests for LLM module."""

import pytest
from langchain_core.messages import HumanMessage

from app.config import Settings
from app.llm import LLMFactoryError, create_llm_provider
from app.llm.anthropic import AnthropicProvider
from app.llm.ollama import OllamaProvider


class TestLLMFactory:
    def test_create_ollama_provider(self):
        settings = Settings(llm_provider="ollama")
        provider = create_llm_provider(settings)

        assert isinstance(provider, OllamaProvider)
        assert provider.provider_name == "ollama"

    def test_create_anthropic_provider(self):
        settings = Settings(
            llm_provider="anthropic",
            anthropic_api_key="test-key",
        )
        provider = create_llm_provider(settings)

        assert isinstance(provider, AnthropicProvider)
        assert provider.provider_name == "anthropic"

    def test_anthropic_requires_api_key(self):
        # Validation now happens at Settings level, not factory
        with pytest.raises(ValueError, match="ANTHROPIC_API_KEY is required"):
            Settings(llm_provider="anthropic", anthropic_api_key=None)

    def test_unknown_provider_raises(self):
        settings = Settings()
        settings.llm_provider = "unknown"  # type: ignore

        with pytest.raises(LLMFactoryError):
            create_llm_provider(settings)


class TestOllamaProvider:
    def test_properties(self):
        provider = OllamaProvider(
            base_url="http://localhost:11434",
            model="llama3.2",
        )

        assert provider.provider_name == "ollama"
        assert provider.model_name == "llama3.2"

    def test_get_chat_model(self):
        provider = OllamaProvider(
            base_url="http://localhost:11434",
            model="llama3.2",
        )

        model = provider.get_chat_model()
        assert model is not None


class TestRequestPayloads:
    """What is actually sent to the cloud providers."""

    def test_claude_gets_effort_and_no_temperature(self):
        settings = Settings(
            llm_provider="anthropic", anthropic_api_key="test-key", llm_temperature=0.1
        )
        model = create_llm_provider(settings).get_chat_model()
        payload = model._get_request_payload([HumanMessage("hi")])

        assert "temperature" not in payload
        assert payload["output_config"] == {"effort": "medium"}
        assert payload["max_tokens"] == 16000

    def test_openai_uses_the_responses_api_without_storing(self):
        settings = Settings(llm_provider="openai", openai_api_key="test-key")
        model = create_llm_provider(settings).get_chat_model()
        payload = model._get_request_payload([HumanMessage("hi")])

        assert "input" in payload  # Responses API; Chat Completions uses "messages"
        assert payload["store"] is False
        assert payload["include"] == ["reasoning.encrypted_content"]
        assert "temperature" not in payload

    def test_ollama_keeps_a_low_temperature(self):
        assert create_llm_provider(Settings()).get_chat_model().temperature == 0.1
