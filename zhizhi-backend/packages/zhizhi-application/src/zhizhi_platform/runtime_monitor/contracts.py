"""Pydantic V2 data contracts for multi-instance runtime monitoring."""

from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

ServiceRole = Literal["web-api", "admin-api", "data-mcp", "worker"]

SERVICE_ROLES: tuple[ServiceRole, ...] = (
    "web-api",
    "admin-api",
    "data-mcp",
    "worker",
)

SERVICE_ROLE_LABELS: dict[ServiceRole, str] = {
    "web-api": "对话工作台 API",
    "admin-api": "管理后台 API",
    "data-mcp": "业务数据 MCP",
    "worker": "后台任务 Worker",
}

SERVICE_ROLE_DESCRIPTIONS: dict[ServiceRole, str] = {
    "web-api": "承载用户对话编排、模型流式调用、快照热更新与工具执行",
    "admin-api": "承载控制台管理接口、资源授权、MCP 同步与租户配置",
    "data-mcp": "承载只读业务 SQL 校验与受控业务数据库连接池调度",
    "worker": "承载场景 Git 同步、附件清理等后台异步任务",
}

HEARTBEAT_INTERVAL_SECONDS = 5.0
ONLINE_THRESHOLD_SECONDS = 20.0
STALE_CLEANUP_SECONDS = 300.0

_LEGACY_ROLE_ALIASES: dict[str, ServiceRole] = {
    "web-api": "web-api",
    "zhizhi-web-api": "web-api",
    "admin-api": "admin-api",
    "zhizhi-admin-api": "admin-api",
    "data-mcp": "data-mcp",
    "zhizhi-data-mcp": "data-mcp",
    "worker": "worker",
    "zhizhi-worker": "worker",
}


def normalize_service_role(service_name: str) -> ServiceRole:
    """Map service or legacy process names into one canonical ServiceRole."""
    normalized = service_name.strip().lower()
    role = _LEGACY_ROLE_ALIASES.get(normalized)
    if role is None:
        raise ValueError(f"Unknown runtime monitor service role: {service_name!r}")
    return role


class ProcessMetrics(BaseModel):
    model_config = ConfigDict(frozen=True)

    rss_bytes: int = Field(default=0, ge=0)
    uptime_seconds: float = Field(default=0.0, ge=0.0)
    open_fds: int | None = None


class EventLoopMetrics(BaseModel):
    model_config = ConfigDict(frozen=True)

    running: bool = False
    current_ms: float = Field(default=0.0, ge=0.0)
    max_ms: float = Field(default=0.0, ge=0.0)
    sample_count: int = Field(default=0, ge=0)


class DbPoolMetrics(BaseModel):
    model_config = ConfigDict(frozen=True)

    pool_type: str = "unknown"
    checked_out: int = Field(default=0, ge=0)
    checked_in: int = Field(default=0, ge=0)
    overflow: int = Field(default=0, ge=0)
    capacity: int = Field(default=0, ge=0)

    @field_validator("overflow", mode="before")
    @classmethod
    def clamp_negative_overflow(cls, value: object) -> object:
        if isinstance(value, int) and not isinstance(value, bool) and value < 0:
            return 0
        return value


class LaneMetrics(BaseModel):
    model_config = ConfigDict(frozen=True)

    running: int = Field(default=0, ge=0)
    capacity: int = Field(default=0, ge=0)
    queued: int = Field(default=0, ge=0)
    queue_capacity: int = Field(default=0, ge=0)
    rejected_total: int = Field(default=0, ge=0)
    admission_timeout_total: int = Field(default=0, ge=0)
    failed_total: int = Field(default=0, ge=0)
    oldest_running_seconds: float = Field(default=0.0, ge=0.0)
    max_execution_seconds: float = Field(default=0.0, ge=0.0)
    saturated_seconds: float = Field(default=0.0, ge=0.0)


class LoggingQueueMetrics(BaseModel):
    model_config = ConfigDict(frozen=True)

    queued: int = Field(default=0, ge=0)
    capacity: int = Field(default=0, ge=0)
    dropped_total: int = Field(default=0, ge=0)
    listener_alive: bool = False


class AdmissionMetrics(BaseModel):
    model_config = ConfigDict(frozen=True)

    active: int = Field(default=0, ge=0)
    capacity: int = Field(default=0, ge=0)
    queued: int = Field(default=0, ge=0)
    queue_capacity: int = Field(default=0, ge=0)
    admitted_total: int = Field(default=0, ge=0)
    rejected_total: int = Field(default=0, ge=0)


class ByteBudgetMetrics(BaseModel):
    model_config = ConfigDict(frozen=True)

    used_bytes: int = Field(default=0, ge=0)
    capacity_bytes: int = Field(default=0, ge=0)


class OutboundHttpPoolMetrics(BaseModel):
    model_config = ConfigDict(frozen=True)

    active: int = Field(default=0, ge=0)
    idle: int = Field(default=0, ge=0)
    queued: int = Field(default=0, ge=0)
    capacity: int = Field(default=0, ge=0)
    keepalive_capacity: int = Field(default=0, ge=0)


class DataMcpPoolItem(BaseModel):
    model_config = ConfigDict(frozen=True)

    source_id: str
    revision: int = Field(default=1, ge=1)
    capacity: int = Field(default=0, ge=0)
    active: int = Field(default=0, ge=0)
    draining: bool = False


