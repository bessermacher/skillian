"""Missing-data investigation for the Consolidated Management PnL report.

The decision tree runs entirely in code. The model only supplies the inputs and
explains the result, so a diagnosis never depends on it following instructions.
"""

import logging
from enum import StrEnum
from typing import Any

from pydantic import BaseModel

from app.skills.common import LEGAL_SCOPES, CheckStatus, get_source_config
from app.skills.data_availability.source_config import VERSION_COLUMN
from app.skills.data_availability.tools import check_data_availability
from app.skills.ownership_check.tools import OWNERSHIP_TABLE, check_ownership

logger = logging.getLogger(__name__)

BPC_MART_TABLE = "CV_ZFI_AA01"
GROUP_ACCOUNT_COLUMN = "ZGRPACCT"


class Outcome(StrEnum):
    """Every conclusion an investigation can reach."""

    DATA_PRESENT = "data_present"
    DATA_NETS_TO_ZERO = "data_nets_to_zero"
    NON_STANDARD_SCOPE = "non_standard_scope"
    NOT_IN_SCOPE = "not_in_scope"
    CONSOLIDATION_INCOMPLETE = "consolidation_incomplete"
    REPORTING_LOAD_MISSING = "reporting_load_missing"
    UPSTREAM_MISSING = "upstream_missing"
    INCONCLUSIVE = "inconclusive"


class Evidence(BaseModel):
    """What one check asked and what it returned."""

    check: str
    table: str
    status: CheckStatus
    filters: dict[str, str]
    row_count: int | None = None
    details: list[dict[str, Any]] = []
    error: str | None = None


class InvestigationResult(BaseModel):
    """Result of an investigation."""

    outcome: Outcome
    conclusion: str
    recommended_actions: list[str]
    company_code: str
    fiscal_period: str
    version: str
    version_name: str
    filters_applied: dict[str, str]  # including defaults the user did not ask for
    evidence: list[Evidence]


def _data_evidence(check: str, result: dict[str, Any]) -> Evidence:
    return Evidence(
        check=check,
        table=result["table"],
        status=result["status"],
        filters=result["filters_applied"],
        row_count=result.get("row_count"),
        details=result.get("groups", []),
        error=result.get("error"),
    )


async def run_investigation(
    company_code: str,
    fiscal_period: str,
    version: str = "001",
    group_account: str | None = None,
    connector: Any = None,
) -> dict[str, Any]:
    """Find out why data is missing from the Consolidated Management PnL report."""
    config = get_source_config()
    version_config = config.get_version(version)
    if version_config is None:
        return {"error": f"Unknown version '{version}'"}

    filters = {"ZCOMPCODE": company_code, "FISCPER": fiscal_period, VERSION_COLUMN: version}
    if group_account:
        # SAP stores account numbers zero-padded to 10 characters.
        filters[GROUP_ACCOUNT_COLUMN] = group_account.zfill(10)

    evidence: list[Evidence] = []

    def finish(outcome: Outcome, conclusion: str, *actions: str) -> dict[str, Any]:
        logger.info(
            "Investigation %s/%s/%s: %s", company_code, fiscal_period, version, outcome.value
        )
        return InvestigationResult(
            outcome=outcome,
            conclusion=conclusion,
            recommended_actions=list(actions),
            company_code=company_code,
            fiscal_period=fiscal_period,
            version=version,
            version_name=version_config.name,
            filters_applied=evidence[0].filters,
            evidence=evidence,
        ).model_dump(mode="json")

    def inconclusive(table: str, known: str = "") -> dict[str, Any]:
        return finish(
            Outcome.INCONCLUSIVE,
            f"{known}Could not query {table}, so the cause is not known. "
            "This does not mean that data is missing.",
            f"Resolve the error for {table}, then run the investigation again.",
        )

    # Step 1: the reporting table
    reporting = await check_data_availability(
        version_config.table, filters=filters, connector=connector
    )
    evidence.append(_data_evidence("Reporting table", reporting))

    if reporting["status"] == CheckStatus.CHECK_FAILED:
        return inconclusive(version_config.table)

    if reporting["status"] == CheckStatus.NOT_FOUND:
        # Step 2B: is the data at least in the mart upstream of reporting?
        mart = await check_data_availability(
            BPC_MART_TABLE,
            filters={"ZCOMPCODE": company_code, "FISCPER": fiscal_period},
            connector=connector,
        )
        evidence.append(_data_evidence("BPC mart", mart))

        if mart["status"] == CheckStatus.CHECK_FAILED:
            return inconclusive(BPC_MART_TABLE, "The reporting table has no matching rows. ")
        if mart["status"] == CheckStatus.FOUND:
            return finish(
                Outcome.REPORTING_LOAD_MISSING,
                "Data exists in the BPC mart but not in the reporting table, so the reporting "
                "load probably did not run. The mart holds no version or group account, so its "
                "rows may belong to a different version or account than the one requested.",
                "Check the reporting data load logs, and trigger a reporting refresh if needed.",
            )
        return finish(
            Outcome.UPSTREAM_MISSING,
            "Neither the reporting table nor the BPC mart has matching rows. "
            "The data is missing upstream of the BPC mart.",
            "Check the source data loads into BPC.",
        )

    groups = reporting["groups"]
    scopes = {g["ZSCOPE"] for g in groups if g.get("ZSCOPE")}

    if legal := sorted(scopes.intersection(LEGAL_SCOPES)):
        measures = reporting["totals"]
        if all(not g.get(m) for g in groups if g.get("ZSCOPE") in legal for m in measures):
            return finish(
                Outcome.DATA_NETS_TO_ZERO,
                f"Rows exist in a legal scope ({', '.join(legal)}), but their amounts net to "
                "zero, so the report can look empty.",
                "Check whether offsetting postings are expected for this company and period.",
            )
        return finish(
            Outcome.DATA_PRESENT,
            f"Data exists in a legal consolidation scope ({', '.join(legal)}). "
            "The cause is probably in the report configuration or the user's filters.",
            "Compare the report's filters with the filters applied here.",
        )

    if scopes == {"S_NONE"}:
        # Step 2A: currency conversion ran, but no consolidation scope was assigned.
        ownership = await check_ownership(
            company_code=company_code, fiscal_period=fiscal_period, connector=connector
        )
        evidence.append(
            Evidence(
                check="Ownership",
                table=OWNERSHIP_TABLE,
                status=ownership["status"],
                filters={"ZCOMPCODE": company_code, "FISCPER": fiscal_period},
                row_count=ownership.get("row_count"),
                details=ownership.get("matches", []),
                error=ownership.get("error"),
            )
        )
        stopped = "Currency conversion ran but consolidation stopped (only scope S_NONE). "

        if ownership["status"] == CheckStatus.CHECK_FAILED:
            return inconclusive(OWNERSHIP_TABLE, stopped)
        if ownership["status"] == CheckStatus.FOUND:
            return finish(
                Outcome.CONSOLIDATION_INCOMPLETE,
                f"{stopped}The company is in scope, so the consolidation run probably failed "
                "or did not finish.",
                "Re-run consolidation for this period.",
            )
        return finish(
            Outcome.NOT_IN_SCOPE,
            f"{stopped}The company has no ownership record for this period, so it is not in "
            "the consolidation scope.",
            "Ask the consolidation team whether the company was removed from scope on purpose.",
        )

    return finish(
        Outcome.NON_STANDARD_SCOPE,
        f"Data exists, but not in a legal scope (found: {', '.join(sorted(scopes)) or 'none'}).",
        "Ask the consolidation team whether these scopes are expected.",
    )
