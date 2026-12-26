"""Anthropic Claude LLM provider."""

from dataclasses import dataclass

from langchain_anthropic import ChatAnthropic
from langchain_core.language_models import BaseChatModel


@dataclass
class AnthropicProvider:
    """Anthropic Claude provider.

    Current Claude models reject non-default sampling settings such as temperature.
    ``effort`` controls how much they think instead.
    """

    api_key: str
    model: str
    effort: str = "medium"
    max_tokens: int = 16000  # thinking counts towards this limit

    def get_chat_model(self) -> BaseChatModel:
        """Return Anthropic chat model."""
        return ChatAnthropic(
            api_key=self.api_key,
            model=self.model,
            output_config={"effort": self.effort},
            max_tokens=self.max_tokens,
        )

    @property
    def model_name(self) -> str:
        return self.model

    @property
    def provider_name(self) -> str:
        return "anthropic"
