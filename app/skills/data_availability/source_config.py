"""Pydantic models and loader for investigation_sources.yaml."""

from pathlib import Path

import yaml
from pydantic import BaseModel, Field

VERSION_COLUMN = "ZVERSION"


class MeasureConfig(BaseModel):
    """A key figure measure with column name and aggregation function."""

    column: str
    aggregation: str = "sum"


class DimensionConfig(BaseModel):
    """A check dimension with its column name and aliases."""

    column: str
    aliases: list[str] = []


class VersionConfig(BaseModel):
    """A report version with code, name, and backing table."""

    code: str
    name: str
    table: str


class ReportConfig(BaseModel):
    """A report definition with versions and dimensions."""

    description: str
    versions: list[VersionConfig]
    check_dimensions: list[DimensionConfig]
    default_group_by: list[str]
    measures: list[MeasureConfig] = []
    default_filters: dict[str, str] = {}


class TableConfig(BaseModel):
    """A standalone table definition."""

    description: str
    table: str
    check_dimensions: list[DimensionConfig]
    default_group_by: list[str]
    measures: list[MeasureConfig] = []
    default_filters: dict[str, str] = {}


class TableInfo(BaseModel):
    """Everything needed to query one configured table."""

    check_dimensions: list[DimensionConfig]
    default_group_by: list[str]
    measures: list[MeasureConfig] = []
    default_filters: dict[str, str] = {}
    versions: list[str] = []  # empty when the table has no version column

    def resolve_column(self, name: str) -> str | None:
        """Map a column name or alias to a configured column, or None if not allowed."""
        wanted = name.strip().lower()
        for dim in self.check_dimensions:
            if wanted == dim.column.lower() or wanted in (a.lower() for a in dim.aliases):
                return dim.column
        for column in self.default_filters:
            if wanted == column.lower():
                return column
        return None


class InvestigationSourceConfig(BaseModel):
    """Top-level investigation source configuration."""

    schema_name: str = Field(alias="schema")
    reports: dict[str, ReportConfig] = {}
    tables: dict[str, TableConfig] = {}
    scope_values: dict[str, str] = {}

    model_config = {"populate_by_name": True}

    def get_table_info(self, table_name: str) -> TableInfo | None:
        """Get query settings for a configured table, or None if it is not configured."""
        for report in self.reports.values():
            versions = [v.code for v in report.versions if v.table == table_name]
            if not versions:
                continue
            default_filters = dict(report.default_filters)
            # A report can span several tables. The default version must be one that this
            # table holds, or the query silently matches nothing.
            if default_filters.get(VERSION_COLUMN, versions[0]) not in versions:
                default_filters[VERSION_COLUMN] = versions[0]
            return TableInfo(
                check_dimensions=report.check_dimensions,
                default_group_by=report.default_group_by,
                measures=report.measures,
                default_filters=default_filters,
                versions=versions,
            )

        for table_cfg in self.tables.values():
            if table_cfg.table == table_name:
                return TableInfo(
                    check_dimensions=table_cfg.check_dimensions,
                    default_group_by=table_cfg.default_group_by,
                    measures=table_cfg.measures,
                    default_filters=table_cfg.default_filters,
                )

        return None

    def get_version(self, code: str) -> VersionConfig | None:
        """Get a report version (name and backing table) by its code."""
        for report in self.reports.values():
            for version in report.versions:
                if version.code == code:
                    return version
        return None

    def get_all_table_names(self) -> list[str]:
        """Get all unique Datasphere table names from config."""
        tables: set[str] = set()
        for report in self.reports.values():
            for version in report.versions:
                tables.add(version.table)
        for table_cfg in self.tables.values():
            tables.add(table_cfg.table)
        return sorted(tables)


def load_investigation_config(path: Path) -> InvestigationSourceConfig:
    """Load and parse investigation_sources.yaml.

    Args:
        path: Path to the YAML configuration file.

    Returns:
        Parsed InvestigationSourceConfig.

    Raises:
        FileNotFoundError: If config file does not exist.
        ValueError: If config file is invalid.
    """
    if not path.exists():
        raise FileNotFoundError(f"Investigation config not found: {path}")

    content = yaml.safe_load(path.read_text())
    if not isinstance(content, dict):
        raise ValueError(f"Invalid investigation config: expected dict, got {type(content)}")

    return InvestigationSourceConfig(**content)
