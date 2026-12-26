"""Shared utilities for skill tool implementations."""

import re
from enum import StrEnum
from functools import lru_cache
from pathlib import Path
from typing import Any

from app.connectors.datasphere import DatasphereConnectionError, DatasphereConnector
from app.skills.data_availability.source_config import (
    InvestigationSourceConfig,
    load_investigation_config,
)

CONFIG_PATH = Path(__file__).resolve().parents[2] / "config" / "investigation_sources.yaml"

# Scopes that mean consolidation ran to completion.
LEGAL_SCOPES = ("S_LEGAL", "S_LEGAL_DKK", "S_LEGAL_SPECIAL")

# YYYYMMM. Periods 013-016 are SAP special (closing) periods.
FISCAL_PERIOD_PATTERN = r"^\d{4}0(0[1-9]|1[0-6])$"


class CheckStatus(StrEnum):
    """Outcome of a data check.

    CHECK_FAILED means the question was not answered. It must never be read as
    "no data": that turns an outage into a wrong root cause.
    """

    FOUND = "found"
    NOT_FOUND = "not_found"
    CHECK_FAILED = "check_failed"


# Module-level connector cache shared across skills
_connector: DatasphereConnector | None = None


def get_connector(connector: Any = None) -> DatasphereConnector:
    """Get or cache the Datasphere connector.

    Raises:
        DatasphereConnectionError: If no connector has been configured.
    """
    global _connector
    if connector is not None:
        _connector = connector
    if _connector is None:
        raise DatasphereConnectionError("Datasphere connector not configured")
    return _connector


@lru_cache
def get_source_config() -> InvestigationSourceConfig:
    """Load the investigation source configuration (cached)."""
    return load_investigation_config(CONFIG_PATH)


def fiscal_period_error(value: str) -> str | None:
    """Explain what is wrong with a fiscal period, or return None if it is valid.

    A badly formatted period matches no rows, which would look like missing data.
    """
    if re.fullmatch(FISCAL_PERIOD_PATTERN, value):
        return None
    return f"Invalid fiscal period '{value}'. Use YYYYMMM, e.g. 2024012 for December 2024."
