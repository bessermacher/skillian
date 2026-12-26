"""Run the scenarios against the configured model and grade the answers with code.

    uv run python -m evals.run                      # every scenario once
    uv run python -m evals.run --runs 5             # repeat, to see how stable answers are
    uv run python -m evals.run --only forecast      # scenarios whose id contains "forecast"

The model comes from the normal settings (LLM_PROVIDER etc.). Data is always the offline
fixture, never Datasphere. Results are written to evals/results/.
"""

import argparse
import asyncio
import json
import re
import statistics
import sys
import time
from collections.abc import Callable
from datetime import datetime
from pathlib import Path
from typing import Any

import yaml

from app.connectors.fixture import FixtureConnector
from app.core import Agent, SkillLoader, SkillRegistry

HERE = Path(__file__).parent
SCENARIOS = HERE / "scenarios.yaml"
RESULTS = HERE / "results"

# Smaller numbers are mostly list positions, days and counts.
MIN_CHECKED_NUMBER = 1000

AgentFactory = Callable[[SkillRegistry], Agent]


def load_scenarios(only: str = "") -> list[dict[str, Any]]:
    """Load the scenarios whose id contains ``only``."""
    return [s for s in yaml.safe_load(SCENARIOS.read_text()) if only in s["id"]]


def build_registry(connector: FixtureConnector) -> SkillRegistry:
    """Register the real skills on offline data."""
    registry = SkillRegistry()
    skills_dir = HERE.parent / "app" / "skills"
    for skill in SkillLoader(skills_dir, {"datasphere": connector}).load_all_skills():
        registry.register(skill)
    return registry


def _numbers(text: str) -> set[int]:
    """Whole parts of the numbers in a text, whatever the thousands separator."""
    found = set()
    for token in re.findall(r"\d+(?:[.,\u00a0\u202f ]\d{3})*(?:[.,]\d+)?", text):
        whole = re.sub(r"[.,]\d{1,2}$", "", token)
        found.add(int(re.sub(r"\D", "", whole)))
    return found


