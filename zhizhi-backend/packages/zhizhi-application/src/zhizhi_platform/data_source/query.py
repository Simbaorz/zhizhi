"""Read-only SQL validation and bounded execution owned by the data MCP service."""

from __future__ import annotations

import asyncio
import ipaddress
import json
import logging
import re
import socket
import ssl
from contextlib import suppress
from typing import Any

import sqlglot
from pydantic_core import to_jsonable_python
from sqlalchemy import URL, text
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine
from sqlglot import exp

from gewu_core import JsonSecretCipher
from zhizhi_platform.data_source.domain import DataSourceConfig, is_forbidden_ip_address
from zhizhi_platform.data_source.pools import DataSourcePools
from zhizhi_platform.data_source.repository import DataSourceRepository
from zhizhi_platform.data_source.settings import DataMcpServerSettings

logger = logging.getLogger(__name__)

_FORBIDDEN_FUNCTIONS = {
    "PG_SLEEP",
    "PG_SLEEP_FOR",
    "PG_SLEEP_UNTIL",
    "PG_READ_FILE",
    "PG_READ_BINARY_FILE",
    "PG_LS_DIR",
    "PG_LS_LOGDIR",
    "PG_LS_WALDIR",
    "PG_LS_ARCHIVE_STATUSDIR",
    "PG_LS_TMPDIR",
    "PG_LS_LOGICALSNAPDIR",
    "PG_LS_LOGICALMAPDIR",
    "PG_LS_REPLSLOTDIR",
    "PG_GET_VIEWDEF",
    "PG_GET_FUNCTIONDEF",
    "PG_STAT_FILE",
    "PG_ADVISORY_LOCK",
    "PG_ADVISORY_XACT_LOCK",
    "PG_ADVISORY_XACT_LOCK_SHARED",
    "PG_ADVISORY_LOCK_SHARED",
    "PG_TRY_ADVISORY_LOCK",
    "PG_TRY_ADVISORY_XACT_LOCK_SHARED",
    "PG_RELOAD_CONF",
    "PG_ROTATE_LOGFILE",
    "CURRENT_SETTING",
    "LO_IMPORT",
    "LO_EXPORT",
    "LO_GET",
    "LO_PUT",
    "LO_OPEN",
    "LOREAD",
    "LO_FROM_BYTEA",
    "LO_CREAT",
    "LO_CREATE",
    "LO_UNLINK",
    "PG_TERMINATE_BACKEND",
    "PG_CANCEL_BACKEND",
    "DBLINK",
    "DBLINK_EXEC",
    "DBLINK_CONNECT",
    "DBLINK_CONNECT_U",
    "DBLINK_OPEN",
    "DBLINK_SEND_QUERY",
    "DBLINK_GET_RESULT",
    "PG_STAT_GET_ACTIVITY",
    "PG_STAT_GET_BACKEND_ACTIVITY",
    "PG_TRY_ADVISORY_XACT_LOCK",
    "PG_TRY_ADVISORY_LOCK_SHARED",
    "PG_ADVISORY_UNLOCK_ALL",
    "PG_ADVISORY_UNLOCK",
    "PG_ADVISORY_UNLOCK_SHARED",
    "PG_CURRENT_LOGFILE",
    "PG_RELATION_FILEPATH",
    "PG_TABLESPACE_LOCATION",
    "PG_SWITCH_WAL",
    "TXID_CURRENT",
    "PG_LOGICAL_SLOT_GET_CHANGES",
    "PG_LOGICAL_SLOT_PEEK_CHANGES",
    "PG_LOGICAL_SLOT_GET_BINARY_CHANGES",
    "PG_LOGICAL_SLOT_PEEK_BINARY_CHANGES",
    "PG_CREATE_LOGICAL_REPLICATION_SLOT",
    "PG_DROP_REPLICATION_SLOT",
    "PG_CREATE_PHYSICAL_REPLICATION_SLOT",
    "PG_REPLICATION_SLOT_ADVANCE",
    "PG_NOTIFY",
    "PG_BACKUP_START",
    "PG_BACKUP_STOP",
    "PG_START_BACKUP",
    "PG_STOP_BACKUP",
    "PG_CREATE_RESTORE_POINT",
    "PG_FILE_WRITE",
    "PG_FILE_UNLINK",
    "PG_FILE_RENAME",
    "PG_LOG_BACKEND_MEMORY_CONTEXTS",
    "QUERY_TO_XML",
    "QUERY_TO_XML_AND_XMLSCHEMA",
    "QUERY_TO_XMLSCHEMA",
    "TABLE_TO_XML",
    "TABLE_TO_XML_AND_XMLSCHEMA",
    "TABLE_TO_XMLSCHEMA",
    "SCHEMA_TO_XML",
    "SCHEMA_TO_XML_AND_XMLSCHEMA",
    "SCHEMA_TO_XMLSCHEMA",
    "DATABASE_TO_XML",
    "DATABASE_TO_XML_AND_XMLSCHEMA",
    "DATABASE_TO_XMLSCHEMA",
    "CURSOR_TO_XML",
    "CURSOR_TO_XMLSCHEMA",
    "XPATH",
    "XPATH_EXISTS",
    "LOAD_FILE",
    "SLEEP",
    "BENCHMARK",
    "GET_LOCK",
    "RELEASE_LOCK",
    "RELEASE_ALL_LOCKS",
    "IS_FREE_LOCK",
    "MASTER_POS_WAIT",
    "SOURCE_POS_WAIT",
    "WAIT_FOR_EXECUTED_GTID_SET",
    "NEXTVAL",
    "SETVAL",
    "SET_CONFIG",
}

