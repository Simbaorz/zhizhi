"""Section-based global platform configuration shared by Web API, Admin API, and Workers."""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable, Callable
from datetime import datetime
from typing import Any, Literal, cast

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    ValidationError,
    field_validator,
    model_validator,
)
from sqlalchemy import JSON, Integer, String, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from gewu_agent_runtime.compaction import (
    DEFAULT_MICRO_COMPACT_EXCLUDED_TOOL_NAMES,
    DEFAULT_SUMMARY_MAX_CHARS,
    CompactionPolicy,
    MicroCompactPolicy,
)
from gewu_core import ApplicationError, ApplicationErrorKind
from gewu_core.database import TimezoneAwareDateTime, db_now
from zhizhi_platform.database import ZhizhiBase

logger = logging.getLogger(__name__)

PlatformConfigSection = Literal[
    "context_compaction",
    "conversation_runtime",
    "sync_scheduler",
    "media_workspace",
    "security",
]

DEFAULT_PLATFORM_CONFIG_CACHE_TTL_SECONDS = 60.0
DEFAULT_EXCLUDED_TOOL_NAMES: tuple[str, ...] = tuple(
    sorted(DEFAULT_MICRO_COMPACT_EXCLUDED_TOOL_NAMES)
)


def _normalize_tool_names(value: object) -> tuple[str, ...]:
    if value is None:
        return ()
    if isinstance(value, (list, tuple, set, frozenset)):
        seen: list[str] = []
        for item in value:
            if not isinstance(item, str):
                raise ValueError("工具名称必须为字符串。")
            cleaned = item.strip()
            if not cleaned:
                continue
            if len(cleaned) > 128:
                raise ValueError("工具名称长度不能超过 128 个字符。")
            if cleaned not in seen:
                seen.append(cleaned)
        return tuple(seen)
    raise ValueError("工具名称列表格式不正确。")


class ContextCompactionConfig(BaseModel):
    """Full Compact and Micro Compact rules shared across all workbench turns."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    full_compaction_enabled: StrictBool = True
    full_compaction_wall_time_seconds: StrictInt = Field(default=180, ge=30, le=900)
    full_compaction_summary_max_chars: StrictInt = Field(
        default=DEFAULT_SUMMARY_MAX_CHARS, ge=300, le=8000
    )
    full_compaction_trigger_percent: StrictInt = Field(default=75, ge=1, le=99)
    full_compaction_target_percent: StrictInt = Field(default=50, ge=1, le=98)
    full_compaction_hard_limit_percent: StrictInt = Field(default=90, ge=1, le=100)
    full_compaction_max_output_tokens: StrictInt = Field(default=4096, ge=512, le=16384)
    micro_compact_keep_recent_tool_results: StrictInt = Field(default=5, ge=0, le=50)
    micro_compact_tool_mode: Literal["all", "selected"] = "all"
    micro_compact_tool_names: tuple[str, ...] = ()
    micro_compact_excluded_tool_names: tuple[str, ...] = DEFAULT_EXCLUDED_TOOL_NAMES

    @field_validator("micro_compact_tool_names", "micro_compact_excluded_tool_names", mode="before")
    @classmethod
    def normalize_tool_name_tuples(cls, value: object) -> tuple[str, ...]:
        return _normalize_tool_names(value)

    @model_validator(mode="after")
    def validate_thresholds(self) -> ContextCompactionConfig:
        if self.full_compaction_target_percent >= self.full_compaction_trigger_percent:
            raise ValueError("压缩目标占比必须小于触发压缩阈值。")
        if self.full_compaction_trigger_percent > self.full_compaction_hard_limit_percent:
            raise ValueError("触发压缩阈值不能大于上下文硬上限占比。")
        return self

    def to_micro_compact_policy(self) -> MicroCompactPolicy:
        return MicroCompactPolicy(
            keep_recent_tool_results=self.micro_compact_keep_recent_tool_results,
            tool_mode=self.micro_compact_tool_mode,
            tool_names=frozenset(self.micro_compact_tool_names),
            excluded_tool_names=frozenset(self.micro_compact_excluded_tool_names),
        )

    def to_compaction_policy(self) -> CompactionPolicy:
        return CompactionPolicy(
            enabled=self.full_compaction_enabled,
            trigger_percent=self.full_compaction_trigger_percent,
            target_percent=self.full_compaction_target_percent,
            hard_limit_percent=self.full_compaction_hard_limit_percent,
            wall_time_seconds=float(self.full_compaction_wall_time_seconds),
            summary_max_chars=self.full_compaction_summary_max_chars,
            micro_compact=self.to_micro_compact_policy(),
        )


class ConversationRuntimeConfig(BaseModel):
    """SSE stream keepalive, ask timeout, lease TTL, cache TTL, and business data limit."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    sse_heartbeat_interval_seconds: StrictInt = Field(default=15, ge=5, le=300)
    ask_user_timeout_seconds: StrictInt = Field(default=300, ge=30, le=3600)
    run_lease_ttl_seconds: StrictInt = Field(default=300, ge=30, le=3600)
    pending_ask_cleanup_interval_seconds: StrictInt = Field(default=60, ge=60, le=3600)
    state_cache_ttl_seconds: StrictInt = Field(default=24 * 60 * 60, ge=60, le=7 * 24 * 60 * 60)
    snapshot_refresh_interval_seconds: StrictInt = Field(default=300, ge=0, le=24 * 60 * 60)
    business_data_max_tool_result_bytes: StrictInt = Field(
        default=512 * 1024, ge=2048, le=16 * 1024 * 1024
    )


