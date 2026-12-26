"""Stand-in for a language model, so that the demo runs without one.

It recognises a company code and a period, runs the investigation and prints the result. It
understands nothing else. Use it to show the program, not to judge answer quality.
"""

import json
import re
import uuid
from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any

from langchain_core.language_models import BaseChatModel
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage
from langchain_core.outputs import ChatGeneration, ChatResult

_MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")
_PERIOD = re.compile(
    rf"\b(?P<sap>20\d\d0\d\d)\b"
    rf"|\b(?P<name>{'|'.join(_MONTHS)})[a-z]*\.?\s+(?P<year>20\d\d)\b"
    rf"|\b(?P<month>0?[1-9]|1[0-2])/(?P<year2>20\d\d)\b",
    re.IGNORECASE,
)
_HELP = (
    "No AI model is connected, so I only understand questions that name a company code and a "
    'period, such as "No data for company 2200 in January 2025".'
)


def _parse(text: str) -> tuple[list[str], str | None]:
    """Return the company codes and the fiscal period named in a text."""
    period = None
    if match := _PERIOD.search(text):
        if match["sap"]:
            period = match["sap"]
        elif match["name"]:
            period = f"{match['year']}{_MONTHS.index(match['name'].lower()) + 1:03d}"
        else:
            period = f"{match['year2']}{int(match['month']):03d}"
    companies = re.findall(r"\b\d{4}\b", _PERIOD.sub(" ", text))
    return list(dict.fromkeys(companies)), period


def _report(content: str) -> str:
    """Format one investigation result."""
    result = json.loads(content)
    if "outcome" not in result:
        return f"The check did not run: {'; '.join(result.get('problems', [result.get('error')]))}"

    findings = []
    for number, check in enumerate(result["evidence"], 1):
        rows = "" if check["row_count"] is None else f", {check['row_count']} rows"
        status = check["status"].replace("_", " ")
        findings.append(f"{number}. {check['check']} ({check['table']}): {status}{rows}")
    filters = ", ".join(f"{k} = {v}" for k, v in result["filters_applied"].items())
    actions = "\n".join(f"- {action}" for action in result["recommended_actions"])
    return (
        f"**Problem:** {result['version_name']} data is reported missing for company "
        f"{result['company_code']} in period {result['fiscal_period']}.\n\n"
        "**Findings:**\n\n" + "\n".join(findings) + f"\n\nFilters: {filters}\n\n"
        f"**Root Cause:** {result['conclusion']}\n\n"
        f"**Recommended Actions:**\n\n{actions}"
    )


class ScriptedChatModel(BaseChatModel):
    """Chat model that follows fixed rules."""

    @property
    def _llm_type(self) -> str:
        return "scripted"

    def bind_tools(self, tools: Sequence[Any], **kwargs: Any) -> "ScriptedChatModel":
        return self

    def _generate(self, messages: list[BaseMessage], *args: Any, **kwargs: Any) -> ChatResult:
        return ChatResult(generations=[ChatGeneration(message=self._reply(messages))])

    @staticmethod
    def _reply(messages: list[BaseMessage]) -> AIMessage:
        # Everything since the last tool result: either results to report, or a question that
        # the user may have given in parts.
        results: list[str] = []
        questions: list[str] = []
        for message in reversed(messages):
            if isinstance(message, ToolMessage):
                if questions:
                    break
                results.append(message.text)
            elif results:
                break
            elif isinstance(message, HumanMessage):
                questions.append(message.text)

        if results:
            return AIMessage("\n\n---\n\n".join(_report(r) for r in reversed(results)))

        text = "\n".join(questions)  # newest first, so a correction wins
        companies, period = _parse(text)
        if not companies and not period:
            return AIMessage(_HELP)
        if not companies:
            return AIMessage("Which company code do you mean?")
        if not period:
            return AIMessage("Which period do you mean? For example: January 2025.")

        version = "021" if "forecast" in text.lower() else "001"
        return AIMessage(
            content="",
            tool_calls=[
                {
                    "id": f"call_{uuid.uuid4().hex}",
                    "name": "run_investigation",
                    "args": {
                        "company_code": company,
                        "fiscal_period": period,
                        "version": version,
                    },
                }
                for company in companies
            ],
        )


@dataclass
class ScriptedProvider:
    """Provider for demos without a language model."""

    def get_chat_model(self) -> BaseChatModel:
        return ScriptedChatModel()

    @property
    def model_name(self) -> str:
        return "no AI model"

    @property
    def provider_name(self) -> str:
        return "scripted"
