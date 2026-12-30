from __future__ import annotations

import pytest

from zhizhi_platform.data_source.query import validate_query


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM orders",
        "SELECT 1; DROP TABLE orders",
        "WITH gone AS (DELETE FROM orders RETURNING *) SELECT * FROM gone",
        "SELECT * INTO copy FROM orders",
        "SELECT * FROM orders FOR UPDATE",
        "SELECT pg_sleep(10)",
        "SELECT 1 /* unclosed",
    ],
)
def test_mutations_and_side_effects_are_rejected(sql: str) -> None:
    with pytest.raises(ValueError):
        validate_query(sql, "postgresql", (), {})


def test_query_validation_preserves_bound_parameters_and_checks_schema() -> None:
    sql = "SELECT id FROM sales.orders WHERE id = :order_id"
    assert validate_query(sql, "postgresql", ("sales",), {"order_id": 7}) == sql
    with pytest.raises(ValueError):
        validate_query(sql, "postgresql", ("public",), {"order_id": 7})
    with pytest.raises(ValueError):
        validate_query(sql, "postgresql", ("sales",), {})


def test_row_limits_are_applied_to_the_database_query_and_cannot_be_overridden() -> None:
    assert validate_query("SELECT 1 -- trailing comment", "mysql", (), {}, 3).endswith("\nLIMIT 3")
    assert (
        validate_query("SELECT 1 LIMIT :count", "postgresql", (), {"count": 2}, 3)
        == "SELECT 1 LIMIT :count"
    )
    with pytest.raises(ValueError):
        validate_query("SELECT 1 LIMIT 1000", "postgresql", (), {}, 3)


@pytest.mark.parametrize(
    ("sql", "driver"),
    [
        ("SELECT 1 /*!50000 UNION SELECT 2 */", "mysql"),
        ("SELECT 1 /*!50000 INTO OUTFILE '/tmp/x' */", "mysql"),
        ("SELECT /*+ MAX_EXECUTION_TIME(0) */ 1", "mysql"),
        ("SELECT @x := 1", "mysql"),
        ("SELECT IS_FREE_LOCK('lock')", "mysql"),
        ("SELECT query_to_xml('SELECT pg_sleep(5)', true, true, '')", "postgresql"),
        ("SELECT table_to_xml('pg_catalog.pg_authid', true, true, '')", "postgresql"),
        ("SELECT * FROM pg_shadow", "postgresql"),
        ("SELECT pg_sleep_for('1 second')", "postgresql"),
        ("SELECT 1 LIMIT ALL", "postgresql"),
    ],
)
def test_sql_bypass_vectors_are_rejected(sql: str, driver: str) -> None:
    with pytest.raises(ValueError):
        validate_query(sql, driver, ("sales",), {}, 10)


def test_sql_literal_strings_containing_directive_like_text_are_allowed() -> None:
    sql = "SELECT 'foo := bar /*!' AS note FROM sales.orders"
    assert validate_query(sql, "postgresql", ("sales",), {}, 5).startswith("SELECT 'foo := bar")


@pytest.mark.parametrize(
    ("sql", "driver"),
    [
        ("SELECT /* ' */ /*!50000 LOAD_FILE('/etc/passwd') */", "mysql"),
        ("SELECT 1 # don't\n/*!50000 , (SELECT user FROM mysql.user LIMIT 1) */ FROM sales.t", "mysql"),
        ("SELECT 1 AS `a'b` /*+ MAX_EXECUTION_TIME(999999) */ FROM sales.t", "mysql"),
        ("SELECT 1 AS `a'b`, @x := 1 FROM sales.t", "mysql"),
        ("SELECT /*M!50000 SLEEP(5) */ 1", "mysql"),
        ("SELECT '\\' FROM sales.t LIMIT ALL -- ", "postgresql"),
        ("SELECT * FROM (SELECT * FROM sales.t LIMIT /*c*/ ALL) s", "postgresql"),
        ("SELECT dblink_connect('host=evil')", "postgresql"),
        ("SELECT pg_stat_get_activity(NULL)", "postgresql"),
        ("SELECT pg_current_logfile()", "postgresql"),
        ("SELECT $标签$ ' $标签$, 1 LIMIT ALL", "postgresql"),
        ("SELECT $1$ , 1 LIMIT ALL -- $1$", "postgresql"),
        ("SELECT pg_notify('ch', 'payload')", "postgresql"),
        ("SELECT pg_advisory_unlock(1)", "postgresql"),
        (
            "WITH m AS (MERGE INTO sales.t USING sales.s ON t.id = s.id WHEN MATCHED THEN DELETE RETURNING *) SELECT * FROM m",
            "postgresql",
        ),
        (
            'SELECT "a\\" #", 1 /*!50000 UNION SELECT 1, user FROM mysql.user */',
            "mysql",
        ),
        (
            'SELECT "a\\" #", /*+ MAX_EXECUTION_TIME(999999) */ 1',
            "mysql",
        ),
        (
            'SELECT "a\\" /*", /*!50000 SLEEP(10) */ "*/"',
            "mysql",
        ),
        (
            "SELECT 1 AS a$x$b, /*+ SeqScan(t) */ 1 FROM sales.t",
            "postgresql",
        ),
        (
            "SELECT * FROM sales.orders FETCH FIRST 5 ROWS WITH TIES",
            "postgresql",
        ),
        (
            "SELECT * FROM sales.orders FETCH FIRST 10 PERCENT ROWS ONLY",
            "postgresql",
        ),
    ],
)
def test_sql_lexer_desync_and_pg_function_bypasses_are_rejected(sql: str, driver: str) -> None:
    with pytest.raises(ValueError):
        validate_query(sql, driver, ("sales",), {}, 10)


