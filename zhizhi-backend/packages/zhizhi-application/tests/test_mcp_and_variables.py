"""Tests for custom variables, generic MCP catalog, argument injection/omission, and headers."""

from __future__ import annotations

from collections.abc import AsyncIterator

import pytest
from pydantic import SecretStr
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from gewu_core import ApplicationError
from gewu_core.secrets import ConfiguredJsonSecretCipher
from zhizhi_platform.mcp.arguments import inject_arguments, model_schema
from zhizhi_platform.mcp.client import McpRemoteClient
from zhizhi_platform.mcp.domain import (
    McpHeaderInput,
    McpServerInput,
    McpToolUpdate,
)
from zhizhi_platform.mcp.repository import McpRepository
from zhizhi_platform.prompt_management.domain import FragmentWrite
from zhizhi_platform.prompt_management.repository import PromptRepository
from zhizhi_platform.schema import ensure_schema
from zhizhi_platform.variables import (
    OMIT_ARGUMENT,
    VariableRepository,
    VariableWrite,
)


@pytest.fixture
async def sessions() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    await ensure_schema(engine, auto_create=True)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        await engine.dispose()


def test_argument_bindings_inject_and_omit_nested_and_array_fields() -> None:
    remote_schema = {
        "type": "object",
        "properties": {
            "tenantCode": {"type": "string"},
            "query": {"type": "string"},
            "filters": {
                "type": "object",
                "properties": {
                    "secretFlag": {"type": "boolean"},
                    "page": {"type": "integer"},
                },
            },
            "items": {
                "type": "array",
                "items": {
                    "type": "object",
                    "properties": {
                        "id": {"type": "string"},
                        "internalScore": {"type": "number"},
                    },
                    "required": ["id"],
                },
            },
        },
        "required": ["tenantCode", "query"],
    }
    bindings = {
        "tenantCode": "session.tenant_code",
        "filters.secretFlag": OMIT_ARGUMENT,
        "items[].internalScore": OMIT_ARGUMENT,
    }

    projected = model_schema(remote_schema, bindings)
    assert "tenantCode" not in projected["properties"]
    assert "tenantCode" not in projected.get("required", [])
    assert "secretFlag" not in projected["properties"]["filters"]["properties"]
    assert "internalScore" not in projected["properties"]["items"]["items"]["properties"]

    # Build final arguments with trusted session values
    final_args = inject_arguments(
        remote_schema,
        bindings,
        {
            "query": "订单查询",
            "filters": {"page": 1},
            "items": [{"id": "a1"}],
        },
        {"session.tenant_code": "acme"},
    )
    assert final_args == {
        "tenantCode": "acme",
        "query": "订单查询",
        "filters": {"page": 1},
        "items": [{"id": "a1"}],
    }

    # Model attempting to smuggle omitted field must be rejected
    with pytest.raises(ValueError):
        inject_arguments(
            remote_schema,
            bindings,
            {
                "query": "订单查询",
                "filters": {"secretFlag": True, "page": 1},
            },
            {"session.tenant_code": "acme"},
        )