class SyncSchedulerConfig(BaseModel):
    """MCP tool discovery and scene Git synchronization scheduler settings."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    mcp_scan_interval_seconds: StrictInt = Field(default=60, ge=5, le=3600)
    mcp_max_concurrency: StrictInt = Field(default=4, ge=1, le=16)
    mcp_validate_output_schema: StrictBool = False
    scene_git_dispatch_interval_seconds: StrictInt = Field(default=60, ge=10, le=3600)
    scene_git_command_timeout_seconds: StrictInt = Field(default=120, ge=10, le=1800)


class MediaWorkspaceConfig(BaseModel):
    """Chat attachment limits, cleanup cadence, and workspace size limits."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    max_image_bytes: StrictInt = Field(default=5 * 1024 * 1024, ge=1024, le=50 * 1024 * 1024)
    max_images_per_message: StrictInt = Field(default=4, ge=1, le=20)
    pending_attachment_ttl_hours: StrictInt = Field(default=24, ge=1, le=720)
    media_cleanup_interval_seconds: StrictInt = Field(default=3600, ge=60, le=24 * 60 * 60)
    workspace_max_file_bytes: StrictInt = Field(default=5 * 1024 * 1024, ge=1024, le=100 * 1024 * 1024)
    workspace_max_skill_package_bytes: StrictInt = Field(
        default=50 * 1024 * 1024, ge=1024 * 1024, le=500 * 1024 * 1024
    )
    workspace_max_scene_package_bytes: StrictInt = Field(
        default=500 * 1024 * 1024, ge=1024 * 1024, le=2 * 1024 * 1024 * 1024
    )
    workspace_max_listing_entries: StrictInt = Field(default=1000, ge=10, le=20000)


