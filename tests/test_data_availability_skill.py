"""Tests for the data_availability skill."""

from pathlib import Path

import pytest

from app.connectors.fixture import FixtureConnector
from app.skills.common import get_source_config
from app.skills.data_availability.source_config import load_investigation_config
from app.skills.data_availability.tools import MAX_GROUPS, check_data_availability

DEC_24 = {"ZCOMPCODE": "1110", "FISCPER": "2024012"}


class TestSourceConfig:
    def test_missing_config_file(self):
        with pytest.raises(FileNotFoundError):
            load_investigation_config(Path("nonexistent.yaml"))

    def test_unknown_table_has_no_info(self):
        assert get_source_config().get_table_info("EMPLOYEE_SALARIES") is None

    @pytest.mark.parametrize(("table", "version"), [("CV_ZBC_AA61", "001"), ("CV_ZBC_AA62", "021")])
    def test_default_version_is_one_the_table_holds(self, table, version):
        info = get_source_config().get_table_info(table)
        assert info.default_filters["ZVERSION"] == version
        assert info.default_filters["ZGRPACCT"] == "0000031100"

    def test_get_version(self):
        version = get_source_config().get_version("021")
        assert (version.name, version.table) == ("Forecast", "CV_ZBC_AA62")
        assert get_source_config().get_version("999") is None


class TestStatus:
    async def test_found(self, fixture_connector):
        result = await check_data_availability("CV_ZBC_AA61", DEC_24, connector=fixture_connector)

        assert result["status"] == "found"
        assert result["row_count"] == 2
        assert {g["ZSCOPE"] for g in result["groups"]} == {"S_LEGAL", "S_NONE"}
        assert result["nets_to_zero"] is False

    async def test_not_found(self, fixture_connector):
        filters = {"ZCOMPCODE": "5500", "FISCPER": "2025001"}
        result = await check_data_availability("CV_ZBC_AA61", filters, connector=fixture_connector)

        assert result["status"] == "not_found"
        assert result["row_count"] == 0

    async def test_not_found_without_grouping(self, fixture_connector):
        """An aggregate without GROUP BY always returns one row, even for no data."""
        result = await check_data_availability(
            "CV_ZFI_AA01", {"ZCOMPCODE": "5500"}, group_by=[], connector=fixture_connector
        )
        assert result["status"] == "not_found"
        assert result["groups"] == []

    async def test_rows_that_net_to_zero_are_found(self, fixture_connector):
        filters = {"ZCOMPCODE": "6600", "FISCPER": "2025001"}
        result = await check_data_availability("CV_ZBC_AA61", filters, connector=fixture_connector)

        assert result["status"] == "found"
        assert result["row_count"] == 2
        assert result["nets_to_zero"] is True

    async def test_offsetting_groups_do_not_count_as_net_zero(self):
        row = {"ZCOMPCODE": "1", "FISCPER": "2025001", "CURKEY_LC": "EUR"}
        connector = FixtureConnector(
            {"CV_ZFI_AA01": [{**row, "CS_TRN_LC": 5}, {**row, "ZCOMPCODE": "2", "CS_TRN_LC": -5}]}
        )
        result = await check_data_availability("CV_ZFI_AA01", connector=connector)
        assert result["nets_to_zero"] is False

    async def test_outage_is_check_failed(self):
        connector = FixtureConnector.from_yaml(failing_tables={"CV_ZBC_AA61"})
        result = await check_data_availability("CV_ZBC_AA61", DEC_24, connector=connector)

        assert result["status"] == "check_failed"
        assert "unreachable" in result["error"]


class TestFilters:
    async def test_defaults_are_applied_and_reported(self, fixture_connector):
        result = await check_data_availability("CV_ZBC_AA62", DEC_24, connector=fixture_connector)

        assert result["status"] == "found"
        assert result["filters_applied"] == {
            **DEC_24,
            "ZVERSION": "021",
            "ZGRPACCT": "0000031100",
        }

    async def test_user_filters_override_defaults(self, fixture_connector):
        filters = {**DEC_24, "ZVERSION": "002"}
        result = await check_data_availability("CV_ZBC_AA61", filters, connector=fixture_connector)
        assert {g["ZVERSION"] for g in result["groups"]} == {"002"}

    async def test_aliases_and_numbers_are_accepted(self, fixture_connector):
        result = await check_data_availability(
            "CV_ZBC_AA61", {"CoCd": 1110, "period": 2024012}, connector=fixture_connector
        )
        assert result["status"] == "found"

    async def test_values_are_bound_as_parameters(self, fixture_connector):
        company = "1110' OR '1'='1"
        result = await check_data_availability(
            "CV_ZBC_AA61", {"ZCOMPCODE": company}, connector=fixture_connector
        )
        query, parameters = fixture_connector.queries[0]
        assert result["status"] == "not_found"
        assert company not in query
        assert company in parameters

    async def test_groups_are_capped(self):
        rows = [
            {"ZCOMPCODE": str(i), "FISCPER": "2025001", "CURKEY_LC": "EUR", "CS_TRN_LC": 1}
            for i in range(MAX_GROUPS + 1)
        ]
        result = await check_data_availability(
            "CV_ZFI_AA01", connector=FixtureConnector({"CV_ZFI_AA01": rows})
        )
        assert result["row_count"] == MAX_GROUPS + 1
        assert len(result["groups"]) == MAX_GROUPS
        assert result["groups_truncated"] is True


class TestRejectedInput:
    """Bad input is an error. It must never look like missing data or reach the database."""

    @pytest.mark.parametrize(
        ("table", "filters", "group_by", "message"),
        [
            ("EMPLOYEE_SALARIES", None, None, "not configured"),
            ('CV_ZBC_AA61"."X', None, None, "not configured"),
            ("CV_ZBC_AA61", {"SALARY": "1"}, None, "Unknown filter column"),
            ("CV_ZFI_AA01", {"ZVERSION": "001"}, None, "Unknown filter column"),
            ("CV_ZBC_AA61", None, ["SALARY"], "Unknown group_by column"),
            ("CV_ZBC_AA61", {"ZCOMPCODE": ["1110", "2200"]}, None, "single value"),
            ("CV_ZBC_AA61", {"FISCPER": "2024-12"}, None, "Invalid fiscal period"),
            ("CV_ZBC_AA61", {"ZVERSION": "021"}, None, "does not hold version"),
        ],
    )
    async def test_rejected(self, fixture_connector, table, filters, group_by, message):
        result = await check_data_availability(
            table, filters, group_by, connector=fixture_connector
        )
        assert result["status"] == "check_failed"
        assert message in result["error"]
        assert fixture_connector.queries == []