_LIMIT_ALL_RE = re.compile(r"\bLIMIT\s+ALL\b", re.IGNORECASE)


def _scan_sql_literals(
    sql: str, driver: str = "postgresql"
) -> tuple[str, list[tuple[int, int]]]:
    """Return (unquoted_sql, masked_spans); reject executable directives and unclosed literals."""
    out: list[str] = []
    masked_spans: list[tuple[int, int]] = []
    i = 0
    n = len(sql)
    is_mysql = driver != "postgresql"
    while i < n:
        ch = sql[i]
        # Line comments
        if ch == "-" and i + 1 < n and sql[i + 1] == "-":
            if is_mysql:
                next_ch = sql[i + 2] if i + 2 < n else ""
                if not next_ch or next_ch not in {" ", "\t", "\n", "\r", "\f", "\v"}:
                    raise ValueError(
                        "Ambiguous '--' sequence in MySQL SQL is not allowed; "
                        "use whitespace for subtraction or '-- ' for comments."
                    )
            start = i
            end = sql.find("\n", i + 2)
            i = n if end == -1 else end + 1
            masked_spans.append((start, i))
            out.append(" ")
            continue
        if is_mysql and ch == "#":
            start = i
            end = sql.find("\n", i + 1)
            i = n if end == -1 else end + 1
            masked_spans.append((start, i))
            out.append(" ")
            continue
        # Block comments & executable directives
        if ch == "/" and i + 1 < n and sql[i + 1] == "*":
            start = i
            prefix3 = sql[i : i + 3]
            prefix4 = sql[i : i + 4].upper()
            if prefix3 in {"/*!", "/*+"} or prefix4 == "/*M!":
                raise ValueError(
                    "Executable comments and optimizer hints are not allowed."
                )
            i += 2
            depth = 1
            while i < n and depth > 0:
                if not is_mysql and sql[i] == "/" and i + 1 < n and sql[i + 1] == "*":
                    depth += 1
                    i += 2
                elif sql[i] == "*" and i + 1 < n and sql[i + 1] == "/":
                    depth -= 1
                    i += 2
                else:
                    i += 1
            if depth != 0:
                raise ValueError("Unclosed SQL comment.")
            masked_spans.append((start, i))
            out.append(" ")
            continue
        # Single-quoted strings (and MySQL double-quoted strings with backslash escapes)
        if ch == "'" or (is_mysql and ch == '"'):
            start = i
            quote_char = ch
            allow_backslash = is_mysql
            if quote_char == "'" and not is_mysql and i > 0 and sql[i - 1] in {"e", "E"}:
                prev_before = sql[i - 2] if i >= 2 else ""
                if not (prev_before.isalnum() or prev_before == "_"):
                    allow_backslash = True
            i += 1
            closed = False
            while i < n:
                if sql[i] == quote_char:
                    if i + 1 < n and sql[i + 1] == quote_char:
                        i += 2
                        continue
                    i += 1
                    closed = True
                    break
                if allow_backslash and sql[i] == "\\" and i + 1 < n:
                    i += 2
                    continue
                i += 1
            if not closed:
                raise ValueError("Unclosed SQL string literal.")
            masked_spans.append((start, i))
            out.append(" ")
            continue
        # Quoted identifiers (PostgreSQL "..." and MySQL `...`)
        if ch == '"' or (is_mysql and ch == "`"):
            start = i
            quote_char = ch
            i += 1
            closed = False
            while i < n:
                if sql[i] == quote_char:
                    if i + 1 < n and sql[i + 1] == quote_char:
                        i += 2
                        continue
                    i += 1
                    closed = True
                    break
                i += 1
            if not closed:
                raise ValueError("Unclosed SQL quoted identifier.")
            masked_spans.append((start, i))
            out.append(" ")
            continue
        # PostgreSQL dollar-quoted strings (must not start inside an identifier)
        if not is_mysql and ch == "$":
            prev_ch = sql[i - 1] if i > 0 else ""
            if not (prev_ch.isalnum() or prev_ch in {"_", "$"}):
                match = re.match(r"\$(?:[^\W\d]\w*)?\$", sql[i:])
                if match:
                    start = i
                    tag = match.group(0)
                    end = sql.find(tag, i + len(tag))
                    if end == -1:
                        raise ValueError("Unclosed SQL dollar-quoted string.")
                    i = end + len(tag)
                    masked_spans.append((start, i))
                    out.append(" ")
                    continue
        out.append(ch)
        i += 1
    return "".join(out), masked_spans


