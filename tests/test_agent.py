"""Tests for Agent."""

import asyncio
import json
from dataclasses import replace
from itertools import pairwise
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest
from langchain_anthropic import ChatAnthropic
from langchain_core.messages import AIMessage
from pydantic import BaseModel

from app.api.sessions import _deserialize_conversation, _serialize_conversation
from app.core import Agent, ConfiguredSkill, SkillLoader, SkillRegistry, Tool


class DummyInput(BaseModel):
    query: str


def dummy_tool_func(query: str) -> dict:
    return {"result": f"Processed: {query}"}


def create_dummy_skill() -> ConfiguredSkill:
    return ConfiguredSkill(
        name="dummy",
        description="Dummy skill for testing",
        system_prompt="You are a dummy assistant.",
        tools=[
            Tool(
                name="dummy_query",
                description="A dummy query tool",
                function=dummy_tool_func,
                input_schema=DummyInput,
            )
        ],
    )


class TestAgent:
    @pytest.fixture
    def registry(self):
        reg = SkillRegistry()
        reg.register(create_dummy_skill())
        return reg

    @pytest.fixture
    def mock_model(self):
        model = MagicMock()
        model.bind_tools = MagicMock(return_value=model)
        return model

    def test_agent_creates_with_empty_registry(self, mock_model):
        registry = SkillRegistry()
        agent = Agent(mock_model, registry)
        assert agent is not None
        # Should not call bind_tools with no tools
        mock_model.bind_tools.assert_not_called()

    def test_agent_binds_tools(self, mock_model, registry):
        _agent = Agent(mock_model, registry)  # noqa: F841
        mock_model.bind_tools.assert_called_once()

    def test_agent_has_system_prompt(self, mock_model, registry):
        agent = Agent(mock_model, registry)
        assert len(agent.conversation) == 1
        assert agent.conversation.messages[0].content is not None

    @pytest.mark.asyncio
    async def test_process_simple_response(self, mock_model, registry):
        # Mock a simple response without tool calls
        mock_response = MagicMock()
        mock_response.content = "Hello! How can I help?"
        mock_response.tool_calls = None
        mock_response.invalid_tool_calls = []

        mock_model.ainvoke = AsyncMock(return_value=mock_response)
        mock_model.bind_tools = MagicMock(return_value=mock_model)

        agent = Agent(mock_model, registry)
        response = await agent.process("Hello")

        assert response.content == "Hello! How can I help?"
        assert response.finished is True
        assert len(response.tool_calls_made) == 0

    @pytest.mark.asyncio
    async def test_process_with_tool_call(self, mock_model, registry):
        # First response has tool call
        tool_call_response = MagicMock()
        tool_call_response.content = ""
        tool_call_response.tool_calls = [
            {"id": "call_123", "name": "dummy_query", "args": {"query": "test"}}
        ]

        # Second response is final
        final_response = MagicMock()
        final_response.content = "The result is: Processed: test"
        final_response.tool_calls = None
        final_response.invalid_tool_calls = []

        mock_model.ainvoke = AsyncMock(side_effect=[tool_call_response, final_response])
        mock_model.bind_tools = MagicMock(return_value=mock_model)

        agent = Agent(mock_model, registry)
        response = await agent.process("Query something")

        assert "Processed: test" in response.content
        assert response.finished is True
        assert len(response.tool_calls_made) == 1
        assert response.tool_calls_made[0]["tool"] == "dummy_query"

    @pytest.mark.asyncio
    async def test_process_nudges_on_text_tool_calls(self, mock_model, registry):
        """When LLM outputs tool calls as text, agent should nudge and retry."""
        # First response: tool call as text (no actual tool_calls)
        text_response = MagicMock()
        text_response.content = (
            'I will call the tool now:\n{"name": "dummy_query", "arguments": {"query": "test"}}'
        )
        text_response.tool_calls = []
        text_response.invalid_tool_calls = []

        # Second response: proper tool call
        tool_call_response = MagicMock()
        tool_call_response.content = ""
        tool_call_response.tool_calls = [
            {"id": "call_456", "name": "dummy_query", "args": {"query": "test"}}
        ]

        # Third response: final answer
        final_response = MagicMock()
        final_response.content = "The result is: Processed: test"
        final_response.tool_calls = []
        final_response.invalid_tool_calls = []

        mock_model.ainvoke = AsyncMock(
            side_effect=[text_response, tool_call_response, final_response]
        )
        mock_model.bind_tools = MagicMock(return_value=mock_model)

        agent = Agent(mock_model, registry)
        response = await agent.process("Query something")

        assert response.finished is True
        assert len(response.tool_calls_made) == 1
        assert "Processed: test" in response.content
        # Verify the nudge message was added to conversation
        nudge_messages = [
            m
            for m in agent.conversation.messages
            if m.role.value == "user" and "tool calling mechanism" in m.content
        ]
        assert len(nudge_messages) == 1

    @pytest.mark.asyncio
    async def test_process_handles_invalid_tool_calls(self, mock_model, registry):
        """When LLM makes malformed tool calls, agent should nudge and retry."""
        # First response: invalid tool call
        invalid_response = MagicMock()
        invalid_response.content = ""
        invalid_response.tool_calls = []
        invalid_response.invalid_tool_calls = [
            {
                "name": "dummy_query",
                "args": "{bad json",
                "id": "call_bad",
                "error": "parse error",
            }
        ]

        # Second response: proper tool call
        tool_call_response = MagicMock()
        tool_call_response.content = ""
        tool_call_response.tool_calls = [
            {"id": "call_789", "name": "dummy_query", "args": {"query": "test"}}
        ]

        # Third response: final answer
        final_response = MagicMock()
        final_response.content = "Done."
        final_response.tool_calls = []
        final_response.invalid_tool_calls = []

        mock_model.ainvoke = AsyncMock(
            side_effect=[invalid_response, tool_call_response, final_response]
        )
        mock_model.bind_tools = MagicMock(return_value=mock_model)

        agent = Agent(mock_model, registry)
        response = await agent.process("Query something")

        assert response.finished is True
        assert len(response.tool_calls_made) == 1

    @pytest.mark.asyncio
    async def test_process_no_false_positive_on_json_response(self, mock_model, registry):
        """Normal JSON in response should not trigger the nudge."""
        mock_response = MagicMock()
        mock_response.content = '{"result": "some data", "name": "not_a_tool"}'
        mock_response.tool_calls = []
        mock_response.invalid_tool_calls = []

        mock_model.ainvoke = AsyncMock(return_value=mock_response)
        mock_model.bind_tools = MagicMock(return_value=mock_model)

        agent = Agent(mock_model, registry)
        response = await agent.process("Show me data")

        assert response.finished is True
        # Should NOT have any nudge messages
        nudge_messages = [
            m
            for m in agent.conversation.messages
            if m.role.value == "user" and "tool calling mechanism" in m.content
        ]
        assert len(nudge_messages) == 0

    def test_reset_keeps_system_prompt(self, mock_model, registry):
        agent = Agent(mock_model, registry)
        agent.conversation.add_user("Test message")

        assert len(agent.conversation) == 2

        agent.reset()

        assert len(agent.conversation) == 1
        assert agent.conversation.messages[0].role.value == "system"