class SecurityConfig(BaseModel):
    """Admin API login throttle and lockout security policy."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    login_throttle_enabled: StrictBool = True
    login_throttle_max_failures: StrictInt = Field(default=5, ge=1, le=50)
    login_throttle_window_seconds: StrictInt = Field(default=300, ge=30, le=24 * 60 * 60)
    login_throttle_lockout_seconds: StrictInt = Field(default=900, ge=30, le=24 * 60 * 60)


SECTION_MODELS: dict[PlatformConfigSection, type[BaseModel]] = {
    "context_compaction": ContextCompactionConfig,
    "conversation_runtime": ConversationRuntimeConfig,
    "sync_scheduler": SyncSchedulerConfig,
    "media_workspace": MediaWorkspaceConfig,
    "security": SecurityConfig,
}


class PlatformConfigSectionState(BaseModel):
    """Versioned snapshot of one platform configuration section."""

    model_config = ConfigDict(frozen=True)

    section: PlatformConfigSection
    config: dict[str, Any]
    version: int = Field(default=0, ge=0)
    update_time: datetime | None = None


class PlatformConfigSectionUpdate(BaseModel):
    """Optimistically locked update payload for one platform configuration section."""

    model_config = ConfigDict(extra="forbid")

    config: dict[str, Any]
    version: int = Field(ge=0)


def _default_versions() -> dict[PlatformConfigSection, int]:
    return {
        "context_compaction": 0,
        "conversation_runtime": 0,
        "sync_scheduler": 0,
        "media_workspace": 0,
        "security": 0,
    }


def _default_update_times() -> dict[PlatformConfigSection, datetime | None]:
    return {
        "context_compaction": None,
        "conversation_runtime": None,
        "sync_scheduler": None,
        "media_workspace": None,
        "security": None,
    }


class PlatformConfigSnapshot(BaseModel):
    """Complete typed view of all platform configuration sections."""

    model_config = ConfigDict(frozen=True)

    context_compaction: ContextCompactionConfig = Field(default_factory=ContextCompactionConfig)
    conversation_runtime: ConversationRuntimeConfig = Field(
        default_factory=ConversationRuntimeConfig
    )
    sync_scheduler: SyncSchedulerConfig = Field(default_factory=SyncSchedulerConfig)
    media_workspace: MediaWorkspaceConfig = Field(default_factory=MediaWorkspaceConfig)
    security: SecurityConfig = Field(default_factory=SecurityConfig)
    versions: dict[PlatformConfigSection, int] = Field(default_factory=_default_versions)
    update_times: dict[PlatformConfigSection, datetime | None] = Field(
        default_factory=_default_update_times
    )

    def section_state(self, section: PlatformConfigSection) -> PlatformConfigSectionState:
        model = cast(BaseModel, getattr(self, section))
        return PlatformConfigSectionState(
            section=section,
            config=model.model_dump(mode="json"),
            version=self.versions[section],
            update_time=self.update_times[section],
        )

    def sections_response(self) -> dict[PlatformConfigSection, PlatformConfigSectionState]:
        return {section: self.section_state(section) for section in SECTION_MODELS}


class PlatformConfigModel(ZhizhiBase):
    __tablename__ = "zhizhi_platform_config"

    section: Mapped[str] = mapped_column(String(64), primary_key=True)
    config: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False, default=dict)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    updated_by_admin_user_id: Mapped[str] = mapped_column(String(64), nullable=False, default="")
    update_time: Mapped[datetime] = mapped_column(TimezoneAwareDateTime(), default=db_now)


def validate_section_config(section: PlatformConfigSection, payload: dict[str, Any]) -> BaseModel:
    model_cls = SECTION_MODELS[section]
    return model_cls.model_validate(payload)


def clamp_platform_int(value: object, *, minimum: int, maximum: int, default: int) -> int:
    """Safely convert and clamp a process setting value into a valid platform config range."""

    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return default
    numeric = int(value)
    return max(minimum, min(maximum, numeric))


class PlatformConfigRepository:
    def __init__(self, sessions: Callable[[], AsyncSession]) -> None:
        self.sessions = sessions

    async def load(
        self,
        *,
        fallback: PlatformConfigSnapshot | None = None,
    ) -> PlatformConfigSnapshot:
        async with self.sessions() as session:
            rows = (await session.execute(select(PlatformConfigModel))).scalars().all()
        by_section = {row.section: row for row in rows}
        parsed: dict[str, Any] = {}
        versions: dict[PlatformConfigSection, int] = {}
        update_times: dict[PlatformConfigSection, datetime | None] = {}
        for section, model_cls in SECTION_MODELS.items():
            default_section = (
                getattr(fallback, section) if fallback is not None else model_cls()
            )
            row = by_section.get(section)
            if row is None:
                parsed[section] = default_section
                versions[section] = 0
                update_times[section] = None
                continue
            raw = row.config if isinstance(row.config, dict) else {}
            merged_raw = {**default_section.model_dump(mode="json"), **raw}
            try:
                parsed[section] = model_cls.model_validate(merged_raw)
            except ValidationError:
                filtered = {
                    k: v for k, v in merged_raw.items() if k in model_cls.model_fields
                }
                try:
                    parsed[section] = model_cls.model_validate(filtered)
                    logger.warning(
                        "Platform config section contained unknown fields; ignored extras "
                        "section=%s version=%s",
                        section,
                        row.version,
                    )
                except ValidationError as exc:
                    logger.warning(
                        "Platform config section validation failed; falling back to defaults "
                        "section=%s version=%s error_count=%d",
                        section,
                        row.version,
                        len(exc.errors()),
                    )
                    parsed[section] = default_section
            versions[section] = row.version
            update_times[section] = row.update_time
        return PlatformConfigSnapshot(
            **parsed,
            versions=versions,
            update_times=update_times,
        )

    async def save_section(
        self,
        section: PlatformConfigSection,
        value: PlatformConfigSectionUpdate,
        admin_id: str,
    ) -> PlatformConfigSectionState:
        validated = validate_section_config(section, value.config)
        serialized = validated.model_dump(mode="json")
        try:
            async with self.sessions() as session, session.begin():
                row = await session.get(PlatformConfigModel, section, with_for_update=True)
                if (row is None and value.version != 0) or (
                    row is not None and row.version != value.version
                ):
                    raise ApplicationError(
                        ApplicationErrorKind.CONFLICT, "全局配置已变更，请刷新后重试。"
                    )
                if row is None:
                    row = PlatformConfigModel(section=section, config=serialized, version=0)
                    session.add(row)
                else:
                    row.config = serialized
                row.version += 1
                row.updated_by_admin_user_id = admin_id
                row.update_time = db_now()
                await session.flush()
                return PlatformConfigSectionState(
                    section=section,
                    config=serialized,
                    version=row.version,
                    update_time=row.update_time,
                )
        except IntegrityError as exc:
            raise ApplicationError(
                ApplicationErrorKind.CONFLICT, "全局配置已变更，请刷新后重试。"
            ) from exc


class PlatformConfigProvider:
    """Short-TTL async + sync cache over zhizhi_platform_config for hot-reloaded settings."""

    def __init__(
        self,
        loader: Callable[[], Awaitable[PlatformConfigSnapshot]],
        *,
        initial: PlatformConfigSnapshot | None = None,
        cache_ttl_seconds: float = DEFAULT_PLATFORM_CONFIG_CACHE_TTL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._loader = loader
        self._cache_ttl_seconds = cache_ttl_seconds
        self._clock = clock
        self._lock = asyncio.Lock()
        self._initial: PlatformConfigSnapshot = initial or PlatformConfigSnapshot()
        self._cached: PlatformConfigSnapshot = self._initial
        self._expires_at: float = float("-inf")

    def _merge_unsaved_sections(self, loaded: PlatformConfigSnapshot) -> PlatformConfigSnapshot:
        overrides: dict[str, Any] = {}
        for section in SECTION_MODELS:
            if loaded.versions.get(section, 0) == 0:
                initial_value = getattr(self._initial, section)
                if getattr(loaded, section) != initial_value:
                    overrides[section] = initial_value
        if not overrides:
            return loaded
        return loaded.model_copy(update=overrides)

    def cached(self) -> PlatformConfigSnapshot:
        """Return the latest cached snapshot synchronously without blocking."""
        return self._cached

    async def get(self, *, force_refresh: bool = False) -> PlatformConfigSnapshot:
        if not force_refresh and self._clock() < self._expires_at:
            return self._cached
        async with self._lock:
            if not force_refresh and self._clock() < self._expires_at:
                return self._cached
            try:
                loaded = await self._loader()
                self._cached = self._merge_unsaved_sections(loaded)
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Failed to refresh platform config snapshot; keeping cached values "
                    "exception_type=%s",
                    type(exc).__name__,
                )
            self._expires_at = self._clock() + self._cache_ttl_seconds
            return self._cached