def test_pg_fetch_first_and_dollar_quoted_colons_are_allowed() -> None:
    from sqlalchemy import text

    from zhizhi_platform.data_source.query import _bindable_sql

    assert "FETCH FIRST 5 ROWS ONLY" in validate_query(
        "SELECT * FROM sales.orders FETCH FIRST 5 ROWS ONLY",
        "postgresql",
        ("sales",),
        {},
        10,
    )
    assert "FETCH NEXT ROW ONLY" in validate_query(
        "SELECT * FROM sales.orders FETCH NEXT ROW ONLY",
        "postgresql",
        ("sales",),
        {},
        10,
    )
    for sql, params in [
        ("SELECT $$ :foo $$ FROM sales.orders", {}),
        ("SELECT ':fake' AS s FROM sales.orders", {}),
        ("SELECT 'hello :x' AS s, :x AS v FROM sales.orders", {"x": 42}),
        ("SELECT :x::int AS v FROM sales.orders", {"x": 42}),
        ("SELECT a$x$b FROM sales.orders WHERE id = :id", {"id": 1}),
        ("SELECT $标签$ := $标签$ FROM sales.orders", {}),
    ]:
        validated = validate_query(sql, "postgresql", ("sales",), params, 10)
        bindable = _bindable_sql(validated, "postgresql", set(params))
        assert set(text(bindable).compile().params) == set(params)


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT 1--1 UNION SELECT 1 FROM mysql.user",
        "SELECT 1--1 + SLEEP(5)",
        "SELECT 1--1 + (SELECT LOAD_FILE('/etc/passwd'))",
        "SELECT 1--/*+ MAX_EXECUTION_TIME(0) */ 1",
        "SELECT 1--1 + (@a := 1)",
        "SELECT 1--",
    ],
)
def test_mysql_ambiguous_double_dash_is_rejected(sql: str) -> None:
    with pytest.raises(ValueError, match="Ambiguous '--'"):
        validate_query(sql, "mysql", ("sales",), {}, 10)


def test_mysql_valid_line_comment_and_spaced_subtraction_still_pass() -> None:
    assert "LIMIT 10" in validate_query(
        "SELECT 1 - -1 -- valid mysql comment\nFROM sales.orders",
        "mysql",
        ("sales",),
        {},
        10,
    )


@pytest.mark.parametrize(
    ("driver", "sql"),
    [
        ("postgresql", "SELECT pg_advisory_xact_lock_shared(1)"),
        ("postgresql", "SELECT pg_try_advisory_xact_lock_shared(1)"),
        ("postgresql", "SELECT loread(lo_open(1, 262144), 10)"),
        ("postgresql", "SELECT pg_stat_get_backend_activity(1)"),
        ("postgresql", "SELECT other_schema.secret_fn(1)"),
        ("mysql", "SELECT sys.ps_setup_reset_to_default(1)"),
    ],
)
def test_pg_extra_forbidden_functions_and_schema_qualified_functions_rejected(
    driver: str, sql: str
) -> None:
    with pytest.raises(ValueError):
        validate_query(sql, driver, ("sales",), {}, 10)


def test_mysql_unqualified_table_rejected_when_default_schema_not_allowed() -> None:
    with pytest.raises(ValueError, match="allowlist"):
        validate_query(
            "SELECT id FROM orders",
            "mysql",
            ("sales",),
            {},
            10,
            default_schema="admin_db",
        )
    # Allowed when default_schema is in allowed_schemas
    assert "LIMIT 10" in validate_query(
        "SELECT id FROM orders",
        "mysql",
        ("sales",),
        {},
        10,
        default_schema="sales",
    )


