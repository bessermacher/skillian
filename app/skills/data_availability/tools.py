"""Tool implementations for data_availability skill."""

import logging
from typing import Any

from app.connectors.datasphere import DatasphereError
from app.skills.common import (
    CheckStatus,
    fiscal_period_error,
    get_connector,
    get_source_config,
)
from app.skills.data_availability.source_config import VERSION_COLUMN

logger = logging.getLogger(__name__)

# Keeps a broad query from flooding the model's context.
MAX_GROUPS = 50


def _failed(table: str, error: str, filters: dict[str, str] | None = None) -> dict[str, Any]:
    return {
        "status": CheckStatus.CHECK_FAILED,
        "table": table,
        "error": error,
        "filters_applied": filters or {},
    }


async def check_data_availability(
    table: str,
    filters: dict[str, Any] | None = None,
    group_by: list[str] | None = None,
    connector: Any = None,
) -> dict[str, Any]:
    """Check if rows exist in a configured Datasphere table for the given filters.

    Only tables and columns from investigation_sources.yaml can be queried.
    """
    config = get_source_config()
    info = config.get_table_info(table)
    if info is None:
        allowed = ", ".join(config.get_all_table_names())
        return _failed(table, f"Table '{table}' is not configured. Available tables: {allowed}")

    # Identifiers cannot be bound as parameters, so they must come from the config.
    allowed_columns = sorted({d.column for d in info.check_dimensions} | set(info.default_filters))

    merged = dict(info.default_filters)
    for name, value in (filters or {}).items():
        column = info.resolve_column(name)
        if column is None:
            return _failed(
                table, f"Unknown filter column '{name}'. Available: {', '.join(allowed_columns)}"
            )
        if not isinstance(value, str | int) or isinstance(value, bool):
            return _failed(table, f"Filter '{name}' must be a single value, got: {value!r}")
        merged[column] = str(value).strip()

    if "FISCPER" in merged and (error := fiscal_period_error(merged["FISCPER"])):
        return _failed(table, error, merged)

    version = merged.get(VERSION_COLUMN)
    if info.versions and version not in info.versions:
        return _failed(
            table,
            f"Table '{table}' does not hold version '{version}', only: {', '.join(info.versions)}",
            merged,
        )

    group_columns: list[str] = []
    for name in info.default_group_by if group_by is None else group_by:
        column = info.resolve_column(name)
        if column is None:
            return _failed(
                table, f"Unknown group_by column '{name}'. Available: {', '.join(allowed_columns)}"
            )
        group_columns.append(column)

    select = [f'"{c}"' for c in group_columns]
    select += [f'{m.aggregation.upper()}("{m.column}") AS "{m.column}"' for m in info.measures]
    select.append('COUNT(*) AS "ROW_COUNT"')

    query = f'SELECT {", ".join(select)} FROM "{config.schema_name}"."{table}"'
    if merged:
        query += " WHERE " + " AND ".join(f'"{c}" = ?' for c in merged)
    if group_columns:
        query += " GROUP BY " + ", ".join(f'"{c}"' for c in group_columns)

    logger.info("check_data_availability: table=%s filters=%s", table, merged)

    try:
        rows = await get_connector(connector).execute_sql(query, list(merged.values()))
    except DatasphereError as e:
        logger.error("check_data_availability: query failed: %s", e)
        return _failed(table, str(e), merged)

    # Rows decide whether data exists. Amounts can legitimately net to zero.
    row_count = sum(r["ROW_COUNT"] for r in rows)
    measures = [m.column for m in info.measures]
    found = row_count > 0

    logger.info("check_data_availability: rows=%d groups=%d", row_count, len(rows))

    return {
        "status": CheckStatus.FOUND if found else CheckStatus.NOT_FOUND,
        "table": table,
        "row_count": row_count,
        "nets_to_zero": found
        and bool(measures)
        and all(not r.get(column) for r in rows for column in measures),
        "totals": {column: sum(r.get(column) or 0 for r in rows) for column in measures},
        "group_count": len(rows) if found else 0,
        "groups": rows[:MAX_GROUPS] if found else [],
        "groups_truncated": len(rows) > MAX_GROUPS,
        "filters_applied": merged,
        "query": query,
    }
