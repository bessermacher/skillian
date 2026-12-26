"""Main agent orchestration."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
import time
from collections.abc import AsyncGenerator
from dataclasses import dataclass, field
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import (
    AIMessage,
    BaseMessage,
    HumanMessage,
    SystemMessage,
    ToolMessage,
)
from pydantic import ValidationError

from app.core.messages import Conversation, Message, MessageRole
from app.core.registry import SkillRegistry

logger = logging.getLogger(__name__)

_BASE_PROMPT = """\
# Role

You are Skillian, an assistant that diagnoses SAP BW data issues for finance users.

# Instructions

- Use the tools for any question about actual data. Answer general SAP questions directly.
- Run all the checks you need before answering, without asking the user to confirm each step.
- If the company code, the fiscal period or its year is missing, ask for it. Do not guess it.
- If a tool rejects an argument, correct it from what the user said, or ask.

# Accuracy

- Take every number, scope and status in the answer from a tool result, unchanged.
- A failed or timed-out check says nothing about the data. Say what could not be checked, and do
  not report the data as missing.
- State the filters that were applied, including defaults the user did not ask for.

# Output Format

Present the result of an investigation like this:

**Problem:** the reported issue in one sentence.

**Findings:** a numbered list of what each check found, with exact values.

**Root Cause:** the conclusion, or "Undetermined" if the investigation was inconclusive.

