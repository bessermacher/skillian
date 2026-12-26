"""API routes."""

import json
import logging

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import StreamingResponse

from app.api.schemas import (
    ChatRequest,
    ChatResponse,
    ErrorResponse,
    HealthResponse,
    SessionInfo,
    SessionListResponse,
    SkillInfo,
    SkillsResponse,
    ToolCall,
)
from app.api.sessions import Session, SessionStore
from app.config import get_settings
from app.core.agent import AgentResponse
from app.dependencies import (
    get_llm_provider,
    get_session_store,
    get_skill_registry,
)

logger = logging.getLogger(__name__)

router = APIRouter()
health_router = APIRouter()  # stays open, for load balancers and container checks


# ------------------------------------------------------------------
# Helpers
# ------------------------------------------------------------------


def _build_chat_response(result: AgentResponse, session: Session) -> ChatResponse:
    """Convert an AgentResponse into a ChatResponse schema."""
    return ChatResponse(
        response=result.content,
        tool_calls=[
            ToolCall(
                tool=tc["tool"],
                args=tc["args"],
                result=tc["result"],
                duration_seconds=tc.get("duration_seconds"),
            )
            for tc in result.tool_calls_made
        ],
        session_id=session.session_id,
        finished=result.finished,
        timing=result.timing or None,
    )


def _failure_message(error: Exception) -> str:
    """Name the causes that the user can fix. Details of anything else stay in the log."""
    if "credit balance is too low" in str(error).lower():
        return "The Anthropic account has no credit left. Add credit in the Claude Console."
    match getattr(error, "status_code", None):  # set by the Anthropic and OpenAI clients
        case 401 | 403:
            return "The AI provider rejected the API key."
        case 404:
            return "The AI provider does not know the configured model."
        case 429 | 529:
            return "The AI provider is busy or a rate limit was reached. Try again in a minute."
    return "Failed to process message. Please try again."


async def _process_chat(
    session: Session, message: str, session_store: SessionStore
) -> ChatResponse:
    """Process a message, update session, and return a ChatResponse."""
    result = await session.agent.process(message)
    session.increment_messages()
    await session_store.update(session)
    return _build_chat_response(result, session)


# ------------------------------------------------------------------
# Health & Info
# ------------------------------------------------------------------


@health_router.get(
    "/health",
    response_model=HealthResponse,
    tags=["Health"],
)
async def health_check() -> HealthResponse:
    """Check application health status."""
    settings = get_settings()
    provider = get_llm_provider()
    registry = get_skill_registry()

    return HealthResponse(
        status="healthy",
        version=settings.app_version,
        environment=settings.env,
        llm_provider=provider.provider_name,
        llm_model=provider.model_name,
        skills_count=registry.skill_count,
        tools_count=registry.tool_count,
        demo_mode=settings.demo_mode,
    )


@router.get(
    "/skills",
    response_model=SkillsResponse,
    tags=["Info"],
)
async def list_skills() -> SkillsResponse:
    """List all registered skills and their tools."""
    registry = get_skill_registry()
    return SkillsResponse(
        skills=[
            SkillInfo(
                name=skill.name,
                description=skill.description,
                tools=[{"name": t.name, "description": t.description} for t in skill.tools],
            )
            for skill in registry.get_all_skills()
        ]
    )


# ------------------------------------------------------------------
# Chat
# ------------------------------------------------------------------


@router.post(
    "/chat",
    response_model=ChatResponse,
    responses={400: {"model": ErrorResponse}},
    tags=["Chat"],
)
async def chat(
    request: ChatRequest,
    session_store: SessionStore = Depends(get_session_store),
) -> ChatResponse:
    """Process a chat message with automatic session management.

    If session_id is provided, continues that conversation.
    If not provided, creates a new session automatically.
    Always returns session_id for conversation continuity.
    """
    try:
        session = None
        if request.session_id:
            session = await session_store.get(request.session_id)
            if not session:
                logger.warning("Session %s not found, creating new session", request.session_id)

        if not session:
            session = await session_store.create()
            logger.info("Created new session %s", session.session_id)

        return await _process_chat(session, request.message, session_store)
    except Exception as e:
        logger.exception("Chat processing failed")
        raise HTTPException(
            status_code=500,
            detail=_failure_message(e),
        )


@router.post(
    "/chat/stream",
    tags=["Chat"],
)
async def chat_stream(
    request: ChatRequest,
    session_store: SessionStore = Depends(get_session_store),
) -> StreamingResponse:
    """Process a chat message with real-time SSE progress events."""
    session = None
    if request.session_id:
        session = await session_store.get(request.session_id)

    if not session:
        session = await session_store.create()

    async def event_generator():
        try:
            async for event in session.agent.process_stream(request.message):
                event_type = event["event"]
                event_data = json.dumps(event["data"])
                yield f"event: {event_type}\ndata: {event_data}\n\n"

            session.increment_messages()
            await session_store.update(session)

            yield f"event: session\ndata: {json.dumps({'session_id': session.session_id})}\n\n"

        except Exception as e:
            logger.exception("Streaming chat failed")
            error_data = json.dumps({"message": _failure_message(e)})
            yield f"event: error\ndata: {error_data}\n\n"

    return StreamingResponse(
        event_generator(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
    )


# ------------------------------------------------------------------
# Sessions
# ------------------------------------------------------------------


@router.post(
    "/sessions",
    response_model=ChatResponse,
    tags=["Sessions"],
)
async def create_session_and_chat(
    request: ChatRequest,
    session_store: SessionStore = Depends(get_session_store),
) -> ChatResponse:
    """Create a new session and process the first message."""
    try:
        session = await session_store.create()
        return await _process_chat(session, request.message, session_store)
    except Exception as e:
        logger.exception("Failed to create session and process message")
        raise HTTPException(
            status_code=500,
            detail=_failure_message(e),
        )


@router.post(
    "/sessions/{session_id}/chat",
    response_model=ChatResponse,
    responses={404: {"model": ErrorResponse}},
    tags=["Sessions"],
)
async def session_chat(
    session_id: str,
    request: ChatRequest,
    session_store: SessionStore = Depends(get_session_store),
) -> ChatResponse:
    """Continue a conversation in an existing session."""
    session = await session_store.get(session_id)
    if not session:
        raise HTTPException(status_code=404, detail="Session not found")

    try:
        return await _process_chat(session, request.message, session_store)
    except Exception as e:
        logger.exception("Failed to process message in session %s", session_id)
        raise HTTPException(
            status_code=500,
            detail=_failure_message(e),
        )


@router.get(
    "/sessions",
    response_model=SessionListResponse,
    tags=["Sessions"],
)
async def list_sessions(
    session_store: SessionStore = Depends(get_session_store),
) -> SessionListResponse:
    """List all active sessions."""
    sessions = await session_store.list_all()
    return SessionListResponse(
        sessions=[
            SessionInfo(
                session_id=s.session_id,
                message_count=s.message_count,
                created_at=s.created_at.isoformat(),
            )
            for s in sessions
        ]
    )


@router.delete(
    "/sessions/{session_id}",
    tags=["Sessions"],
)
async def delete_session(
    session_id: str,
    session_store: SessionStore = Depends(get_session_store),
) -> dict:
    """Delete a session."""
    deleted = await session_store.delete(session_id)
    if not deleted:
        raise HTTPException(status_code=404, detail="Session not found")
    return {"status": "deleted", "session_id": session_id}
