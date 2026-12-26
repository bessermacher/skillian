"""Offline stand-in for Datasphere, backed by in-memory SQLite.

Lets the whole assistant run without SAP access, for tests, evals and demos. It runs the
same SQL as the real connector. All data in it is invented.
"""

import sqlite3
from pathlib import Path
from typing import Any

import yaml

from app.connectors.datasphere import DatasphereQueryError

# Column layout of the Datasphere views the skills query.
_REPORTING = (
    "ZCOMPCODE TEXT, ZVERSION TEXT, FISCPER TEXT, ZSCOPE TEXT, ZGRPACCT TEXT, "
    "CURKEY_LC TEXT, CURKEY_GC TEXT, CS_TRN_LC REAL, CS_TRN_GC REAL"
)
TABLES = {
    "CV_ZBC_AA61": _REPORTING,
    "CV_ZBC_AA62": _REPORTING,
    "CV_ZFI_AA01": "ZCOMPCODE TEXT, FISCPER TEXT, CURKEY_LC TEXT, CS_TRN_LC REAL",
    "CV_ZBC_AA08Z": "ZCOMPCODE TEXT, FISCPER TEXT, ZSCOPE TEXT, ZVERSION TEXT",
}

DEFAULT_DATA = Path(__file__).resolve().parents[2] / "config" / "fixture_data.yaml"


class FixtureConnector:
    """Drop-in replacement for DatasphereConnector.execute_sql()."""

    def __init__(
        self,
        rows: dict[str, list[dict[str, Any]]],
        failing_tables: frozenset[str] | set[str] = frozenset(),
    ):
        """Load rows into memory.

        Args:
            rows: Rows per table name.
            failing_tables: Tables that raise a query error, to simulate an outage.
        """
        self.failing_tables = failing_tables
        self.queries: list[tuple[str, list[Any]]] = []
        self._db = sqlite3.connect(":memory:")
        self._db.row_factory = sqlite3.Row
        self._db.execute("ATTACH ':memory:' AS BW2AI")
        for table, columns in TABLES.items():
            self._db.execute(f'CREATE TABLE BW2AI."{table}" ({columns})')
            for row in rows.get(table, []):
                names = ", ".join(row)
                marks = ", ".join("?" for _ in row)
                self._db.execute(
                    f'INSERT INTO BW2AI."{table}" ({names}) VALUES ({marks})', list(row.values())
                )

    @classmethod
    def from_yaml(cls, path: Path = DEFAULT_DATA, **kwargs: Any) -> "FixtureConnector":
        """Load rows from a YAML file."""
        return cls(yaml.safe_load(path.read_text()), **kwargs)

    async def connect(self) -> None:
        """Nothing to open."""

    async def close(self) -> None:
        """Close the in-memory database."""
        self._db.close()

    async def health_check(self) -> bool:
        return True

    async def execute_sql(
        self, query: str, parameters: tuple[Any, ...] | list[Any] | None = None
    ) -> list[dict[str, Any]]:
        """Run a query and return rows as dictionaries."""
        self.queries.append((query, list(parameters or [])))
        for table in self.failing_tables:
            if f'"{table}"' in query:
                raise DatasphereQueryError(f"Query failed: {table} is unreachable (simulated)")
        try:
            return [dict(row) for row in self._db.execute(query, parameters or [])]
        except sqlite3.Error as e:
            raise DatasphereQueryError(f"Query failed: {e}") from e
