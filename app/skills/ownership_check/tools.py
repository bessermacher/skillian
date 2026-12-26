"""Tool implementations for ownership_check skill."""

import logging
from typing import Any

from app.connectors.datasphere import DatasphereError
from app.skills.common import (
    LEGAL_SCOPES,
    CheckStatus,
    fiscal_period_error,
    get_connector,
    get_source_config,
)

logger = logging.getLogger(__name__)

OWNERSHIP_TABLE = "CV_ZBC_AA08Z"


async def check_ownership(
    company_code: str,
    fiscal_period: str,
    connector: Any = None,
) -> dict[str, Any]:
    """Check if a company code is in a legal consolidation scope for a fiscal period."""
    subject = {"company_code": company_code, "fiscal_period": fiscal_period}

    if error := fiscal_period_error(fiscal_period):
        return {"status": CheckStatus.CHECK_FAILED, "error": error, **subject}

    # Actuals ownership is kept under version 001 in every legal scope,
    # forecast ownership under version 021 in S_LEGAL only.
    placeholders = ", ".join("?" for _ in LEGAL_SCOPES)
    query = (
        'SELECT "ZSCOPE", "ZVERSION", COUNT(*) AS "ROW_COUNT" '
        f'FROM "{get_source_config().schema_name}"."{OWNERSHIP_TABLE}" '
        'WHERE "FISCPER" = ? AND "ZCOMPCODE" = ? '
        f'AND (("ZSCOPE" IN ({placeholders}) AND "ZVERSION" = ?) '
        'OR ("ZSCOPE" = ? AND "ZVERSION" = ?)) '
        'GROUP BY "ZSCOPE", "ZVERSION"'
    )
    parameters = [fiscal_period, company_code, *LEGAL_SCOPES, "001", "S_LEGAL", "021"]

    logger.info("check_ownership: %s", subject)

    try:
        rows = await get_connector(connector).execute_sql(query, parameters)
    except DatasphereError as e:
        logger.error("check_ownership: query failed: %s", e)
        return {"status": CheckStatus.CHECK_FAILED, "error": str(e), **subject}

    return {
        "status": CheckStatus.FOUND if rows else CheckStatus.NOT_FOUND,
        "in_scope": bool(rows),
        "row_count": sum(r["ROW_COUNT"] for r in rows),
        # Which scope and version matched, so a forecast-only match stays visible.
        "matches": [{"scope": r["ZSCOPE"], "version": r["ZVERSION"]} for r in rows],
        **subject,
    }
