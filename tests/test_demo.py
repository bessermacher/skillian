"""Tests for the demo command and the scripted stand-in model."""

import anthropic
import httpx
import httpx2
import pytest
from langchain_core.messages import HumanMessage

from app.cli import demo_commands as demo
from app.config import Settings
from app.llm.scripted import ScriptedChatModel, _parse


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("No data for company 2200 in January 2025", (["2200"], "2025001")),
        ("companies 2200 and 4400, Dec 2024", (["2200", "4400"], "2024012")),
        ("CompCode 4400, 01/2025", (["4400"], "2025001")),
        ("ZCOMPCODE 2200, 0FISCPER 2025001", (["2200"], "2025001")),
        ("company 1110", (["1110"], None)),
        ("hello", ([], None)),
    ],
)
def test_parse(text, expected):
    assert _parse(text) == expected


def test_scripted_model_says_that_it_is_not_an_ai():
    assert "No AI model is connected" in ScriptedChatModel().invoke([HumanMessage("Hi")]).text


def test_scripted_model_understands_forecast():
    question = HumanMessage("Forecast is missing for company 1110 in December 2024")
    call = ScriptedChatModel().invoke([question]).tool_calls[0]
    assert call["args"]["version"] == "021"


def test_ollama_problem(monkeypatch):
    settings = Settings(ollama_model="a:1")

    def respond(models):
        request = httpx.Request("GET", "http://ollama")
        body = {"models": [{"name": m} for m in models]}
        monkeypatch.setattr(
            demo.httpx, "get", lambda *a, **k: httpx.Response(200, json=body, request=request)
        )

    respond(["a:1"])
    assert demo.ollama_problem(settings) is None
    respond(["b:1"])
    assert "it has: b:1" in demo.ollama_problem(settings)

    def refuse(*args, **kwargs):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(demo.httpx, "get", refuse)
    assert "not running" in demo.ollama_problem(settings)


@pytest.mark.parametrize(
    ("status", "expected"),
    [(200, None), (401, "rejected ANTHROPIC_API_KEY"), (404, "Set ANTHROPIC_MODEL=claude-")],
)
def test_anthropic_problem(monkeypatch, status, expected):
    body = {"id": "m", "type": "model", "display_name": "M", "created_at": "2026-01-01T00:00:00Z"}
    transport = httpx2.MockTransport(lambda request: httpx2.Response(status, json=body))
    real = anthropic.Anthropic
    monkeypatch.setattr(
        anthropic,
        "Anthropic",
        lambda **kwargs: real(**kwargs, http_client=httpx2.Client(transport=transport)),
    )
    problem = demo.anthropic_problem(Settings(llm_provider="anthropic", anthropic_api_key="k"))
    assert problem is None if expected is None else expected in problem
