"""SAP Datasphere connector using hdbcli for direct database access."""

import asyncio
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from queue import Empty, LifoQueue
from typing import Any

from hdbcli import dbapi


class DatasphereError(Exception):
    """Base exception for Datasphere operations."""


class DatasphereConnectionError(DatasphereError):
    """Connection failed."""


class DatasphereQueryError(DatasphereError):
    """Query execution failed."""


@dataclass
class DatasphereConnector:
    """Connector for SAP Datasphere using hdbcli.

    Uses the SAP HANA Python client (hdbcli) to connect directly to the
    Datasphere HANA database. Requires a database user created in
    Datasphere Space Management.

    hdbcli connections must not be shared between threads (threadsafety = 1), so each
    query borrows one from a pool. The pool never holds more than ``pool_size``
    connections, because that is also the number of worker threads.

    Note: Your IP address may need to be added to Datasphere's IP allow-list.

    Example:
        connector = DatasphereConnector(
            host="your-tenant.hana.prod-eu10.hanacloud.ondemand.com",
            user="DBUSER#YOUR_SPACE",
            password="your-password",
        )
        await connector.connect()
        results = await connector.execute_sql("SELECT * FROM view_name LIMIT 10")
        await connector.close()
    """

    host: str
    user: str
    password: str
    port: int = 443
    encrypt: bool = True
    ssl_validate_certificate: bool = True
    timeout: int = 60  # seconds, for connecting and for each query
    pool_size: int = 4

    _idle: LifoQueue = field(default_factory=LifoQueue, init=False, repr=False)
    _executor: ThreadPoolExecutor | None = field(default=None, init=False, repr=False)

    _connect_lock: asyncio.Lock = field(default_factory=asyncio.Lock, init=False, repr=False)

    @property
    def is_connected(self) -> bool:
        """Whether the connector has been opened."""
        return self._executor is not None

    async def connect(self) -> None:
        """Open the pool with one connection, to check the credentials."""
        async with self._connect_lock:
            if self._executor is not None:
                return

            executor = ThreadPoolExecutor(max_workers=self.pool_size)
            try:
                connection = await asyncio.get_running_loop().run_in_executor(
                    executor, self._create_connection
                )
            except DatasphereConnectionError:
                executor.shutdown(wait=False)
                raise
            self._idle.put(connection)
            self._executor = executor

    def _create_connection(self) -> dbapi.Connection:
        """Create a synchronous hdbcli connection."""
        try:
            return dbapi.connect(
                address=self.host,
                port=self.port,
                user=self.user,
                password=self.password,
                encrypt=self.encrypt,
                sslValidateCertificate=self.ssl_validate_certificate,
                connectTimeout=self.timeout * 1000,  # milliseconds
            )
        except dbapi.Error as e:
            raise DatasphereConnectionError(f"Connection failed: {e}") from e

    async def close(self) -> None:
        """Wait for running queries, then close all connections."""
        if self._executor is None:
            return
        executor, self._executor = self._executor, None
        await asyncio.to_thread(executor.shutdown, wait=True)
        while True:
            try:
                self._idle.get_nowait().close()
            except Empty:
                break

    async def _run(self, operation: Callable[..., Any], *args: Any) -> Any:
        """Run a blocking operation in a worker thread with its own connection."""
        await self.connect()
        return await asyncio.get_running_loop().run_in_executor(
            self._executor, self._with_connection, operation, *args
        )

    def _with_connection(self, operation: Callable[..., Any], *args: Any) -> Any:
        """Borrow a connection for one operation (runs in a worker thread)."""
        try:
            connection = self._idle.get_nowait()
        except Empty:
            connection = self._create_connection()

        try:
            result = operation(connection, *args)
        except Exception:
            # The connection may be broken or in mid-transaction. The next query opens a new one.
            try:
                connection.close()
            except dbapi.Error:
                pass
            raise
        self._idle.put(connection)
        return result

    async def execute_sql(
        self,
        query: str,
        parameters: tuple[Any, ...] | list[Any] | None = None,
    ) -> list[dict[str, Any]]:
        """Execute a SQL query against Datasphere.

        Args:
            query: SQL query string
            parameters: Optional query parameters for prepared statements

        Returns:
            List of result rows as dictionaries

        Raises:
            DatasphereQueryError: If query execution fails
        """
        try:
            return await self._run(self._execute_sql_sync, query, parameters)
        except dbapi.Error as e:
            raise DatasphereQueryError(f"Query failed: {e}") from e

    def _execute_sql_sync(
        self,
        connection: dbapi.Connection,
        query: str,
        parameters: tuple[Any, ...] | list[Any] | None,
    ) -> list[dict[str, Any]]:
        """Execute SQL synchronously (runs in executor)."""
        cursor = connection.cursor()
        try:
            cursor.setquerytimeout(self.timeout)  # also stops the query in HANA
            if parameters:
                cursor.execute(query, parameters)
            else:
                cursor.execute(query)

            if cursor.description is None:
                return []

            columns = [desc[0] for desc in cursor.description]
            rows = cursor.fetchall()
            return [dict(zip(columns, row, strict=False)) for row in rows]
        finally:
            cursor.close()

    async def execute_many(
        self,
        query: str,
        parameters_list: list[tuple[Any, ...] | list[Any]],
    ) -> int:
        """Execute a SQL statement with multiple parameter sets.

        Args:
            query: SQL statement (INSERT, UPDATE, etc.)
            parameters_list: List of parameter tuples

        Returns:
            Number of affected rows
        """
        try:
            return await self._run(self._execute_many_sync, query, parameters_list)
        except dbapi.Error as e:
            raise DatasphereQueryError(f"Batch execution failed: {e}") from e

    def _execute_many_sync(
        self,
        connection: dbapi.Connection,
        query: str,
        parameters_list: list[tuple[Any, ...] | list[Any]],
    ) -> int:
        """Execute batch SQL synchronously (runs in executor)."""
        cursor = connection.cursor()
        try:
            cursor.setquerytimeout(self.timeout)  # also stops the query in HANA
            cursor.executemany(query, parameters_list)
            connection.commit()
            return cursor.rowcount
        finally:
            cursor.close()

    async def get_tables(self, schema: str | None = None) -> list[dict[str, Any]]:
        """List available tables in the schema.

        Args:
            schema: Schema name (defaults to user's default schema)

        Returns:
            List of table metadata dictionaries
        """
        if schema:
            query = """
                SELECT TABLE_NAME, TABLE_TYPE, RECORD_COUNT
                FROM TABLES
                WHERE SCHEMA_NAME = ?
            """
            return await self.execute_sql(query, [schema])
        query = """
            SELECT TABLE_NAME, TABLE_TYPE, RECORD_COUNT
            FROM TABLES
            WHERE SCHEMA_NAME = CURRENT_SCHEMA
        """
        return await self.execute_sql(query)

    async def get_columns(self, table_name: str, schema: str | None = None) -> list[dict[str, Any]]:
        """Get column metadata for a table.

        Args:
            table_name: Name of the table
            schema: Schema name (defaults to user's default schema)

        Returns:
            List of column metadata dictionaries
        """
        if schema:
            query = """
                SELECT COLUMN_NAME, DATA_TYPE_NAME, LENGTH, IS_NULLABLE, DEFAULT_VALUE
                FROM TABLE_COLUMNS
                WHERE SCHEMA_NAME = ? AND TABLE_NAME = ?
                ORDER BY POSITION
            """
            return await self.execute_sql(query, [schema, table_name])
        query = """
            SELECT COLUMN_NAME, DATA_TYPE_NAME, LENGTH, IS_NULLABLE, DEFAULT_VALUE
            FROM TABLE_COLUMNS
            WHERE SCHEMA_NAME = CURRENT_SCHEMA AND TABLE_NAME = ?
            ORDER BY POSITION
        """
        return await self.execute_sql(query, [table_name])

    async def health_check(self) -> bool:
        """Check if Datasphere connection is healthy."""
        try:
            if not self.is_connected:
                return False
            result = await self.execute_sql("SELECT 1 FROM DUMMY")
            return len(result) == 1
        except Exception:
            return False

    async def __aenter__(self) -> "DatasphereConnector":
        """Async context manager entry."""
        await self.connect()
        return self

    async def __aexit__(self, _exc_type, _exc_val, _exc_tb) -> None:
        """Async context manager exit."""
        await self.close()