def _strip_sql_literals(sql: str, driver: str = "postgresql") -> str:
    """Replace strings, quoted identifiers, and comments with spaces; reject executable comments."""
    unquoted, _ = _scan_sql_literals(sql, driver)
    return unquoted


_CODE_COLON_RE = re.compile(r"::|(?<!:):([A-Za-z_][A-Za-z0-9_]*)")


def _escape_code_colons(segment: str, required: set[str]) -> str:
    """Escape non-bind colons (including PostgreSQL :: casts) in unquoted SQL code."""
    parts: list[str] = []
    pos = 0
    for match in _CODE_COLON_RE.finditer(segment):
        parts.append(segment[pos : match.start()].replace(":", r"\:"))
        token = match.group(0)
        name = match.group(1)
        if name is not None and name in required:
            parts.append(token)
        else:
            parts.append(token.replace(":", r"\:"))
        pos = match.end()
    parts.append(segment[pos:].replace(":", r"\:"))
    return "".join(parts)


def _bindable_sql(sql: str, driver: str, required: set[str]) -> str:
    """Escape colons inside SQL literals/comments and non-bind code so SQLAlchemy text() is exact."""
    _, masked_spans = _scan_sql_literals(sql, driver)
    parts: list[str] = []
    prev = 0
    for start, end in masked_spans:
        parts.append(_escape_code_colons(sql[prev:start], required))
        parts.append(sql[start:end].replace(":", r"\:"))
        prev = end
    parts.append(_escape_code_colons(sql[prev:], required))
    return "".join(parts)


