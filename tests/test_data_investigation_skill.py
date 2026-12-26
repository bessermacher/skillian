"""Tests for the data_investigation skill, one per branch of the decision tree."""

from pathlib import Path

import pytest
import yaml
from pydantic import ValidationError

from app.connectors.fixture import FixtureConnector
from app.core.skill_loader import SkillLoader
from app.skills.common import FISCAL_PERIOD_PATTERN, get_source_config
from app.skills.data_investigation.tools import run_investigation

REPORTING, FORECAST = "CV_ZBC_AA61", "CV_ZBC_AA62"
MART, OWNERSHIP = "CV_ZFI_AA01", "CV_ZBC_AA08Z"


class TestOutcomes:
    @pytest.mark.parametrize(
        ("company", "period", "version", "outcome", "tables"),
        [
            ("1110", "2024012", "001", "data_present", [REPORTING]),
            ("1110", "2024012", "021", "data_present", [FORECAST]),
            ("1110", "2024012", "003", "reporting_load_missing", [REPORTING, MART]),
            ("2200", "2025001", "001", "not_in_scope", [REPORTING, OWNERSHIP]),
            ("3300", "2025001", "001", "consolidation_incomplete", [REPORTING, OWNERSHIP]),
            ("4400", "2025001", "001", "reporting_load_missing", [REPORTING, MART]),
            ("5500", "2025001", "001", "upstream_missing", [REPORTING, MART]),
            ("6600", "2025001", "001", "data_nets_to_zero", [REPORTING]),
            ("7700", "2025001", "001", "non_standard_scope", [REPORTING]),
        ],
    )
    async def test_branch(self, fixture_connector, company, period, version, outcome, tables):
        result = await run_investigation(company, period, version, connector=fixture_connector)

        assert result["outcome"] == outcome
        assert [e["table"] for e in result["evidence"]] == tables
        assert result["conclusion"]
        assert result["recommended_actions"]


class TestOutages:
    """A failed query must never turn into a root cause."""

    @pytest.mark.parametrize(
        ("company", "failing"),
        [("1110", REPORTING), ("4400", MART), ("5500", MART), ("2200", OWNERSHIP)],
    )
    async def test_failed_query_is_inconclusive(self, company, failing):
        connector = FixtureConnector.from_yaml(failing_tables={failing})
        result = await run_investigation(company, "2025001", connector=connector)

        assert result["outcome"] == "inconclusive"
        assert f"Could not query {failing}" in result["conclusion"]
        assert result["evidence"][-1]["status"] == "check_failed"
        assert result["evidence"][-1]["error"]


class TestFilters:
    async def test_requested_version_is_queried_and_reported(self, fixture_connector):
        result = await run_investigation("1110", "2024012", "002", connector=fixture_connector)

        assert result["version_name"] == "Actuals at last year budget rate"
        assert result["filters_applied"]["ZVERSION"] == "002"
        assert {g["ZVERSION"] for g in result["evidence"][0]["details"]} == {"002"}

    async def test_default_group_account_is_reported(self, fixture_connector):
        result = await run_investigation("1110", "2024012", connector=fixture_connector)
        assert result["filters_applied"]["ZGRPACCT"] == "0000031100"

    async def test_group_account_is_padded(self, fixture_connector):
        result = await run_investigation(
            "9900", "2025001", group_account="41100", connector=fixture_connector
        )
        assert result["outcome"] == "data_present"
        assert result["filters_applied"]["ZGRPACCT"] == "0000041100"


class TestToolSchema:
    @pytest.fixture
    def tools(self, fixture_connector):
        loader = SkillLoader(Path("app/skills"), {"datasphere": fixture_connector})
        return {t.name: t for skill in loader.load_all_skills() for t in skill.tools}

    def test_all_tools_load(self, tools):
        assert set(tools) == {"run_investigation", "check_data_availability", "check_ownership"}

    @pytest.mark.parametrize(
        "args",
        [
            {},
            {"company_code": "1110"},
            {"fiscal_period": "2024012"},
            {"company_code": "", "fiscal_period": "2024012"},
            {"company_code": "1110", "fiscal_period": "2024-12"},
            {"company_code": "1110", "fiscal_period": "2024012", "version": "Forecast"},
            {"company_code": "1110", "fiscal_period": "2024012", "zversion": "021"},
        ],
    )
    async def test_incomplete_or_unknown_input_is_rejected(self, tools, fixture_connector, args):
        with pytest.raises(ValidationError):
            await tools["run_investigation"].aexecute(**args)
        assert fixture_connector.queries == []

    async def test_numeric_company_code_is_accepted(self, tools):
        result = await tools["run_investigation"].aexecute(company_code=1110, fiscal_period=2024012)
        assert result["outcome"] == "data_present"

    async def test_filter_list_is_rejected_instead_of_dropped(self, tools, fixture_connector):
        """Dropping the filters would run the query unfiltered."""
        with pytest.raises(ValidationError):
            await tools["check_data_availability"].aexecute(
                table=REPORTING, filters=[{"ZCOMPCODE": "1110"}]
            )
        assert fixture_connector.queries == []

    def test_schemas_match_the_source_config(self):
        """tools.yaml repeats codes and table names for the model. Keep them in step."""

        def parameters(skill):
            tool = yaml.safe_load(Path(f"app/skills/{skill}/tools.yaml").read_text())["tools"][0]
            return {p["name"]: p for p in tool["parameters"]}

        config = get_source_config()
        investigation = parameters("data_investigation")
        report = config.reports["consolidation_management"]
        assert investigation["version"]["enum"] == [v.code for v in report.versions]
        assert investigation["fiscal_period"]["pattern"] == FISCAL_PERIOD_PATTERN
        assert parameters("ownership_check")["fiscal_period"]["pattern"] == FISCAL_PERIOD_PATTERN
        assert (
            sorted(parameters("data_availability")["table"]["enum"]) == config.get_all_table_names()
        )