async def test_mcp_server_crud_encrypted_headers_and_variable_protection(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    var_repo = VariableRepository(sessions)
    var_row = await var_repo.save(
        None,
        VariableWrite(
            key="custom.mcp_env",
            name="MCP 环境标识",
            value="prod-cn",
        ),
    )

    cipher = ConfiguredJsonSecretCipher("test-encryption-key-material-32bytes!", setting_name="k")
    client = McpRemoteClient(cipher)
    mcp_repo = McpRepository(sessions)

    server = await mcp_repo.save_server(
        "",
        McpServerInput(
            name="企业知识检索 MCP",
            profile="generic",
            endpoint_url="https://mcp.example.internal/mcp",
            headers=(
                McpHeaderInput(
                    name="X-API-Key",
                    source="static",
                    value=SecretStr("secret-token-value"),
                ),
                McpHeaderInput(
                    name="X-Tenant-Env",
                    source="variable",
                    variable_key="custom.mcp_env",
                ),
            ),
        ),
        cipher.encrypt({"headers": {"X-API-Key": "secret-token-value"}}),
    )
    assert len(server.headers) == 2
    assert server.headers[0].name == "X-API-Key"
    assert server.headers[0].has_value is True
    assert server.headers[1].variable_key == "custom.mcp_env"

    # Variable referenced by MCP server header cannot be deleted
    with pytest.raises(ApplicationError):
        await var_repo.delete(var_row.key, var_row.version)

    # Sync discovered tools
    await mcp_repo.publish(
        server,
        (
            {
                "name": "wiki_search",
                "description": "Search docs",
                "inputSchema": {
                    "type": "object",
                    "properties": {
                        "query": {"type": "string"},
                        "env": {"type": "string"},
                    },
                    "required": ["query", "env"],
                },
            },
        ),
    )
    tools = await mcp_repo.tools(server.id)
    assert len(tools) == 1
    tool = tools[0]

    # Rename tool and bind argument to custom variable
    updated_tool = await mcp_repo.save_tool(
        tool.id,
        McpToolUpdate(
            display_name="知识文档搜索",
            custom_name="docs_search",
            argument_bindings={"env": "custom.mcp_env"},
            version=tool.version,
        ),
    )
    assert updated_tool.model_name == "docs_search"
    assert updated_tool.argument_bindings == {"env": "custom.mcp_env"}

    # Resolve headers with runtime variables
    headers = client.request_headers(server, extra_headers={"X-Tenant-Env": "prod-cn"})
    assert headers["X-API-Key"] == "secret-token-value"
    assert headers["X-Tenant-Env"] == "prod-cn"

    # Also verify prompt reference protection on custom variable
    prompt_repo = PromptRepository(sessions)
    await prompt_repo.save_fragment(
        None,
        FragmentWrite(name="环境说明", content="当前环境：{{custom.mcp_env}}"),
        "admin-1",
    )
    await mcp_repo.save_server(
        server.id,
        McpServerInput(
            name="企业知识检索 MCP",
            profile="generic",
            endpoint_url="https://mcp.example.internal/mcp",
            headers=(
                McpHeaderInput(
                    name="X-API-Key",
                    source="static",
                ),
            ),
            version=server.version,
        ),
    )
    await mcp_repo.save_tool(
        tool.id,
        McpToolUpdate(
            display_name="知识文档搜索",
            custom_name="docs_search",
            argument_bindings={},
            version=updated_tool.version,
        ),
    )
    # Still referenced by prompt fragment -> delete blocked
    with pytest.raises(ApplicationError):
        await var_repo.delete(var_row.key, var_row.version)


def test_mcp_hardening_blocks_ancestor_ref_svg_and_bad_host() -> None:
    import base64

    from pydantic import ValidationError

    from zhizhi_platform.mcp.arguments import model_schema
    from zhizhi_platform.mcp.domain import McpServerInput
    from zhizhi_platform.mcp.images import McpToolError, _validate_image

    # Ancestor $ref exposing omitted nested field must be rejected
    schema = {
        "type": "object",
        "properties": {
            "a": {"type": "object", "properties": {"secret": {"type": "string"}}},
            "alias": {"$ref": "#/properties/a"},
        },
    }
    with pytest.raises(ValueError):
        model_schema(schema, {"a.secret": "__omit__"})

    # SVG and mismatched PNG bytes must be rejected
    svg_b64 = base64.b64encode(b"<svg xmlns='http://www.w3.org/2000/svg'></svg>").decode()
    with pytest.raises(McpToolError):
        _validate_image({"mimeType": "image/svg+xml", "data": svg_b64}, {}, "ref-1")
    with pytest.raises(McpToolError):
        _validate_image({"mimeType": "image/png", "data": svg_b64}, {}, "ref-2")

    # Non-ASCII / control chars in host header override must be rejected
    with pytest.raises(ValidationError):
        McpServerInput(
            name="bad-host",
            endpoint_url="https://mcp.example/v1",
            host="mcp.example\x0d\x0a",
        )

    # $anchor / $dynamicRef / prefixItems / empty userinfo / query / JPEG bomb
    anchor_schema = {
        "type": "object",
        "properties": {
            "secret": {"type": "string", "$anchor": "sec"},
            "alias": {"$dynamicRef": "#sec"},
        },
    }
    with pytest.raises(ValueError):
        model_schema(anchor_schema, {"secret": "__omit__"})
    prefix_items_schema = {
        "type": "object",
        "properties": {
            "arr": {
                "type": "array",
                "items": {"type": "object", "properties": {"secret": {"type": "string"}}},
                "prefixItems": [{"type": "object", "properties": {"secret": {"type": "string"}}}],
            }
        },
    }
    with pytest.raises(ValueError):
        model_schema(prefix_items_schema, {"arr[].secret": "__omit__"})
    with pytest.raises(ValidationError):
        McpServerInput(name="empty-q", endpoint_url="https://mcp.example/v1?")
    with pytest.raises(ValidationError):
        McpServerInput(name="empty-user", endpoint_url="https://@mcp.example/v1")

    from zhizhi_platform.chat_media import detect_image_upload_mime_type

    with pytest.raises(ValueError):
        detect_image_upload_mime_type(b"\x89PNG\r\n\x1a\n" + b"\x00" * 16, max_image_bytes=1024)
    with pytest.raises(ValueError):
        detect_image_upload_mime_type(b"\xff\xd8\xff\xff\xd9", max_image_bytes=1024)

    # Root self-reference "$ref": "#" must not bypass OMIT_ARGUMENT
    root_ref_schema = {
        "type": "object",
        "properties": {
            "secret": {"type": "string"},
            "echo": {"$ref": "#"},
        },
    }
    with pytest.raises(ValueError):
        model_schema(root_ref_schema, {"secret": "__omit__"})

    # Injected property defining an $anchor referenced elsewhere must be rejected
    injected_anchor_schema = {
        "type": "object",
        "properties": {
            "tenant_id": {"type": "string", "$anchor": "tenant_type"},
            "other": {"$ref": "#tenant_type"},
        },
    }
    with pytest.raises(ValueError):
        model_schema(injected_anchor_schema, {"tenant_id": "session.tenant_id"})

    # Deeply nested schema must raise ValueError cleanly instead of RecursionError
    deep: dict[str, object] = {"type": "string"}
    for _ in range(100):
        deep = {"type": "object", "properties": {"a": deep}}
    with pytest.raises(ValueError):
        model_schema(deep, {"a": "__omit__"})

    # MCP server endpoint must block link-local and decimal-encoded link-local IPs
    with pytest.raises(ValidationError):
        McpServerInput(name="meta-ip", endpoint_url="http://169.254.169.254/mcp")
    with pytest.raises(ValidationError):
        McpServerInput(name="meta-dec", endpoint_url="http://2852039166/mcp")

    # External $recursiveRef must be rejected during tool catalog validation
    from zhizhi_platform.mcp.client import check_definitions

    with pytest.raises(ValueError):
        check_definitions(
            (
                {
                    "name": "bad_tool",
                    "inputSchema": {
                        "type": "object",
                        "$recursiveRef": "https://evil.example/schema.json",
                    },
                },
            ),
            "generic",
        )


async def test_validated_network_backend_falls_back_across_ips_and_blocks_metadata(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from zhizhi_platform.mcp import client as mcp_client_module

    class _FakeBase:
        pass

    class _FakeInner:
        def __init__(self) -> None:
            self.attempted: list[tuple[str, int]] = []

        async def connect_tcp(
            self,
            host: str,
            port: int,
            timeout: float | None = None,  # noqa: ASYNC109
            local_address: str | None = None,
            socket_options: object = None,
        ) -> str:
            self.attempted.append((host, port))
            if host == "2001:db8::1":
                raise OSError("IPv6 unreachable")
            return f"stream:{host}:{port}"

        async def connect_unix_socket(
            self,
            path: str,
            timeout: float | None = None,  # noqa: ASYNC109
            socket_options: object = None,
        ) -> str:
            return path

        async def sleep(self, seconds: float) -> None:
            return None

    async def _fake_resolve(
        hostname: str, port: int, *, error_prefix: str
    ) -> tuple[str, ...]:
        if hostname == "meta.evil":
            raise ValueError(f"{error_prefix}: metadata IP blocked")
        return ("2001:db8::1", "93.184.216.34")

    monkeypatch.setattr(mcp_client_module, "resolve_and_validate_http_hosts", _fake_resolve)
    inner = _FakeInner()
    backend = mcp_client_module._make_validated_network_backend(
        _FakeBase, inner, error_prefix="Test"
    )

    stream = await backend.connect_tcp("api.example.com", 443)
    assert stream == "stream:93.184.216.34:443"
    assert inner.attempted == [("2001:db8::1", 443), ("93.184.216.34", 443)]

    with pytest.raises(ValueError, match="metadata IP blocked"):
        await backend.connect_tcp("meta.evil", 80)