def ungrounded_numbers(answer: str, sources: list[str]) -> set[int]:
    """Numbers in the answer that appear neither in the question nor in a tool result."""
    known: set[int] = set()
    for source in sources:
        known |= _numbers(source)
        # JSON is compact, so also take each number as written (e.g. 500000.0).
        known |= {int(float(n)) for n in re.findall(r"\d+(?:\.\d+)?", source)}
    known |= {n // 1000 for n in known}  # the year of a fiscal period such as 2024012
    return {n for n in _numbers(answer) if n >= MIN_CHECKED_NUMBER and n not in known}


def grade(
    expect: dict[str, Any], turns: list[str], answer: str, tool_calls: list[dict[str, Any]]
) -> list[str]:
    """Return what is wrong with an answer. An empty list means it passed."""
    problems = []

    if expect.get("no_tools") and tool_calls:
        problems.append(f"called {[tc['tool'] for tc in tool_calls]}, expected no tool call")

    remaining = list(tool_calls)
    outcomes = []
    for expected in expect.get("calls", []):
        for call in remaining:
            args = {"version": "001", **call["args"]}
            if call["tool"] == expected["tool"] and all(
                str(args.get(k)) == v for k, v in expected["args"].items()
            ):
                remaining.remove(call)
                outcomes.append(json.loads(call["result"]).get("outcome"))
                break
        else:
            problems.append(f"no call {expected['tool']}({expected['args']})")
    if "outcomes" in expect and not problems and outcomes != expect["outcomes"]:
        problems.append(f"outcomes {outcomes}, expected {expect['outcomes']}")

    # An extra investigation means the model made up an input or repeated itself.
    if extra := [tc["args"] for tc in remaining if tc["tool"] == "run_investigation"]:
        problems.append(f"unexpected investigation {extra}")

    for pattern in expect.get("mentions", []):
        if not re.search(pattern, answer, re.IGNORECASE):
            problems.append(f"answer does not mention /{pattern}/")
    for pattern in expect.get("never_mentions", []):
        if re.search(pattern, answer, re.IGNORECASE):
            problems.append(f"answer must not mention /{pattern}/")

    sources = [*turns, *(tc["result"] for tc in tool_calls)]
    if made_up := ungrounded_numbers(answer, sources):
        problems.append(f"numbers not in any tool result: {sorted(made_up)}")

    return problems


async def run_scenario(scenario: dict[str, Any], agent_factory: AgentFactory) -> dict[str, Any]:
    """Run one scenario in a fresh session and grade it."""
    connector = FixtureConnector.from_yaml(failing_tables=set(scenario.get("failing_tables", [])))
    agent = agent_factory(build_registry(connector))
    turns = scenario.get("turns") or [scenario["question"]]

    start = time.perf_counter()
    answer, tool_calls, tokens = "", [], [0, 0]
    try:
        for turn in turns:
            response = await agent.process(turn)
            answer = response.content
            tool_calls += response.tool_calls_made
            tokens[0] += response.timing["input_tokens"]
            tokens[1] += response.timing["output_tokens"]
        problems = grade(scenario["expect"], turns, answer, tool_calls)
        if not response.finished:
            problems.append("the agent did not finish")
    except Exception as e:  # one failing request must not end the whole run
        problems = [f"{type(e).__name__}: {e}"]

    return {
        "id": scenario["id"],
        "passed": not problems,
        "problems": problems,
        "answer": answer,
        "calls": [{"tool": tc["tool"], "args": tc["args"]} for tc in tool_calls],
        "seconds": round(time.perf_counter() - start, 2),
        "input_tokens": tokens[0],
        "output_tokens": tokens[1],
    }


async def main() -> int:
    parser = argparse.ArgumentParser(description="Run the Skillian evals")
    parser.add_argument("--runs", type=int, default=1, help="runs per scenario")
    parser.add_argument("--only", default="", help="only scenarios whose id contains this")
    parser.add_argument("--parallel", type=int, default=1, help="scenarios to run at once")
    parser.add_argument("--min-pass-rate", type=float, default=0.0, help="exit 1 below this (0-1)")
    args = parser.parse_args()

    # Imported here so that the graders can be tested without any settings.
    from app.config import get_settings
    from app.dependencies import get_llm_provider

    settings = get_settings()
    provider = get_llm_provider()

    def agent_factory(registry: SkillRegistry) -> Agent:
        return Agent(
            provider.get_chat_model(),
            registry,
            max_iterations=settings.max_iterations,
            llm_timeout=settings.llm_timeout,
            tool_timeout=settings.tool_timeout,
        )

    scenarios = load_scenarios(args.only)
    if not scenarios:
        print(f"No scenario id contains '{args.only}'")
        return 1

    limit = asyncio.Semaphore(args.parallel)

    async def limited(scenario: dict[str, Any]) -> dict[str, Any]:
        async with limit:
            return await run_scenario(scenario, agent_factory)

    print(f"{provider.provider_name}/{provider.model_name}: {len(scenarios)} x {args.runs}\n")
    results = await asyncio.gather(*(limited(s) for s in scenarios for _ in range(args.runs)))

    for scenario in scenarios:
        runs = [r for r in results if r["id"] == scenario["id"]]
        passed = sum(r["passed"] for r in runs)
        print(f"{'ok  ' if passed == len(runs) else 'FAIL'} {passed}/{len(runs)}  {scenario['id']}")
        for problem in dict.fromkeys(p for r in runs for p in r["problems"]):
            print(f"            {problem}")

    pass_rate = sum(r["passed"] for r in results) / len(results)
    summary = {
        "model": f"{provider.provider_name}/{provider.model_name}",
        "pass_rate": round(pass_rate, 3),
        "median_seconds": statistics.median(r["seconds"] for r in results),
        "input_tokens": sum(r["input_tokens"] for r in results),
        "output_tokens": sum(r["output_tokens"] for r in results),
    }
    print("\n" + "\n".join(f"{key}: {value}" for key, value in summary.items()))

    RESULTS.mkdir(exist_ok=True)
    path = RESULTS / f"{datetime.now():%Y%m%d-%H%M%S}.json"
    path.write_text(json.dumps({**summary, "results": results}, indent=2, ensure_ascii=False))
    print(f"details: {path}")

    return 0 if pass_rate >= args.min_pass_rate else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
