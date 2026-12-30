"""Global MCP administration and on-demand/background tool discovery."""

import asyncio
import logging
from typing import Any

import httpx2

from gewu_core import ApplicationError, ApplicationErrorKind
from zhizhi_platform.audit import AdminAuditActor, AdminAuditWriter
from zhizhi_platform.iam import AdminSessionUser
from zhizhi_platform.mcp.client import McpRemoteClient
from zhizhi_platform.mcp.domain import (
    McpServerInput,
    McpServerVariablesUpdate,
    McpToolUpdate,
)
from zhizhi_platform.mcp.repository import McpRepository
from zhizhi_platform.prompt_management.catalog import VARIABLES
from zhizhi_platform.variables import VariableRepository

logger = logging.getLogger(__name__)


_SAFE_DISCOVERY_VALUE_ERRORS = frozenset(
    {
        "MCP tool catalog exceeds its limit.",
        "Invalid or duplicate MCP tool name.",
        "MCP inputSchema must be an object.",
        "MCP schemas may only reference their own document.",
        "Data MCP must expose query_business_data.",
        "Reserved business tools must use their reviewed adapters.",
        "Too many MCP catalog pages.",
        "Invalid MCP credential.",
        "MCP response exceeds its size limit.",
        "MCP requires an asynchronous response stream.",
    }
)


def _safe_discovery_detail(exc: Exception) -> str:
    if isinstance(exc, TimeoutError):
        return "timeout"
    if isinstance(exc, httpx2.HTTPStatusError):
        return f"http status {exc.response.status_code}"
    if isinstance(exc, ValueError) and str(exc) in _SAFE_DISCOVERY_VALUE_ERRORS:
        return str(exc)
    return type(exc).__name__


class McpCatalogService:
    def __init__(
        self,
        repository: McpRepository,
        remote: McpRemoteClient,
        audit: AdminAuditWriter | None = None,
    ) -> None:
        self.repository, self.remote, self.audit = repository, remote, audit

    @staticmethod
    def require_super(user: AdminSessionUser) -> None:
        if not user.is_super:
            raise ApplicationError(ApplicationErrorKind.FORBIDDEN, "仅超级管理员可管理 MCP 服务。")

    async def page(self, user: AdminSessionUser) -> dict[str, Any]:
        self.require_super(user)
        servers = await self.repository.servers()
        profiles = {row.id: row.profile for row in servers}
        custom_vars = await VariableRepository(self.repository.sessions).list()
        return {
            "servers": [row.model_dump() for row in servers],
            "tools": [
                {
                    **row.model_dump(),
                    "input_schema": row.base_input_schema(profiles[row.server_id]),
                    "model_input_schema": (
                        row.effective_input_schema(profiles[row.server_id])
                        if profiles[row.server_id] != "business_data"
                        and not row.configuration_error(profiles[row.server_id])
                        else None
                    ),
                    "configuration_error": row.configuration_error(profiles[row.server_id]),
                    "model_name": row.model_name,
                    "description": row.description,
                }
                for row in await self.repository.tools()
                if row.server_id in profiles
            ],
            "variables": [
                item.model_dump()
                for item in (*VARIABLES, *(row.definition() for row in custom_vars))
            ],
        }

    async def save_server(
        self, user: AdminSessionUser, server_id: str, value: McpServerInput
    ) -> dict[str, Any]:
        self.require_super(user)

        def build_credentials(existing_ciphertext: str) -> tuple[str, bool]:
            existing_payload = (
                self.remote.cipher.decrypt(existing_ciphertext) if existing_ciphertext else {}
            )
            raw_existing_headers = existing_payload.get("headers")
            existing_headers = (
                {
                    k: v
                    for k, v in raw_existing_headers.items()
                    if isinstance(k, str) and isinstance(v, str)
                }
                if isinstance(raw_existing_headers, dict)
                else {}
            )
            existing_by_lower = {k.lower(): v for k, v in existing_headers.items()}
            new_static_headers: dict[str, str] = {}
            for item in value.headers:
                if item.source != "static":
                    continue
                provided = item.value.get_secret_value() if item.value is not None else ""
                if provided:
                    new_static_headers[item.name] = provided
                else:
                    preserved = existing_by_lower.get(item.name.lower())
                    if not preserved:
                        raise ApplicationError(
                            ApplicationErrorKind.INVALID_INPUT,
                            f"请填写请求头 {item.name} 的固定值。",
                        )
                    new_static_headers[item.name] = preserved
            new_payload: dict[str, Any] = {}
            if new_static_headers:
                new_payload["headers"] = new_static_headers
            if new_payload == existing_payload:
                return existing_ciphertext, False
            return (self.remote.cipher.encrypt(new_payload) if new_payload else ""), True

        row = await self.repository.save_server(
            server_id, value, build_credentials=build_credentials
        )
        await self._audit(user, "mcp.server.save", row.id)
        return row.model_dump()

    async def save_tool(
        self, user: AdminSessionUser, tool_id: str, value: McpToolUpdate
    ) -> dict[str, Any]:
        self.require_super(user)
        row = await self.repository.save_tool(tool_id, value)
        await self._audit(user, "mcp.tool.save", row.id)
        server = await self.repository.get_server(row.server_id)
        config_error = row.configuration_error(server.profile)
        return {
            **row.model_dump(),
            "description": row.description,
            "model_name": row.model_name,
            "input_schema": row.base_input_schema(server.profile),
            "model_input_schema": (
                row.effective_input_schema(server.profile)
                if server.profile != "business_data" and not config_error
                else None
            ),
            "configuration_error": config_error,
        }

    async def save_variables(
        self, user: AdminSessionUser, server_id: str, value: McpServerVariablesUpdate
    ) -> dict[str, Any]:
        self.require_super(user)
        row = await self.repository.save_variables(server_id, value)
        await self._audit(user, "mcp.variables.save", row.id)
        return row.model_dump()

    async def refresh(
        self, server_id: str, *, discovery_timeout_seconds: float | None = None
    ) -> None:
        expected = await self.repository.get_server(server_id)
        if expected.status != "active":
            raise ApplicationError(ApplicationErrorKind.INVALID_INPUT, "请先启用 MCP 服务。")
        try:
            async with asyncio.timeout(discovery_timeout_seconds):
                definitions = await self.remote.discover(expected)
            await self.repository.publish(expected, definitions)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logger.warning(
                "MCP tool discovery failed: server_id=%s profile=%s error_type=%s detail=%s",
                server_id,
                expected.profile,
                type(exc).__name__,
                _safe_discovery_detail(exc),
            )
            await self.repository.discovery_failed(expected)
            raise ApplicationError(
                ApplicationErrorKind.UNAVAILABLE, "工具同步失败，请检查服务连接和鉴权。"
            ) from exc

    async def sync_server(self, user: AdminSessionUser, server_id: str) -> dict[str, Any]:
        self.require_super(user)
        await self.refresh(server_id)
        await self._audit(user, "mcp.server.sync", server_id)
        return await self.page(user)

    async def delete_server(self, user: AdminSessionUser, server_id: str, version: int) -> None:
        self.require_super(user)
        await self.repository.remove(server_id, version)
        await self._audit(user, "mcp.server.delete", server_id)

    async def _audit(self, user: AdminSessionUser, action: str, target_id: str) -> None:
        if self.audit is None:
            return
        await self.audit.write(
            actor=AdminAuditActor(
                admin_user_id=user.user.id,
                is_super=user.is_super,
            ),
            action=action,
            target_resource_type="mcp_server",
            target_resource_id=target_id,
        )


