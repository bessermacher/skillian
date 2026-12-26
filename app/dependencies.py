"""FastAPI dependency injection."""

import secrets
from functools import lru_cache
from pathlib import Path

from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.api.sessions import SessionStore
from app.config import get_settings
from app.connectors.datasphere import DatasphereConnector
from app.connectors.fixture import FixtureConnector
from app.core import Agent, SkillRegistry
from app.core.skill_loader import SkillLoader
from app.db import get_session_factory
from app.llm import LLMProvider, create_llm_provider


@lru_cache
def get_llm_provider() -> LLMProvider:
    """Get cached LLM provider instance."""
    settings = get_settings()
    return create_llm_provider(settings)


@lru_cache
def get_datasphere_connector() -> DatasphereConnector | FixtureConnector | None:
    """Get cached Datasphere connector if configured, or offline data in demo mode."""
    settings = get_settings()

    if settings.demo_mode:
        return FixtureConnector.from_yaml()

    if not settings.datasphere_host:
        return None

    return DatasphereConnector(
        host=settings.datasphere_host,
        user=settings.datasphere_user,
        password=settings.datasphere_password,
        port=settings.datasphere_port,
        encrypt=settings.datasphere_encrypt,
        ssl_validate_certificate=settings.datasphere_ssl_validate_certificate,
        timeout=settings.datasphere_timeout,
        pool_size=settings.datasphere_pool_size,
    )


@lru_cache
def get_skill_loader() -> SkillLoader:
    """Get cached skill loader with connector factory."""
    connector_factory = {}

    datasphere = get_datasphere_connector()
    if datasphere:
        connector_factory["datasphere"] = datasphere

    return SkillLoader(
        skills_dir=Path("app/skills"),
        connector_factory=connector_factory,
    )


@lru_cache
def get_skill_registry() -> SkillRegistry:
    """Get cached skill registry with auto-discovered skills."""
    registry = SkillRegistry()
    loader = get_skill_loader()

    for skill in loader.load_all_skills():
        registry.register(skill)

    return registry


def get_agent() -> Agent:
    """Get a configured agent instance."""
    settings = get_settings()
    provider = get_llm_provider()
    return Agent(
        provider.get_chat_model(),
        get_skill_registry(),
        max_iterations=settings.max_iterations,
        llm_timeout=settings.llm_timeout,
        tool_timeout=settings.tool_timeout,
        model_name=f"{provider.provider_name}/{provider.model_name}",
    )


def get_session_store() -> SessionStore:
    """Get the session store."""
    return SessionStore(get_session_factory(), get_agent)


_bearer = HTTPBearer(auto_error=False)


def require_api_key(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> None:
    """Reject requests without the configured API key.

    This is one shared key: it keeps strangers out, but does not tell users apart.
    """
    api_key = get_settings().api_key
    if not api_key:
        return
    if credentials is None or not secrets.compare_digest(
        credentials.credentials.encode(), api_key.encode()
    ):
        raise HTTPException(status_code=401, detail="Missing or invalid API key")
