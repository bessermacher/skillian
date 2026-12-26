"""Integration tests for Datasphere (requires a real connection, configured in .env).

They read no business data: one runs SELECT 1, the other selects zero rows.
"""

import pytest

from app.config import Settings
from app.connectors.datasphere import DatasphereConnector
from app.skills.common import get_source_config
from app.skills.ownership_check.tools import OWNERSHIP_TABLE

pytestmark = pytest.mark.integration


@pytest.fixture
async def connector():
    """Connector built from .env. Skips if Datasphere is not configured."""
    settings = Settings(_env_file=".env")
    if not settings.datasphere_host:
        pytest.skip("Datasphere not configured")

    async with DatasphereConnector(
        host=settings.datasphere_host,
        user=settings.datasphere_user,
        password=settings.datasphere_password,
        port=settings.datasphere_port,
        encrypt=settings.datasphere_encrypt,
        ssl_validate_certificate=settings.datasphere_ssl_validate_certificate,
        timeout=settings.datasphere_timeout,
    ) as connector:
        yield connector


async def test_health_check(connector):
    assert await connector.health_check() is True


@pytest.mark.parametrize("table", get_source_config().get_all_table_names())
async def test_configured_columns_exist(connector, table):
    """A column missing from a view would make every check on it fail."""
    config = get_source_config()
    info = config.get_table_info(table)
    columns = {d.column for d in info.check_dimensions} | set(info.default_filters)
    columns |= {m.column for m in info.measures}
    if table == OWNERSHIP_TABLE:
        assert {"ZCOMPCODE", "FISCPER", "ZSCOPE", "ZVERSION"} <= columns

    selected = ", ".join(f'"{c}"' for c in sorted(columns))
    await connector.execute_sql(
        f'SELECT {selected} FROM "{config.schema_name}"."{table}" WHERE 1 = 0'
    )