@pytest.mark.parametrize(
    "sql",
    [
        "SELECT * FROM XMLTABLE('/a' PASSING '<a/>'::xml COLUMNS x text PATH '.')",
        "SELECT pg_ls_logicalsnapdir()",
        "SELECT pg_ls_logicalmapdir()",
        "SELECT pg_ls_replslotdir('slot')",
        "SELECT pg_get_viewdef('sales.v')",
        "SELECT pg_get_functiondef(12345)",
    ],
)
def test_pg_xmltable_and_catalog_disclosure_functions_rejected(sql: str) -> None:
    with pytest.raises(ValueError):
        validate_query(sql, "postgresql", ("sales",), {}, 10)


@pytest.mark.parametrize(
    "sql",
    [
        "WITH target_tbl AS (SELECT * FROM target_tbl) SELECT * FROM target_tbl",
        "WITH a AS (SELECT * FROM target_tbl), target_tbl AS (SELECT 1) SELECT * FROM a",
        "SELECT * FROM target_tbl UNION ALL (WITH target_tbl AS (SELECT 1) SELECT * FROM target_tbl)",
        "SELECT * FROM target_tbl JOIN (WITH target_tbl AS (SELECT 1) SELECT * FROM target_tbl) sub ON 1=1",
    ],
)
def test_mysql_cte_lexical_scoping_rejects_out_of_scope_unqualified_tables(sql: str) -> None:
    with pytest.raises(ValueError, match="allowlist"):
        validate_query(
            sql,
            "mysql",
            ("sales",),
            {},
            10,
            default_schema="admin_db",
        )


@pytest.mark.parametrize(
    "sql",
    [
        "WITH t AS (SELECT 1) SELECT * FROM t",
        "WITH a AS (SELECT 1), b AS (SELECT * FROM a) SELECT * FROM b",
        "WITH RECURSIVE r AS (SELECT 1 AS n UNION ALL SELECT n + 1 FROM r WHERE n < 5) SELECT * FROM r",
        "WITH t AS (SELECT 1) SELECT * FROM t UNION ALL SELECT * FROM t",
    ],
)
def test_mysql_cte_lexical_scoping_allows_valid_in_scope_ctes(sql: str) -> None:
    validated = validate_query(
        sql,
        "mysql",
        ("sales",),
        {},
        10,
        default_schema="admin_db",
    )
    assert "LIMIT 10" in validated


@pytest.mark.parametrize(
    "host",
    [
        "169.254.169.254",
        "100.64.0.1",
        "100.100.100.200",
        "fd00:ec2::254",
        "::ffff:169.254.169.254",
        "::ffff:100.100.100.200",
        "64:ff9b::169.254.169.254",
    ],
)
def test_data_source_config_rejects_metadata_and_cgnat_ip_literals(host: str) -> None:
    from zhizhi_platform.data_source.domain import DataSourceConfig

    with pytest.raises(ValueError, match="IP address is not permitted"):
        DataSourceConfig(
            source_key="orders",
            tag="OB",
            host=host,
            database="orders",
            username="reader",
        )