def reply(content="", tool_calls=None, **kwargs) -> AIMessage:
    return AIMessage(content=content, tool_calls=tool_calls or [], **kwargs)


def call(name, call_id="c1", **args) -> dict:
    return {"name": name, "args": args, "id": call_id}


def investigate(call_id, company_code, fiscal_period) -> dict:
    return call(
        "run_investigation", call_id, company_code=company_code, fiscal_period=fiscal_period
    )


def make_agent(replies, connector=None, **kwargs) -> Agent:
    """Agent with the real skills (or a dummy one) and a scripted model."""
    model = MagicMock()
    model.bind_tools = MagicMock(return_value=model)
    model.ainvoke = AsyncMock(side_effect=replies)
    registry = SkillRegistry()
    if connector is None:
        registry.register(create_dummy_skill())
    else:
        for skill in SkillLoader(Path("app/skills"), {"datasphere": connector}).load_all_skills():
            registry.register(skill)
    return Agent(model, registry, **kwargs)


class TestInvestigationFlow:
    async def test_two_companies_in_one_turn_are_both_investigated(self, fixture_connector):
        agent = make_agent(
            [
                reply(
                    tool_calls=[
                        call(
                            "run_investigation", "a", company_code="1110", fiscal_period="2024012"
                        ),
                        call(
                            "run_investigation", "b", company_code="2200", fiscal_period="2025001"
                        ),
                    ]
                ),
                reply("Summary"),
            ],
            fixture_connector,
        )
        response = await agent.process("1110 in Dec 24 and 2200 in Jan 25")

        outcomes = [json.loads(tc["result"])["outcome"] for tc in response.tool_calls_made]
        assert outcomes == ["data_present", "not_in_scope"]

        # Claude requires every result directly after the message with the calls.
        roles = [m.role.value for m in agent.conversation.messages]
        assert roles == ["system", "user", "assistant", "tool", "tool", "assistant"]
        assert [m.tool_call_id for m in agent.conversation.messages[3:5]] == ["a", "b"]

    async def test_invalid_arguments_are_explained_to_the_model(self, fixture_connector):
        agent = make_agent(
            [
                reply(tool_calls=[call("run_investigation", company_code="1110")]),
                reply("Which period?"),
            ],
            fixture_connector,
        )
        response = await agent.process("Data missing for 1110")

        result = json.loads(response.tool_calls_made[0]["result"])
        assert result == {
            "error": "Invalid arguments",
            "problems": ["fiscal_period: Field required"],
        }