def _iter_tables_with_visible_ctes(
    node: exp.Expression, visible_ctes: frozenset[str] = frozenset()
) -> list[tuple[exp.Table, frozenset[str]]]:
    """Walk AST tracking lexically visible CTE names for each Table reference."""
    results: list[tuple[exp.Table, frozenset[str]]] = []

    def _visit(current: exp.Expression, scope_ctes: frozenset[str]) -> None:
        with_clause = current.args.get("with_")
        inner_ctes = scope_ctes
        if isinstance(with_clause, exp.With):
            is_recursive = bool(with_clause.args.get("recursive"))
            running_ctes = set(scope_ctes)
            for cte in with_clause.expressions:
                if not isinstance(cte, exp.CTE):
                    continue
                cte_name = cte.alias_or_name.lower() if cte.alias_or_name else ""
                if is_recursive and cte_name:
                    cte_body_scope = frozenset(running_ctes | {cte_name})
                else:
                    cte_body_scope = frozenset(running_ctes)
                if cte.this is not None:
                    _visit(cte.this, cte_body_scope)
                if cte_name:
                    running_ctes.add(cte_name)
            inner_ctes = frozenset(running_ctes)

        if isinstance(current, exp.Table):
            results.append((current, inner_ctes))

        for key, value in current.args.items():
            if key == "with_":
                continue
            if isinstance(value, exp.Expression):
                _visit(value, inner_ctes)
            elif isinstance(value, list):
                for item in value:
                    if isinstance(item, exp.Expression):
                        _visit(item, inner_ctes)

    _visit(node, visible_ctes)
    return results


def _validate_query_tables(
    statement: exp.Expression,
    driver: str,
    allowed_lower: set[str],
    default_schema: str | None,
) -> None:
    for table, visible_ctes in _iter_tables_with_visible_ctes(statement):
        if table.catalog or (table.db and table.db.lower() not in allowed_lower):
            raise ValueError("The query references a schema outside this source's allowlist.")
        if (
            driver != "postgresql"
            and not table.db
            and default_schema
            and table.name.lower() not in visible_ctes
            and default_schema.lower() not in allowed_lower
        ):
            raise ValueError("The query references a schema outside this source's allowlist.")
        if (
            driver == "postgresql"
            and not table.db
            and "pg_catalog" not in allowed_lower
            and table.name.lower().startswith("pg_")
        ):
            raise ValueError("Implicit pg_catalog system tables are not allowed.")


async def _validate_host_dns(host: str, port: int) -> None:
    """Resolve host via DNS and reject forbidden IP addresses before connecting."""
    normalized = host.strip().rstrip(".").strip("[]")
    if not normalized:
        raise ValueError("Database host is required.")
    try:
        literal_ip = ipaddress.ip_address(normalized)
    except ValueError:
        literal_ip = None
    if literal_ip is not None:
        if is_forbidden_ip_address(literal_ip):
            raise ValueError("Database host IP address is not permitted.")
        return
    try:
        infos = await asyncio.to_thread(
            socket.getaddrinfo, normalized, port, type=socket.SOCK_STREAM
        )
    except OSError as exc:
        raise ValueError("Database host could not be resolved.") from exc
    if not infos:
        raise ValueError("Database host could not be resolved.")
    for info in infos:
        try:
            resolved_ip = ipaddress.ip_address(info[4][0])
        except ValueError as exc:
            raise ValueError("Database host DNS response is invalid.") from exc
        if is_forbidden_ip_address(resolved_ip):
            raise ValueError("Database host IP address is not permitted.")


