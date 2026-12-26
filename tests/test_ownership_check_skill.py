"""Tests for the ownership_check skill."""

import pytest

from app.connectors.datasphere import DatasphereConnectionError
from app.connectors.fixture import FixtureConnector
from app.skills import common
from app.skills.ownership_check.tools import OWNERSHIP_TABLE, check_ownership


async def test_company_in_scope(fixture_connector):
    result = await check_ownership("1110", "2024012", connector=fixture_connector)

    assert result["status"] == "found"
    assert result["in_scope"] is True
    assert {"scope": "S_LEGAL_DKK", "version": "001"} in result["matches"]


async def test_company_not_in_scope(fixture_connector):
    result = await check_ownership("2200", "2025001", connector=fixture_connector)

    assert result["status"] == "not_found"
    assert result["in_scope"] is False


async def test_forecast_only_match_is_visible(fixture_connector):
    result = await check_ownership("8800", "2025001", connector=fixture_connector)

    assert result["matches"] == [{"scope": "S_LEGAL", "version": "021"}]


async def test_failed_query_is_not_reported_as_out_of_scope():
    connector = FixtureConnector.from_yaml(failing_tables={OWNERSHIP_TABLE})
    result = await check_ownership("1110", "2024012", connector=connector)

    assert result["status"] == "check_failed"
    assert "in_scope" not in result


@pytest.mark.parametrize("period", ["2024-12", "202412", "2024000", "2024017", "1' OR '1'='1"])
async def test_invalid_period_is_rejected_without_a_query(fixture_connector, period):
    result = await check_ownership("1110", period, connector=fixture_connector)

    assert result["status"] == "check_failed"
    assert fixture_connector.queries == []


async def test_values_are_bound_as_parameters(fixture_connector):
    company = "x' OR '1'='1"
    result = await check_ownership(company, "2024012", connector=fixture_connector)

    query, parameters = fixture_connector.queries[0]
    assert result["status"] == "not_found"
    assert company not in query
    assert company in parameters


async def test_missing_connector_is_a_failed_check(monkeypatch):
    monkeypatch.setattr(common, "_connector", None)
    with pytest.raises(DatasphereConnectionError):
        common.get_connector()

    result = await check_ownership("1110", "2024012")
    assert result["status"] == "check_failed"
    assert "not configured" in result["error"]