class McpBackgroundScanner:
    """Periodic MCP catalog refresher driven dynamically by PlatformGlobalConfig."""

    def __init__(
        self,
        service: McpCatalogService,
        *,
        config_loader: Any,
        default_interval_seconds: float = 60.0,
        default_max_concurrency: int = 4,
    ) -> None:
        self._service = service
        self._config_loader = config_loader
        self._default_interval_seconds = max(5.0, float(default_interval_seconds))
        self._default_max_concurrency = max(1, int(default_max_concurrency))
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        if self._task is not None:
            return
        self._task = asyncio.create_task(self._loop(), name="zhizhi-mcp-background-scanner")

    async def stop(self) -> None:
        task = self._task
        self._task = None
        if task is not None:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass

    async def scan_once(self) -> int:
        interval_seconds, max_concurrency = await self._load_limits()
        del interval_seconds
        due_ids = await self._service.repository.due_server_ids()
        if not due_ids:
            return 0
        semaphore = asyncio.Semaphore(max_concurrency)

        async def _refresh_one(server_id: str) -> None:
            async with semaphore:
                try:
                    await self._service.refresh(server_id)
                except asyncio.CancelledError:
                    raise
                except Exception:  # noqa: BLE001
                    pass

        await asyncio.gather(*(_refresh_one(server_id) for server_id in due_ids))
        return len(due_ids)

    async def _load_limits(self) -> tuple[float, int]:
        try:
            cfg = await self._config_loader()
            sync = getattr(cfg, "sync_scheduler", cfg)
            return (
                max(5.0, float(sync.mcp_scan_interval_seconds)),
                max(1, int(sync.mcp_max_concurrency)),
            )
        except Exception:  # noqa: BLE001
            return self._default_interval_seconds, self._default_max_concurrency

    async def _loop(self) -> None:
        while True:
            interval, _ = await self._load_limits()
            await asyncio.sleep(interval)
            try:
                await self.scan_once()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "MCP background scan failed error_type=%s",
                    type(exc).__name__,
                )