def validate_query(
    sql: str,
    driver: str,
    allowed_schemas: tuple[str, ...],
    parameters: dict[str, Any],
    row_limit: int | None = None,
    *,
    default_schema: str | None = None,
) -> str:
    if len(sql.encode()) > 65536:
        raise ValueError("SQL exceeds 64 KiB.")
    unquoted = _strip_sql_literals(sql, driver)
    if ":=" in unquoted:
        raise ValueError("Variable assignments are not allowed.")
    if driver == "postgresql" and _LIMIT_ALL_RE.search(unquoted):
        raise ValueError("LIMIT ALL is not allowed.")
    try:
        statements = sqlglot.parse(sql, read="postgres" if driver == "postgresql" else "mysql")
    except (sqlglot.errors.ParseError, sqlglot.errors.TokenError) as exc:
        raise ValueError("SQL cannot be parsed for this data source.") from exc
    if len(statements) != 1 or not isinstance(
        statements[0], (exp.Select, exp.Union, exp.Intersect, exp.Except)
    ):
        raise ValueError("Only one read-only SELECT/WITH query is allowed.")
    statement = statements[0]
    forbidden = (
        exp.Insert,
        exp.Update,
        exp.Delete,
        exp.Merge,
        exp.Create,
        exp.Drop,
        exp.Alter,
        exp.Set,
        exp.Copy,
        exp.TruncateTable,
        exp.Command,
        exp.Into,
        exp.Lock,
        exp.Transaction,
    )
    if any(isinstance(node, forbidden) for node in statement.walk()):
        raise ValueError("Mutations, SELECT INTO, and locking queries are not allowed.")
    if any(isinstance(node, exp.XMLTable) for node in statement.walk()):
        raise ValueError("This SQL function is not permitted.")
    for function in statement.find_all(exp.Func):
        name = (function.name if isinstance(function, exp.Anonymous) else function.sql_name()).upper()
        if name in _FORBIDDEN_FUNCTIONS or "_TO_XML" in name:
            raise ValueError("This SQL function is not permitted.")
    allowed_lower = {schema.lower() for schema in allowed_schemas}
    for dot in statement.find_all(exp.Dot):
        if isinstance(dot.expression, exp.Func):
            if isinstance(dot.this, exp.Identifier):
                if dot.this.name.lower() not in allowed_lower:
                    raise ValueError(
                        "The query references a schema outside this source's allowlist."
                    )
            else:
                raise ValueError(
                    "The query references a schema outside this source's allowlist."
                )
    _validate_query_tables(statement, driver, allowed_lower, default_schema)
    required = set(text(re.sub(r"::", "  ", unquoted)).compile().params)
    if required != set(parameters):
        raise ValueError("SQL parameters must exactly match the named placeholders.")
    if len(json.dumps(parameters, default=str).encode()) > 16384:
        raise ValueError("SQL parameters exceed 16 KiB.")
    normalized = sql.strip().rstrip(";")
    if row_limit is not None:
        limit = statement.args.get("limit")
        if limit is None:
            normalized += f"\nLIMIT {row_limit}"
        else:
            count: object
            if isinstance(limit, exp.Fetch):
                limit_options = limit.args.get("limit_options")
                if limit_options is not None and (
                    limit_options.args.get("with_ties") or limit_options.args.get("percent")
                ):
                    raise ValueError("FETCH WITH TIES and PERCENT are not allowed.")
                value = limit.args.get("count")
                if value is None:
                    count = 1
                elif isinstance(value, exp.Literal) and value.is_int:
                    count = int(value.this)
                elif isinstance(value, exp.Placeholder):
                    count = parameters.get(value.name)
                else:
                    raise ValueError("LIMIT must be an integer or named integer parameter.")
            else:
                value = limit.expression
                if isinstance(value, exp.Literal) and value.is_int:
                    count = int(value.this)
                elif isinstance(value, exp.Placeholder):
                    count = parameters.get(value.name)
                else:
                    raise ValueError("LIMIT must be an integer or named integer parameter.")
            if (
                isinstance(count, bool)
                or not isinstance(count, int)
                or count < 0
                or count > row_limit
            ):
                raise ValueError("LIMIT exceeds the source's maximum result rows.")
    return normalized