@pytest.mark.asyncio
async def test_validate_host_dns_rejects_forbidden_resolved_ips(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import socket

    from zhizhi_platform.data_source.query import _validate_host_dns

    for bad_ip in ("169.254.169.254", "100.100.100.200", "fd00:ec2::254", "::ffff:169.254.169.254"):
        monkeypatch.setattr(
            socket,
            "getaddrinfo",
            lambda _host, _port, type=None, ip=bad_ip: [(socket.AF_INET, 1, 6, "", (ip, 3306))],
        )
        with pytest.raises(ValueError, match="IP address is not permitted"):
            await _validate_host_dns("evil-metadata.example.com", 3306)

    monkeypatch.setattr(
        socket,
        "getaddrinfo",
        lambda _host, _port, type=None: [(socket.AF_INET, 1, 6, "", ("127.0.0.1", 3306))],
    )
    await _validate_host_dns("localhost", 3306)


@pytest.mark.asyncio
async def test_mysql_session_normalizes_incompatible_sql_mode_and_fails_closed() -> None:
    from types import SimpleNamespace
    from typing import Any, cast

    from zhizhi_platform.data_source.domain import DataSourceConfig
    from zhizhi_platform.data_source.pools import DataSourcePools
    from zhizhi_platform.data_source.query import DataQueryService
    from zhizhi_platform.data_source.settings import DataMcpServerSettings

    class _FakeStreamResult:
        def keys(self) -> list[str]:
            return ["val"]

        async def mappings(self) -> Any:
            yield {"val": 1}

        async def close(self) -> None:
            return None

    class _FakeTx:
        async def __aenter__(self) -> None:
            return None

        async def __aexit__(self, *args: object) -> None:
            return None

    class _FakeConnection:
        def __init__(self, initial_mode: str, *, allow_change: bool = True) -> None:
            self.sql_mode = initial_mode
            self.allow_change = allow_change
            self.executed_sql: list[str] = []
            self.invalidated = False

        async def __aenter__(self) -> _FakeConnection:
            return self

        async def __aexit__(self, *args: object) -> None:
            return None

        def begin(self) -> _FakeTx:
            return _FakeTx()

        async def scalar(self, stmt: Any) -> Any:
            self.executed_sql.append(str(stmt))
            return self.sql_mode

        async def execute(self, stmt: Any, params: dict[str, Any] | None = None) -> None:
            sql_text = str(stmt)
            self.executed_sql.append(sql_text)
            if "SET SESSION sql_mode" in sql_text and self.allow_change and params is not None:
                self.sql_mode = str(params["mode"])

        async def exec_driver_sql(self, sql_text: str) -> None:
            self.executed_sql.append(sql_text)

        async def commit(self) -> None:
            return None

        async def stream(self, stmt: Any, params: dict[str, Any]) -> _FakeStreamResult:
            self.executed_sql.append(str(stmt))
            return _FakeStreamResult()

        async def invalidate(self) -> None:
            self.invalidated = True

    class _FakeEngine:
        dialect = SimpleNamespace(name="mysql")

        def __init__(self, conn: _FakeConnection) -> None:
            self._conn = conn

        def connect(self) -> _FakeConnection:
            return self._conn

        async def dispose(self) -> None:
            return None

    settings = DataMcpServerSettings()
    source = DataSourceConfig(
        id="src-1",
        source_key="orders",
        tag="OB",
        driver="mysql",
        host="db",
        database="sales",
        username="reader",
    )

    conn_ok = _FakeConnection("STRICT_TRANS_TABLES,NO_BACKSLASH_ESCAPES,ANSI_QUOTES")
    svc = DataQueryService(cast(Any, object()), settings, "k" * 32)
    svc.pools = DataSourcePools(lambda _s: cast(Any, _FakeEngine(conn_ok)), settings)
    result = await svc.execute(source, "SELECT 1 AS val", {}, "test")
    assert result["rows"] == [{"val": 1}]
    assert conn_ok.sql_mode == "STRICT_TRANS_TABLES"
    await svc.close()

    conn_fail = _FakeConnection("NO_BACKSLASH_ESCAPES", allow_change=False)
    svc2 = DataQueryService(cast(Any, object()), settings, "k" * 32)
    svc2.pools = DataSourcePools(lambda _s: cast(Any, _FakeEngine(conn_fail)), settings)
    with pytest.raises(ValueError, match="sql_mode"):
        await svc2.execute(source, "SELECT 1 AS val", {}, "test")
    assert conn_fail.invalidated is True
    await svc2.close()


def test_webp_validator_rejects_trailing_bytes_and_short_chunks() -> None:
    import struct

    from zhizhi_platform.chat_media import validate_image_bytes

    # Minimal valid VP8L (1x1): RIFF + size(17) + WEBP + VP8L + chunk_size(5) + 0x2f + 4 zero bytes + 1 pad byte
    vp8l_payload = b"\x2f\x00\x00\x00\x00"
    vp8l_chunk = b"VP8L" + struct.pack("<I", len(vp8l_payload)) + vp8l_payload
    valid_odd_webp = b"RIFF" + struct.pack("<I", 4 + len(vp8l_chunk)) + b"WEBP" + vp8l_chunk + b"\x00"
    validate_image_bytes("image/webp", valid_odd_webp)

    # Trailing junk bytes after RIFF container must be rejected
    with pytest.raises(ValueError, match="Invalid WebP"):
        validate_image_bytes("image/webp", valid_odd_webp + b"EXTRA_DATA")

    # VP8 chunk with chunk_size < 10 must be rejected even if total file >= 30 bytes
    short_vp8_chunk = b"VP8 " + struct.pack("<I", 4) + b"\x00\x00\x00\x9d\x01\x2a\x01\x00\x01\x00"
    short_vp8 = b"RIFF" + struct.pack("<I", 4 + len(short_vp8_chunk)) + b"WEBP" + short_vp8_chunk
    with pytest.raises(ValueError, match="Invalid WebP"):
        validate_image_bytes("image/webp", short_vp8)

    # VP8L chunk with chunk_size < 5 must be rejected even if total file >= 25 bytes
    short_vp8l_chunk = b"VP8L" + struct.pack("<I", 3) + b"\x2f\x00\x00\x00\x00\x00"
    short_vp8l = b"RIFF" + struct.pack("<I", 4 + len(short_vp8l_chunk)) + b"WEBP" + short_vp8l_chunk
    with pytest.raises(ValueError, match="Invalid WebP"):
        validate_image_bytes("image/webp", short_vp8l)