class DataMcpMetrics(BaseModel):
    model_config = ConfigDict(frozen=True)

    active_pools: int = Field(default=0, ge=0)
    max_active_pools: int = Field(default=0, ge=0)
    used_pool_capacity: int = Field(default=0, ge=0)
    max_pool_capacity: int = Field(default=0, ge=0)
    active_queries: int = Field(default=0, ge=0)
    pools: list[DataMcpPoolItem] = Field(default_factory=list)


class ScheduledJobMetrics(BaseModel):
    model_config = ConfigDict(frozen=True)

    job_id: str
    task_name: str = ""
    interval_seconds: float | None = None
    last_run_at: datetime | None = None
    last_status: Literal["idle", "running", "ok", "error"] = "idle"
    run_count: int = Field(default=0, ge=0)
    failure_count: int = Field(default=0, ge=0)


class WorkerMetrics(BaseModel):
    model_config = ConfigDict(frozen=True)

    consumer_instances: int = Field(default=1, ge=0)
    connected_consumers: int = Field(default=1, ge=0)
    active_tasks: int = Field(default=0, ge=0)
    handled_total: int = Field(default=0, ge=0)
    failed_total: int = Field(default=0, ge=0)
    dead_letter_total: int = Field(default=0, ge=0)
    scheduled_jobs: list[ScheduledJobMetrics] = Field(default_factory=list)


class RuntimeInstanceMetrics(BaseModel):
    model_config = ConfigDict(frozen=True)

    process: ProcessMetrics = Field(default_factory=ProcessMetrics)
    event_loop: EventLoopMetrics | None = None
    db_pool: DbPoolMetrics | None = None
    blocking_lanes: dict[str, LaneMetrics] = Field(default_factory=dict)
    logging_queue: LoggingQueueMetrics | None = None
    agent_turns: AdmissionMetrics | None = None
    memory_budgets: dict[str, ByteBudgetMetrics] = Field(default_factory=dict)
    http_io: dict[str, AdmissionMetrics] = Field(default_factory=dict)
    outbound_http_pools: dict[str, OutboundHttpPoolMetrics] = Field(default_factory=dict)
    data_mcp: DataMcpMetrics | None = None
    worker: WorkerMetrics | None = None
    agent_snapshot_version: str = ""


class RuntimeInstanceView(BaseModel):
    """Instance view returned to Admin UI with server-computed online status."""

    model_config = ConfigDict(frozen=True)

    instance_id: str
    service_role: ServiceRole
    hostname: str
    pid: int
    status: Literal["online", "offline"]
    ready: bool
    readiness_reasons: list[str] = Field(default_factory=list)
    age_seconds: float = Field(ge=0.0)
    started_at: datetime
    reported_at: datetime
    agent_snapshot_version: str = ""
    metrics: RuntimeInstanceMetrics


class AggregatedRoleMetrics(BaseModel):
    """Merged live metrics across all online instances of one service role."""

    model_config = ConfigDict(frozen=True)

    total_rss_bytes: int = Field(default=0, ge=0)
    max_event_loop_current_ms: float | None = None
    max_event_loop_max_ms: float | None = None
    db_pool: DbPoolMetrics | None = None
    blocking_lanes: dict[str, LaneMetrics] = Field(default_factory=dict)
    logging_queue: LoggingQueueMetrics | None = None
    agent_turns: AdmissionMetrics | None = None
    memory_budgets: dict[str, ByteBudgetMetrics] = Field(default_factory=dict)
    http_io: dict[str, AdmissionMetrics] = Field(default_factory=dict)
    outbound_http_pools: dict[str, OutboundHttpPoolMetrics] = Field(default_factory=dict)
    data_mcp: DataMcpMetrics | None = None
    worker: WorkerMetrics | None = None
    snapshot_versions: list[str] = Field(default_factory=list)


class ServiceRoleSummary(BaseModel):
    model_config = ConfigDict(frozen=True)

    role: ServiceRole
    label: str
    description: str = ""
    online_instances: int = Field(default=0, ge=0)
    ready_instances: int = Field(default=0, ge=0)
    offline_instances: int = Field(default=0, ge=0)
    degraded_instances: int = Field(default=0, ge=0)
    aggregated: AggregatedRoleMetrics = Field(default_factory=AggregatedRoleMetrics)
    instances: list[RuntimeInstanceView] = Field(default_factory=list)


class RuntimeMonitorSummary(BaseModel):
    model_config = ConfigDict(frozen=True)

    total_instances: int = Field(default=0, ge=0)
    online_instances: int = Field(default=0, ge=0)
    ready_instances: int = Field(default=0, ge=0)
    offline_instances: int = Field(default=0, ge=0)
    degraded_instances: int = Field(default=0, ge=0)
    total_rss_bytes: int = Field(default=0, ge=0)
    total_active_turns: int = Field(default=0, ge=0)
    total_queued_turns: int = Field(default=0, ge=0)


class RuntimeMonitorOverview(BaseModel):
    model_config = ConfigDict(frozen=True)

    generated_at: datetime
    heartbeat_interval_seconds: int = int(HEARTBEAT_INTERVAL_SECONDS)
    online_threshold_seconds: int = int(ONLINE_THRESHOLD_SECONDS)
    summary: RuntimeMonitorSummary
    services: list[ServiceRoleSummary]
