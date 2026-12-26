"""OpenAI LLM provider (optional alternative)."""

from dataclasses import dataclass

from langchain_core.language_models import BaseChatModel
from langchain_openai import ChatOpenAI


@dataclass
class OpenAIProvider:
    """OpenAI provider.

    Uses the Responses API, because GPT-6 models only support function calling in Chat
    Completions with reasoning turned off.
    """

    api_key: str
    model: str
    temperature: float | None = None

    def get_chat_model(self) -> BaseChatModel:
        """Return OpenAI chat model."""
        return ChatOpenAI(
            api_key=self.api_key,
            model=self.model,
            temperature=self.temperature,
            use_responses_api=True,
            # The Responses API stores requests by default, and ours hold financial data.
            # Reasoning then has to come back encrypted, to be sent again in the next call.
            store=False,
            include=["reasoning.encrypted_content"],
        )

    @property
    def model_name(self) -> str:
        return self.model

    @property
    def provider_name(self) -> str:
        return "openai"
