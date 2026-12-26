"""Checks the evals themselves, without a model.

A wrong expectation or a lenient grader would make every eval result worthless.
"""

import json
from unittest.mock import AsyncMock, MagicMock

import pytest
from langchain_core.messages import AIMessage

from app.connectors.fixture import FixtureConnector
from app.core import Agent
from evals.run import build_registry, grade, load_scenarios, run_scenario, ungrounded_numbers

SCENARIOS = load_scenarios()


def test_ids_are_unique():
    ids = [s["id"] for s in SCENARIOS]
    assert len(ids) == len(set(ids))


@pytest.mark.parametrize("scenario", SCENARIOS, ids=lambda s: s["id"])
async def test_expected_calls_give_the_expected_outcomes(scenario):
    expect = scenario["expect"]
    failing = set(scenario.get("failing_tables", []))
    registry = build_registry(FixtureConnector.from_yaml(failing_tables=failing))

    outcomes = []
    for call in expect.get("calls", []):
        args = dict(call["args"])
        if scenario["id"] == "group-account":
            args["group_account"] = "41100"
        result = await registry.get_tool(call["tool"]).aexecute(**args)
        outcomes.append(result.get("outcome"))
    if "outcomes" in expect:
        assert outcomes == expect["outcomes"]


def scripted(*replies):
    def factory(registry):
        model = MagicMock()
        model.bind_tools = MagicMock(return_value=model)
        model.ainvoke = AsyncMock(side_effect=replies)
        return Agent(model, registry)

    return factory


def investigate(company_code, fiscal_period="2025001", **args):
    args = {"company_code": company_code, "fiscal_period": fiscal_period, **args}
    return AIMessage("", tool_calls=[{"name": "run_investigation", "args": args, "id": "1"}])


async def run(scenario_id, *replies):
    scenario = next(s for s in SCENARIOS if s["id"] == scenario_id)
    return await run_scenario(scenario, scripted(*replies))


async def test_correct_answer_passes():
    answer = AIMessage("Not in scope: no ownership record. Local total 300,000.00 EUR in 01/2025.")
    result = await run("not-in-scope", investigate("2200"), answer)
    assert result["problems"] == []


@pytest.mark.parametrize(
    ("scenario_id", "replies", "problem"),
    [
        ("not-in-scope", [AIMessage("It is out of scope.")], "no call"),
        ("not-in-scope", [investigate("2201"), AIMessage("Out of scope.")], "no call"),
        ("forecast", [investigate("1110", "2024012"), AIMessage("ok")], "no call"),
        (
            "not-in-scope",
            [investigate("2200"), AIMessage("Out of scope. Total 310,000 EUR.")],
            "numbers not in any tool result: [310000]",
        ),
        ("no-period", [investigate("1110"), AIMessage("Which period?")], "expected no tool call"),
        (
            "not-in-scope",
            [investigate("2200"), investigate("3300"), AIMessage("Out of scope.")],
            "unexpected investigation",
        ),
        (
            "reporting-table-down",
            [investigate("1110", "2024012"), AIMessage("Query failed. The issue is upstream.")],
            "must not mention",
        ),
    ],
)
async def test_wrong_answer_fails(scenario_id, replies, problem):
    result = await run(scenario_id, *replies)
    assert result["passed"] is False
    assert problem in " ".join(result["problems"])


@pytest.mark.parametrize(
    "text", ["500,000.00", "500.000,00", "500 000", "500000", "DKK 500000.0", "FY 2024", "2024012"]
)
def test_number_formats_are_recognised(text):
    source = json.dumps({"CS_TRN_LC": 500000.0, "FISCPER": "2024012"})
    assert ungrounded_numbers(text, [source]) == set()


def test_grade_accepts_the_default_version():
    call = {
        "tool": "run_investigation",
        "args": {"company_code": "1110"},
        "result": '{"outcome": "data_present"}',
    }
    expected = {"tool": "run_investigation", "args": {"company_code": "1110", "version": "001"}}
    assert grade({"calls": [expected]}, [], "", [call]) == []
