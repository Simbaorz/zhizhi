"""Immutable agent/prompt snapshots with periodic background refresh."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import math
import random
from collections.abc import Awaitable, Callable, Collection, Mapping
from contextlib import suppress
from types import MappingProxyType

from pydantic import JsonValue

from gewu_core import ApplicationError, ApplicationErrorKind
from zhizhi_platform.agents.domain import AgentDefinition, ManagedAgentRecord
from zhizhi_platform.prompt_management.domain import Fragment, SystemPromptDefinition
from zhizhi_platform.prompt_management.repository import PromptLibrary

logger = logging.getLogger(__name__)

DEFAULT_AGENT_SNAPSHOT_REFRESH_INTERVAL_SECONDS = 300.0
DEFAULT_AGENT_SNAPSHOT_REFRESH_TIMEOUT_SECONDS = 30.0
DEFAULT_AGENT_SNAPSHOT_REFRESH_JITTER_RATIO = 0.05


def _owner_covers_scope(
    record: ManagedAgentRecord,
    *,
    organization_unit_ids: Collection[str] = (),
) -> bool:
    if record.owner_scope_type == "tenant":
        return True
    return bool(record.owner_organization_unit_id) and (
        record.owner_organization_unit_id in organization_unit_ids
    )


class AgentSnapshot:
    """Immutable snapshot of prompts, custom variables, and configured MainAgents."""

    def __init__(
        self,
        library: PromptLibrary,
        records: tuple[ManagedAgentRecord, ...],
        *,
        validate: bool = True,
        custom_variables: Mapping[str, JsonValue] | None = None,
    ) -> None:
        self.prompts: Mapping[str, SystemPromptDefinition] = MappingProxyType(
            {p.id: p for p in library.prompts}
        )
        self.fragments: Mapping[str, Fragment] = MappingProxyType(
            {f.id: f for f in library.fragments}
        )
        self.custom_variables = MappingProxyType(dict(custom_variables or {}))
        self.records = records
        self._by_id: Mapping[str, ManagedAgentRecord] = MappingProxyType(
            {record.id: record for record in records}
        )
        self._by_tenant_key: Mapping[tuple[str, str], ManagedAgentRecord] = MappingProxyType(
            {(record.tenant_id, record.agent_key): record for record in records}
        )
        payload = {
            "library": library.model_dump(mode="json"),
            "custom_variables": dict(self.custom_variables),
            "agents": [record.model_dump(mode="json") for record in records],
        }
        self.version = hashlib.sha256(
            json.dumps(payload, sort_keys=True, ensure_ascii=False).encode()
        ).hexdigest()[:16]
        errors: dict[str, str] = {}
        for record in records:
            if record.status != "active":
                continue
            for agent in record.enabled_definitions():
                prompt = self.prompts.get(agent.prompt_id)
                if prompt is None or prompt.status != "active":
                    errors[record.id] = f"智能体 {agent.name} 引用的系统提示词不存在或已停用。"
                    break
                for item in (*prompt.static_items, *prompt.dynamic_items):
                    if item.fragment_id and (
                        item.fragment_id not in self.fragments
                        or self.fragments[item.fragment_id].status != "active"
                    ):
                        errors[record.id] = (
                            f"智能体 {agent.name} 引用的提示词包含不存在或已停用的片段。"
                        )
                        break
                if record.id in errors:
                    break
        self._errors = MappingProxyType(errors)
        if validate and errors:
            raise ValueError(next(iter(errors.values())))

    def get(self, agent_id: str) -> ManagedAgentRecord | None:
        return self._by_id.get(agent_id)

    def get_by_key(self, tenant_id: str, agent_key: str) -> ManagedAgentRecord | None:
        return self._by_tenant_key.get((tenant_id, agent_key))

    def list_authorized(
        self,
        tenant_id: str,
        allowed_agent_ids: Collection[str],
        *,
        organization_unit_ids: Collection[str] = (),
    ) -> tuple[ManagedAgentRecord, ...]:
        allowed = set(allowed_agent_ids)
        org_ids = frozenset(organization_unit_ids)
        return tuple(
            record
            for record in self.records
            if record.tenant_id == tenant_id
            and record.status == "active"
            and record.id in allowed
            and _owner_covers_scope(record, organization_unit_ids=org_ids)
            and record.id not in self._errors
        )

    def resolve(
        self,
        tenant_id: str,
        *,
        allowed_agent_ids: Collection[str],
        organization_unit_ids: Collection[str] = (),
        agent_key: str = "",
        main_agent_id: str = "",
        default_agent_id: str = "",
    ) -> ManagedAgentRecord | None:
        """Resolve one authorized MainAgent; returns None when no agents are configured yet."""
        allowed = set(allowed_agent_ids)
        org_ids = frozenset(organization_unit_ids)

        if main_agent_id:
            bound = self._by_id.get(main_agent_id)
            if (
                bound is None
                or bound.tenant_id != tenant_id
                or bound.status != "active"
                or not _owner_covers_scope(bound, organization_unit_ids=org_ids)
            ):
                raise ApplicationError(
                    ApplicationErrorKind.CONFLICT,
                    "当前会话绑定的主智能体已停用或不存在，请开启新会话。",
                )
            if agent_key and agent_key != bound.agent_key:
                raise ApplicationError(
                    ApplicationErrorKind.CONFLICT,
                    "当前会话已绑定其他主智能体，不能中途切换，请开启新会话。",
                )
            if bound.id not in allowed:
                raise ApplicationError(
                    ApplicationErrorKind.FORBIDDEN,
                    "当前会话绑定的主智能体已取消授权。",
                )
            error = self._errors.get(bound.id)
            if error:
                raise ApplicationError(ApplicationErrorKind.UNAVAILABLE, error)
            return bound

        if agent_key:
            selected = self._by_tenant_key.get((tenant_id, agent_key))
            if (
                selected is None
                or selected.status != "active"
                or selected.id not in allowed
                or not _owner_covers_scope(selected, organization_unit_ids=org_ids)
            ):
                raise ApplicationError(
                    ApplicationErrorKind.FORBIDDEN,
                    "所选智能体不存在、未启用或未获当前组织授权。",
                )
            error = self._errors.get(selected.id)
            if error:
                raise ApplicationError(ApplicationErrorKind.UNAVAILABLE, error)
            return selected

        if default_agent_id:
            selected = self._by_id.get(default_agent_id)
            if (
                selected is not None
                and selected.tenant_id == tenant_id
                and selected.status == "active"
                and selected.id in allowed
                and _owner_covers_scope(selected, organization_unit_ids=org_ids)
            ):
                error = self._errors.get(selected.id)
                if error:
                    raise ApplicationError(ApplicationErrorKind.UNAVAILABLE, error)
                return selected

        authorized = self.list_authorized(
            tenant_id,
            allowed,
            organization_unit_ids=org_ids,
        )
        if authorized:
            return authorized[0]
        return None

    def definition(self, agent: AgentDefinition) -> SystemPromptDefinition:
        return self.prompts[agent.prompt_id]


class AgentSnapshotStore:
    """Hold the latest immutable AgentSnapshot and periodically refresh it in the background."""

    def __init__(
        self,
        initial: AgentSnapshot,
        *,
        loader: Callable[[], Awaitable[AgentSnapshot]] | None = None,
        refresh_interval_seconds: float = DEFAULT_AGENT_SNAPSHOT_REFRESH_INTERVAL_SECONDS,
        interval_provider: Callable[[], Awaitable[float]] | None = None,
        refresh_interval_seconds_provider: Callable[[], float] | None = None,
        refresh_timeout_seconds: float = DEFAULT_AGENT_SNAPSHOT_REFRESH_TIMEOUT_SECONDS,
        jitter_ratio: float = DEFAULT_AGENT_SNAPSHOT_REFRESH_JITTER_RATIO,
    ) -> None:
        if (
            isinstance(refresh_interval_seconds, bool)
            or not math.isfinite(refresh_interval_seconds)
            or refresh_interval_seconds < 0
        ):
            raise ValueError("refresh_interval_seconds must be a non-negative finite number")
        if (
            isinstance(refresh_timeout_seconds, bool)
            or not math.isfinite(refresh_timeout_seconds)
            or refresh_timeout_seconds <= 0
        ):
            raise ValueError("refresh_timeout_seconds must be a positive finite number")
        if (
            isinstance(jitter_ratio, bool)
            or not math.isfinite(jitter_ratio)
            or jitter_ratio < 0
            or jitter_ratio >= 1
        ):
            raise ValueError("jitter_ratio must be in [0, 1)")
        self._current = initial
        self._loader = loader
        self._refresh_interval_seconds = float(refresh_interval_seconds)
        self._interval_provider = interval_provider
        self._refresh_interval_seconds_provider = refresh_interval_seconds_provider
        self._refresh_timeout_seconds = float(refresh_timeout_seconds)
        self._jitter_ratio = float(jitter_ratio)
        self._task: asyncio.Task[None] | None = None
        self._refresh_lock = asyncio.Lock()

    @property
    def current(self) -> AgentSnapshot:
        return self._current

    @property
    def refresh_interval_seconds(self) -> float:
        if self._refresh_interval_seconds_provider is not None:
            return max(0.0, float(self._refresh_interval_seconds_provider()))
        return self._refresh_interval_seconds

    @property
    def running(self) -> bool:
        return self._task is not None and not self._task.done()

    async def start(self) -> None:
        if self._task is not None or self._loader is None:
            return
        if (
            self._refresh_interval_seconds_provider is None
            and self._interval_provider is None
            and self._refresh_interval_seconds <= 0
        ):
            return
        self._task = asyncio.create_task(self._run(), name="zhizhi-agent-snapshot-refresh")

    async def stop(self) -> None:
        task = self._task
        self._task = None
        if task is not None:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task

    async def refresh_once(self) -> bool:
        """Reload snapshot from loader; swap atomically only when content version changes."""
        if self._loader is None:
            return False
        async with self._refresh_lock:
            try:
                async with asyncio.timeout(self._refresh_timeout_seconds):
                    updated = await self._loader()
            except asyncio.CancelledError:
                raise
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Agent snapshot refresh failed; keeping previous version=%s error_type=%s",
                    self._current.version,
                    type(exc).__name__,
                )
                return False
            previous = self._current
            if updated.version == previous.version:
                return False
            self._current = updated
            logger.info(
                "Agent snapshot refreshed old_version=%s new_version=%s agents=%d",
                previous.version,
                updated.version,
                len(updated.records),
            )
            return True

    async def _resolve_interval_seconds(self) -> float:
        if self._refresh_interval_seconds_provider is not None:
            return self.refresh_interval_seconds
        if self._interval_provider is None:
            return self._refresh_interval_seconds
        try:
            dynamic = float(await self._interval_provider())
            if math.isfinite(dynamic) and dynamic >= 0:
                self._refresh_interval_seconds = dynamic
        except Exception as exc:  # noqa: BLE001
            logger.debug(
                "Unable to load dynamic agent snapshot interval error_type=%s",
                type(exc).__name__,
            )
        return self._refresh_interval_seconds

    def _next_delay_seconds(self, base_interval: float | None = None) -> float:
        interval = self.refresh_interval_seconds if base_interval is None else base_interval
        if interval <= 0:
            return 60.0
        if self._jitter_ratio <= 0:
            return interval
        spread = interval * self._jitter_ratio
        return max(0.0, interval + random.uniform(-spread, spread))

    async def _run(self) -> None:
        while True:
            interval = await self._resolve_interval_seconds()
            await asyncio.sleep(self._next_delay_seconds(interval))
            if await self._resolve_interval_seconds() > 0:
                await self.refresh_once()


type AgentSnapshotSource = AgentSnapshot | AgentSnapshotStore


def current_agent_snapshot(source: AgentSnapshotSource | None) -> AgentSnapshot | None:
    if isinstance(source, AgentSnapshotStore):
        return source.current
    return source