class DataQueryService:
    def __init__(
        self, repository: DataSourceRepository, settings: DataMcpServerSettings, encryption_key: str
    ) -> None:
        self.repository = repository
        self.settings = settings
        self._key = encryption_key
        self.pools = DataSourcePools(self._engine, settings)
        self._maintenance: asyncio.Task[None] | None = None
        self._queries: set[asyncio.Task[Any]] = set()
        self._closing = False

    def _engine(self, source: DataSourceConfig) -> AsyncEngine:
        password = JsonSecretCipher(self._key).decrypt(source.credentials_ciphertext)["password"]
        driver = "mysql+asyncmy" if source.driver == "mysql" else "postgresql+asyncpg"
        args: dict[str, Any] = {
            (
                "connect_timeout" if source.driver == "mysql" else "timeout"
            ): source.connect_timeout_seconds
        }
        if source.tls:
            args["ssl"] = ssl.create_default_context()
        return create_async_engine(
            URL.create(
                driver,
                username=source.username,
                password=password,
                host=source.host,
                port=source.port,
                database=source.database,
            ),
            pool_size=source.pool_size,
            max_overflow=0,
            pool_timeout=source.pool_timeout_seconds,
            pool_pre_ping=True,
            pool_recycle=300,
            connect_args=args,
            hide_parameters=True,
        )

    def _uses_default_engine_factory(self) -> bool:
        return getattr(self.pools, "_factory", None) == self._engine

    async def start(self) -> None:
        # Fail startup if configuration storage is unavailable, without connecting to business DBs.
        await self.repository.list_sources(page_size=1)
        self._maintenance = asyncio.create_task(self._maintain())

    async def _maintain(self) -> None:
        while True:
            await asyncio.sleep(min(30, self.settings.idle_pool_seconds))
            try:
                for source_id in self.pools.source_ids:
                    source = await self.repository.get_source(source_id)
                    await self.pools.retire(
                        source_id,
                        (
                            source.connection_revision
                            if source
                            and source.status == "active"
                            and source.server_id == self.settings.server_id
                            else None
                        ),
                    )
                await self.pools.reap()
            except Exception as exc:
                # Execution still rereads authoritative config before every query.
                logger.warning("Data pool maintenance failed error_type=%s", type(exc).__name__)
                continue

    async def execute(
        self, source: DataSourceConfig, sql: str, parameters: dict[str, Any], purpose: str
    ) -> dict[str, Any]:
        if (
            self._closing
            or source.status != "active"
            or source.server_id != self.settings.server_id
        ):
            raise ValueError("Data source is unavailable on this MCP server.")
        schemas = source.allowed_schemas or (
            (source.database,) if source.driver == "mysql" else ("public",)
        )
        validated = validate_query(
            sql,
            source.driver,
            schemas,
            parameters,
            source.max_rows + 1,
            default_schema=source.database if source.driver == "mysql" else None,
        )
        task = asyncio.current_task()
        assert task is not None
        self._queries.add(task)
        try:
            async with asyncio.timeout(source.query_timeout_seconds):
                if self._uses_default_engine_factory():
                    await _validate_host_dns(source.host, source.port)
                async with self.pools.lease(source) as engine:
                    async with engine.connect() as connection:
                        try:
                            timeout_ms = max(1, int(source.query_timeout_seconds * 1000))
                            if engine.dialect.name == "mysql":
                                sql_mode_raw = await connection.scalar(
                                    text("SELECT @@SESSION.sql_mode")
                                )
                                if not isinstance(sql_mode_raw, str):
                                    raise ValueError(
                                        "Unable to verify MySQL session sql_mode."
                                    )
                                modes = [
                                    mode.strip()
                                    for mode in sql_mode_raw.split(",")
                                    if mode.strip()
                                ]
                                incompatible_modes = {"NO_BACKSLASH_ESCAPES", "ANSI_QUOTES"}
                                if any(mode.upper() in incompatible_modes for mode in modes):
                                    safe_modes = [
                                        mode
                                        for mode in modes
                                        if mode.upper() not in incompatible_modes
                                    ]
                                    await connection.execute(
                                        text("SET SESSION sql_mode = :mode"),
                                        {"mode": ",".join(safe_modes)},
                                    )
                                    verified_mode = await connection.scalar(
                                        text("SELECT @@SESSION.sql_mode")
                                    )
                                    if not isinstance(verified_mode, str) or any(
                                        item.strip().upper() in incompatible_modes
                                        for item in verified_mode.split(",")
                                        if item.strip()
                                    ):
                                        raise ValueError(
                                            "Incompatible MySQL session sql_mode cannot be normalized."
                                        )
                                await connection.exec_driver_sql(
                                    "SET SESSION TRANSACTION READ ONLY"
                                )
                                await connection.exec_driver_sql(
                                    f"SET SESSION max_execution_time = {timeout_ms}"
                                )
                                await connection.commit()
                            async with connection.begin():
                                if engine.dialect.name == "postgresql":
                                    await connection.exec_driver_sql("SET TRANSACTION READ ONLY")
                                    await connection.execute(
                                        text("SELECT set_config('standard_conforming_strings', 'on', true)")
                                    )
                                    await connection.execute(
                                        text("SELECT set_config('statement_timeout', :ms, true)"),
                                        {"ms": str(timeout_ms)},
                                    )
                                    await connection.execute(
                                        text("SELECT set_config('search_path', :schemas, true)"),
                                        {
                                            "schemas": ", ".join(
                                                '"' + schema.replace('"', '""') + '"'
                                                for schema in schemas
                                            )
                                        },
                                    )
                                elif engine.dialect.name == "sqlite":
                                    await connection.exec_driver_sql("PRAGMA query_only=ON")
                                bindable = _bindable_sql(validated, source.driver, set(parameters))
                                result = await connection.stream(text(bindable), parameters)
                                columns = list(result.keys())
                                rows: list[dict[str, Any]] = []
                                truncated = False
                                metadata = {
                                    "columns": columns,
                                    "rows": [],
                                    "row_count": 0,
                                    "truncated": True,
                                    "data_source_tag": source.tag,
                                    "purpose": purpose,
                                }
                                used_bytes = (
                                    len(json.dumps(metadata, ensure_ascii=False).encode()) + 32
                                )
                                try:
                                    async for row in result.mappings():
                                        if len(rows) >= source.max_rows:
                                            truncated = True
                                            break
                                        candidate = to_jsonable_python(dict(row), fallback=str)
                                        row_bytes = (
                                            len(json.dumps(candidate, ensure_ascii=False).encode())
                                            + 2
                                        )
                                        if used_bytes + row_bytes > source.max_result_bytes:
                                            truncated = True
                                            break
                                        rows.append(candidate)
                                        used_bytes += row_bytes
                                finally:
                                    await result.close()
                                payload = {
                                    "columns": columns,
                                    "rows": rows,
                                    "row_count": len(rows),
                                    "truncated": truncated,
                                    "data_source_tag": source.tag,
                                    "purpose": purpose,
                                }
                                if (
                                    len(json.dumps(payload, ensure_ascii=False).encode())
                                    > source.max_result_bytes
                                ):
                                    raise ValueError(
                                        "Result metadata exceeds the configured byte limit."
                                    )
                                return payload
                        except BaseException:
                            # Unknown/cancelled driver state must never return to the pool.
                            with suppress(Exception):
                                await asyncio.shield(connection.invalidate())
                            raise
        finally:
            self._queries.discard(task)

    async def close(self) -> None:
        self._closing = True
        if self._maintenance:
            self._maintenance.cancel()
            with suppress(asyncio.CancelledError):
                await self._maintenance
        tasks = tuple(self._queries)
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.wait(tasks, timeout=self.settings.shutdown_timeout_seconds)
        await self.pools.close()