class TestConversationHistory:
    async def test_history_is_append_only(self, fixture_connector):
        """Claude rejects thinking blocks if anything before them changed."""
        thinking = {"type": "thinking", "thinking": "", "signature": "sig"}
        args = {"company_code": "1110", "fiscal_period": "2024012"}
        tool_use = {"type": "tool_use", "id": "c1", "name": "run_investigation", "input": args}
        agent = make_agent(
            [
                reply([thinking, tool_use], [call("run_investigation", **args)]),
                reply([thinking, {"type": "text", "text": "First answer"}]),
                reply("Second answer"),
            ],
            fixture_connector,
        )
        first = await agent.process("Question")
        # Same round trip as a session in the database
        agent.conversation = _deserialize_conversation(
            json.loads(json.dumps(_serialize_conversation(agent.conversation)))
        )
        await agent.process("Follow-up")

        assert first.content == "First answer"
        claude = ChatAnthropic(model="claude-sonnet-5-6", api_key="x", max_tokens=16000)
        sent = [claude._get_request_payload(c.args[0]) for c in agent.model.ainvoke.call_args_list]
        assert len(sent) == 3
        for earlier, later in pairwise(sent):
            assert later["system"] == earlier["system"]
            assert later["messages"][: len(earlier["messages"])] == earlier["messages"]
        assert sent[2]["messages"][3]["content"][0] == thinking

    def test_fingerprint_changes_with_model_and_tools(self, fixture_connector):
        base = make_agent([], fixture_connector, model_name="a")
        assert base.fingerprint == make_agent([], fixture_connector, model_name="a").fingerprint
        assert base.fingerprint != make_agent([], fixture_connector, model_name="b").fingerprint
        assert base.fingerprint != make_agent([], model_name="a").fingerprint


class TestModelFailures:
    async def test_refusal_ends_the_request_without_running_tools(self):
        agent = make_agent(
            [
                reply(
                    tool_calls=[call("dummy_query", query="x")],
                    response_metadata={"stop_reason": "refusal"},
                )
            ]
        )
        response = await agent.process("Question")
        assert response.finished is False
        assert response.tool_calls_made == []
        assert "declined" in response.content

    async def test_empty_reply_after_tools_is_retried_with_the_results(self):
        agent = make_agent(
            [reply(tool_calls=[call("dummy_query", query="x")]), reply(""), reply("Done")]
        )
        response = await agent.process("Question")
        assert response.content == "Done"
        assert "Processed: x" in agent.conversation.messages[-2].content
        # Claude rejects empty messages, so the empty reply is not kept.
        assert agent.conversation.messages[-3].role == "tool"

    async def test_empty_reply_without_tools_is_reported(self):
        response = await make_agent([reply("")]).process("Question")
        assert response.finished is False
        assert "empty response" in response.content

    async def test_tool_timeout_is_not_missing_data(self):
        async def slow(query: str) -> str:
            await asyncio.sleep(1)

        agent = make_agent(
            [reply(tool_calls=[call("dummy_query", query="x")]), reply("Done")], tool_timeout=0.01
        )
        tool = agent.registry.get_all_skills()[0].tools[0]
        agent.registry.get_all_skills()[0].tools[0] = replace(tool, function=slow)
        response = await agent.process("Question")
        assert "timed out" in response.tool_calls_made[0]["result"]


async def test_timing_includes_token_usage():
    usage = {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120}
    agent = make_agent(
        [
            reply(tool_calls=[call("dummy_query", query="x")], usage_metadata=usage),
            reply("Done", usage_metadata=usage),
        ]
    )
    response = await agent.process("Question")
    assert response.timing["input_tokens"] == 200
    assert response.timing["output_tokens"] == 40
    assert [c["input_tokens"] for c in response.timing["llm_calls"]] == [100, 100]