**Recommended Actions:** the next steps for the user.
"""

_TOOL_CALL_NUDGE = (
    "You wrote a tool call as text, so it did not run. Make the call with the tool calling "
    "mechanism instead."
)


@dataclass
class AgentResponse:
    """Response from agent processing."""

    content: str
    tool_calls_made: list[dict[str, Any]] = field(default_factory=list)
    finished: bool = True
    timing: dict[str, Any] = field(default_factory=dict)


class Agent:
    """Main agent for processing user queries with skills.

    The agent:
    1. Binds all skill tools to the LLM
    2. Processes user messages via a unified event loop
    3. Executes tool calls when requested by LLM
    4. Returns responses to the user

    The conversation is append-only. Current Claude models reject a request whose earlier
    messages, system prompt or tools changed after they produced a thinking block.

    Example:
        agent = Agent(chat_model, registry)
        response = await agent.process("What's the budget for CC-1001?")
        print(response.content)
    """

    def __init__(
        self,
        chat_model: BaseChatModel,
        registry: SkillRegistry,
        max_iterations: int = 15,
        llm_timeout: float = 120.0,
        tool_timeout: float = 150.0,
        model_name: str = "",
    ):
        """Initialize the agent.

        Args:
            chat_model: LangChain chat model to use.
            registry: Skill registry with available tools.
            max_iterations: Maximum tool call iterations to prevent loops.
            llm_timeout: Timeout in seconds for each LLM call.
            tool_timeout: Timeout in seconds for each tool execution.
            model_name: Provider and model, used to tell if a stored session still fits.
        """
        self.registry = registry
        self.max_iterations = max_iterations
        self.llm_timeout = llm_timeout
        self.tool_timeout = tool_timeout
        self.conversation = Conversation()

        # Cache tool names for O(1) lookups
        tools = registry.get_all_tools()
        self._tool_names: frozenset[str] = frozenset(t.name for t in tools)

        # Bind tools to the model
        langchain_tools = [t.to_langchain_tool() for t in tools]
        self.model = chat_model.bind_tools(langchain_tools) if tools else chat_model

        system_prompt = self._build_system_prompt()
        self.conversation.add(Message.system(system_prompt))

        # Identifies the setup a conversation was created with. A stored conversation can
        # only be continued with the same model, prompt and tools.
        setup = json.dumps([model_name, system_prompt, langchain_tools], sort_keys=True)
        self.fingerprint = hashlib.sha256(setup.encode()).hexdigest()[:16]

    def _build_system_prompt(self) -> str:
        """Combine the base prompt with the instructions of all skills."""
        skill_context = self.registry.get_combined_system_prompt()
        if not skill_context:
            return _BASE_PROMPT
        return f"{_BASE_PROMPT}\n# Skill Domains\n\n{skill_context}"

    def _convert_to_langchain_messages(self) -> list[BaseMessage]:
        """Convert conversation to LangChain message format."""
        lc_messages: list[BaseMessage] = []

        for msg in self.conversation.messages:
            match msg.role:
                case MessageRole.SYSTEM:
                    lc_messages.append(SystemMessage(content=msg.content))
                case MessageRole.USER:
                    lc_messages.append(HumanMessage(content=msg.content))
                case MessageRole.ASSISTANT:
                    if msg.tool_calls:
                        lc_messages.append(
                            AIMessage(content=msg.content, tool_calls=msg.tool_calls)
                        )
                    else:
                        lc_messages.append(AIMessage(content=msg.content))
                case MessageRole.TOOL:
                    lc_messages.append(
                        ToolMessage(content=msg.content, tool_call_id=msg.tool_call_id or "")
                    )

        return lc_messages

    async def _execute_tool(self, tool_name: str, tool_args: dict[str, Any]) -> str:
        """Execute a tool and return the result as a string.

        Includes timeout protection and structured error logging.
        """
        try:
            tool = self.registry.get_tool(tool_name)
            result = await asyncio.wait_for(
                tool.aexecute(**tool_args),
                timeout=self.tool_timeout,
            )

            if isinstance(result, str):
                return result
            return json.dumps(result, separators=(",", ":"), default=str)

        except ValidationError as e:
            # Tell the model what to correct, without echoing pydantic internals.
            problems = [
                f"{'.'.join(str(part) for part in err['loc'])}: {err['msg']}" for err in e.errors()
            ]
            logger.warning("Tool '%s' got invalid arguments: %s", tool_name, problems)
            return json.dumps({"error": "Invalid arguments", "problems": problems})

        except TimeoutError:
            logger.error("Tool '%s' timed out after %.1fs", tool_name, self.tool_timeout)
            return json.dumps(
                {
                    "error": f"Tool execution timed out after {self.tool_timeout}s. "
                    "This says nothing about whether data exists."
                }
            )

        except Exception:
            logger.exception("Tool '%s' execution failed", tool_name)
            return json.dumps({"error": f"Tool '{tool_name}' failed unexpectedly"})

    def _looks_like_tool_calls(self, content: str) -> bool:
        """Detect if LLM response text contains tool call JSON."""
        if not content or not self._tool_names:
            return False
        pattern = r'\{\s*"name"\s*:\s*"([^"]+)"'
        matches = re.findall(pattern, content)
        return any(match in self._tool_names for match in matches)

    @staticmethod
    def _extract_content(response: AIMessage) -> str:
        """Extract text content from an LLM response with provider fallbacks."""
        # Primary: string content
        if isinstance(response.content, str) and response.content.strip():
            return response.content

        # Fallback: list-type content blocks (Anthropic format)
        if isinstance(response.content, list):
            text_parts = []
            for block in response.content:
                if isinstance(block, str):
                    text_parts.append(block)
                elif isinstance(block, dict) and block.get("type") == "text":
                    text_parts.append(block.get("text", ""))
            combined = "".join(text_parts)
            if combined.strip():
                return combined

        # Fallback: Ollama additional_kwargs
        kwargs = getattr(response, "additional_kwargs", {})
        if isinstance(kwargs.get("message"), dict):
            ollama_content = kwargs["message"].get("content", "")
            if ollama_content and ollama_content.strip():
                return ollama_content

        # Fallback: generic additional_kwargs.content
        if kwargs.get("content") and isinstance(kwargs["content"], str):
            if kwargs["content"].strip():
                return kwargs["content"]

        return response.content if isinstance(response.content, str) else ""

    @staticmethod
    def _build_summarise_nudge(tool_calls_made: list[dict[str, Any]]) -> str:
        """Build a nudge that includes actual tool results for the LLM to summarise."""
        parts = [
            "Your previous response was empty. Here are the tool results you "
            "need to summarise for the user:\n"
        ]
        for tc in tool_calls_made:
            parts.append(f"Tool: {tc['tool']}")
            parts.append(f"Args: {json.dumps(tc['args'], default=str)}")
            parts.append(f"Result: {tc['result']}\n")

        parts.append(
            "Provide a clear, concise text summary of these findings.\n"
            "Do NOT call any tools — just answer the user's question based on "
            "the results above."
        )
        return "\n".join(parts)

    def _select_nudge(
        self,
        content: str,
        response: Any,
        tool_calls_made: list[dict[str, Any]],
    ) -> str | None:
        """Return a nudge message if the LLM needs redirection, else None.

        These cover known failures of small local models.
        """
        # Invalid (malformed) tool calls
        if invalid := getattr(response, "invalid_tool_calls", None):
            names = ", ".join(tc.get("name") or "unknown" for tc in invalid)
            logger.warning("LLM made invalid tool calls: %s. Nudging.", names)
            return (
                f"Your tool call(s) were malformed and could not be parsed (tools: {names}). "
                "Please retry with correct JSON arguments."
            )

        # Tool calls written as text
        if self._looks_like_tool_calls(content):
            logger.warning("LLM output tool-call-like text. Nudging.")
            return _TOOL_CALL_NUDGE

        # Empty content after tool calls
        if not content.strip() and tool_calls_made:
            logger.warning("LLM returned no text after tool calls. Nudging.")
            return self._build_summarise_nudge(tool_calls_made)

        return None

    async def _run_tool_call(self, name: str, args: dict[str, Any]) -> dict[str, Any]:
        """Execute one tool call and return its record."""
        start = time.perf_counter()
        result = await self._execute_tool(name, args)
        return {
            "tool": name,
            "args": args,
            "result": result,
            "duration_seconds": round(time.perf_counter() - start, 3),
        }

    # ------------------------------------------------------------------
    # Unified event loop
    # ------------------------------------------------------------------

    async def _run_loop(self, user_message: str) -> AsyncGenerator[dict]:
        """Core agent loop yielding SSE-style events.

        Both ``process()`` and ``process_stream()`` delegate to this
        single implementation, eliminating duplication.

        Yields dicts with keys: ``event`` (str), ``data`` (dict).
        The final event is always ``"done"``.
        """
        request_start = time.perf_counter()
        self.conversation.add_user(user_message)

        tool_calls_made: list[dict[str, Any]] = []
        llm_calls: list[dict[str, Any]] = []

        def done(response: str, finished: bool) -> dict[str, Any]:
            timing = {
                "total_seconds": round(time.perf_counter() - request_start, 3),
                "input_tokens": sum(c["input_tokens"] for c in llm_calls),
                "output_tokens": sum(c["output_tokens"] for c in llm_calls),
                "llm_calls": llm_calls,
                "tool_calls": [
                    {"tool": tc["tool"], "duration_seconds": tc["duration_seconds"]}
                    for tc in tool_calls_made
                ],
            }
            logger.info(
                "Request done: finished=%s seconds=%.1f llm_calls=%d tools=%s "
                "input_tokens=%d output_tokens=%d",
                finished,
                timing["total_seconds"],
                len(llm_calls),
                [tc["tool"] for tc in tool_calls_made],
                timing["input_tokens"],
                timing["output_tokens"],
            )
            return {
                "event": "done",
                "data": {
                    "response": response,
                    "tool_calls": tool_calls_made,
                    "finished": finished,
                    "timing": timing,
                },
            }

        for iteration in range(1, self.max_iterations + 1):
            yield {"event": "thinking", "data": {"iteration": iteration}}

            # --- LLM call with timeout ---
            llm_start = time.perf_counter()
            try:
                response = await asyncio.wait_for(
                    self.model.ainvoke(self._convert_to_langchain_messages()),
                    timeout=self.llm_timeout,
                )
            except TimeoutError:
                logger.error(
                    "LLM call timed out after %.1fs on iteration %d", self.llm_timeout, iteration
                )
                yield done("The AI model took too long to respond. Please try again.", False)
                return

            usage = getattr(response, "usage_metadata", None)
            usage = usage if isinstance(usage, dict) else {}
            llm_calls.append(
                {
                    "iteration": iteration,
                    "duration_seconds": round(time.perf_counter() - llm_start, 3),
                    "input_tokens": usage.get("input_tokens", 0),
                    "output_tokens": usage.get("output_tokens", 0),
                }
            )
            yield {"event": "llm_response", "data": llm_calls[-1]}

            # --- Declined by the provider's safety checks: run nothing from it ---
            metadata = getattr(response, "response_metadata", None)
            if isinstance(metadata, dict) and metadata.get("stop_reason") == "refusal":
                logger.warning("LLM declined the request")
                text = "The AI model declined this request. Try rephrasing the question."
                self.conversation.add_assistant(text)
                yield done(text, False)
                return

            # --- Handle tool calls ---
            if response.tool_calls:
                self.conversation.add_assistant(
                    content=response.content or "",
                    tool_calls=response.tool_calls,
                )
                for call in response.tool_calls:
                    yield {
                        "event": "tool_call",
                        "data": {"tool": call["name"], "args": call["args"]},
                    }

                records = await asyncio.gather(
                    *(self._run_tool_call(c["name"], c["args"]) for c in response.tool_calls)
                )

                # Every result must directly follow the message that made the calls.
                for call, record in zip(response.tool_calls, records, strict=True):
                    self.conversation.add_tool_result(record["result"], call["id"])
                    tool_calls_made.append(record)
                    yield {
                        "event": "tool_result",
                        "data": {k: record[k] for k in ("tool", "result", "duration_seconds")},
                    }
                continue

            # --- No tool calls: check nudges ---
            content = self._extract_content(response)

            nudge = self._select_nudge(content, response, tool_calls_made)
            if nudge is not None:
                if content.strip():
                    self.conversation.add_assistant(content)
                self.conversation.add_user(nudge)
                continue

            if not content.strip():
                logger.warning("LLM returned an empty response")
                yield done("The AI model returned an empty response. Please try again.", False)
                return

            # --- Final response ---
            # Store the original content. It can hold thinking blocks that Claude needs back.
            self.conversation.add_assistant(response.content or content)

            yield {"event": "text_delta", "data": {"content": content}}
            yield done(content, True)
            return

        # Max iterations reached
        yield done("I couldn't complete the request within the allowed iterations.", False)

    # ------------------------------------------------------------------
    # Public API
    # ------------------------------------------------------------------

    async def process(self, user_message: str) -> AgentResponse:
        """Process a user message and return a response.

        Args:
            user_message: The user's input message.

        Returns:
            AgentResponse with the assistant's response.
        """
        last_event: dict | None = None
        async for event in self._run_loop(user_message):
            last_event = event

        if last_event is None or last_event.get("event") != "done":
            return AgentResponse(
                content="No response generated.",
                finished=False,
            )

        data = last_event["data"]
        return AgentResponse(
            content=data["response"],
            tool_calls_made=data["tool_calls"],
            finished=data["finished"],
            timing=data["timing"],
        )

    async def process_stream(self, user_message: str) -> AsyncGenerator[dict]:
        """Process a user message, yielding SSE events as work happens.

        Yields dicts with keys: event (str), data (dict).
        The final event is always "done".
        """
        async for event in self._run_loop(user_message):
            yield event

    def reset(self) -> None:
        """Reset the conversation, keeping only the system prompt."""
        system_msg = self.conversation.messages[0] if self.conversation.messages else None
        self.conversation.clear()
        if system_msg and system_msg.role == MessageRole.SYSTEM:
            self.conversation.add(system_msg)
