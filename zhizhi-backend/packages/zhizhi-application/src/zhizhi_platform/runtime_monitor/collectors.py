"""Non-intrusive collectors reading process-local runtime stats without side effects."""

from __future__ import annotations

import os
import resource
import sys
import time
from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncEngine
from sqlalchemy.pool import NullPool, QueuePool, StaticPool

from gewu_core.blocking import BlockingTaskRunnerStats, blocking_task_stats
from gewu_core.concurrency import AsyncAdmissionStats
from gewu_core.database import DatabaseSettings
from gewu_core.file_tasks import file_task_stats
from gewu_core.http.io_capacity import (
    DOWNLOAD_CONTROLLER_STATE,
    UPLOAD_CONTROLLER_STATE,
    DownloadEgressController,
    UploadIngressController,
)
from gewu_core.http.settings import DownloadEgressSettings, UploadIngressSettings
from gewu_core.logging import logging_queue_stats
from gewu_core.runtime_health import EventLoopLagStats
from zhizhi_platform.runtime_monitor.contracts import (
    AdmissionMetrics,
    ByteBudgetMetrics,
    DataMcpMetrics,
    DataMcpPoolItem,
    DbPoolMetrics,
    EventLoopMetrics,
    LaneMetrics,
    LoggingQueueMetrics,
    OutboundHttpPoolMetrics,
    ProcessMetrics,
)


def _current_rss_bytes() -> int:
    statm = Path("/proc/self/statm")
    if statm.exists():
        try:
            parts = statm.read_text(encoding="ascii").split()
            if len(parts) >= 2:
                return max(0, int(parts[1]) * os.sysconf("SC_PAGE_SIZE"))
        except (OSError, ValueError):
            pass
    try:
        rss = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        return max(0, int(rss if sys.platform == "darwin" else rss * 1024))
    except Exception:  # noqa: BLE001
        return 0


def _open_fd_count() -> int | None:
    for fd_dir in (Path("/proc/self/fd"), Path("/dev/fd")):
        if fd_dir.is_dir():
            try:
                return len(os.listdir(fd_dir))
            except OSError:
                continue
    return None


def collect_process_metrics(started_monotonic: float) -> ProcessMetrics:
    return ProcessMetrics(
        rss_bytes=_current_rss_bytes(),
        uptime_seconds=round(max(0.0, time.monotonic() - started_monotonic), 1),
        open_fds=_open_fd_count(),
    )


def collect_event_loop_metrics(stats: EventLoopLagStats | None) -> EventLoopMetrics | None:
    if stats is None:
        return None
    return EventLoopMetrics(
        running=stats.running,
        current_ms=round(stats.current_seconds * 1000.0, 2),
        max_ms=round(stats.max_seconds * 1000.0, 2),
        sample_count=stats.sample_count,
    )


def collect_db_pool_metrics(
    engine: AsyncEngine | None,
    settings: DatabaseSettings | None = None,
) -> DbPoolMetrics | None:
    if engine is None:
        return None
    pool: Any = engine.sync_engine.pool
    if isinstance(pool, QueuePool):
        capacity = (
            settings.pool_size + settings.max_overflow
            if settings is not None
            else pool.size() + max(0, getattr(pool, "_max_overflow", 0))
        )
        return DbPoolMetrics(
            pool_type="queue",
            checked_out=max(0, int(pool.checkedout())),
            checked_in=max(0, int(pool.checkedin())),
            overflow=max(0, int(pool.overflow())),
            capacity=max(0, int(capacity)),
        )
    if isinstance(pool, NullPool):
        return DbPoolMetrics(pool_type="null", checked_out=0, checked_in=0, overflow=0, capacity=0)
    if isinstance(pool, StaticPool):
        return DbPoolMetrics(
            pool_type="static", checked_out=0, checked_in=1, overflow=0, capacity=1
        )
    return DbPoolMetrics(pool_type=type(pool).__name__.lower())


def _lane_metrics(stats: BlockingTaskRunnerStats) -> LaneMetrics:
    return LaneMetrics(
        running=stats.running,
        capacity=stats.capacity,
        queued=stats.queued,
        queue_capacity=stats.queue_capacity,
        rejected_total=stats.rejected_total,
        admission_timeout_total=stats.admission_timeout_total,
        failed_total=stats.failed_total,
        oldest_running_seconds=round(stats.oldest_running_seconds, 3),
        max_execution_seconds=round(stats.max_execution_seconds, 3),
        saturated_seconds=round(stats.saturated_seconds, 3),
    )


def collect_blocking_lanes(*, include_filesystem: bool = True) -> dict[str, LaneMetrics]:
    lanes: dict[str, LaneMetrics] = {}
    for name, stats in blocking_task_stats().items():
        lanes[name] = _lane_metrics(stats)
    if include_filesystem:
        for lane, stats in file_task_stats().items():
            lanes[f"file_{lane.value}"] = _lane_metrics(stats)
    return lanes


def collect_logging_queue_metrics() -> LoggingQueueMetrics | None:
    stats = logging_queue_stats()
    if stats.capacity <= 0:
        return None
    return LoggingQueueMetrics(
        queued=stats.queued,
        capacity=stats.capacity,
        dropped_total=stats.dropped_total,
        listener_alive=stats.listener_alive,
    )


def make_admission_metrics(
    stats: AsyncAdmissionStats,
    *,
    capacity: int,
    queue_capacity: int,
) -> AdmissionMetrics:
    return AdmissionMetrics(
        active=stats.active,
        capacity=capacity,
        queued=stats.queued,
        queue_capacity=queue_capacity,
        admitted_total=stats.admitted_total,
        rejected_total=stats.rejected_total,
    )


def collect_image_budget_metrics(image_payload_manager: Any) -> dict[str, ByteBudgetMetrics]:
    """Read process-local image raw/encoded/provider byte budgets."""
    if image_payload_manager is None:
        return {}
    budgets: dict[str, ByteBudgetMetrics] = {}
    mapping = (
        ("image_raw", "_raw"),
        ("image_encoded", "_encoded"),
        ("image_provider_payload", "_provider_payload"),
    )
    for key, attr in mapping:
        limiter = getattr(image_payload_manager, attr, None)
        if limiter is not None:
            budgets[key] = ByteBudgetMetrics(
                used_bytes=max(0, int(getattr(limiter, "used", 0))),
                capacity_bytes=max(0, int(getattr(limiter, "capacity", 0))),
            )
    return budgets


def collect_mcp_response_budget(remote: Any) -> ByteBudgetMetrics | None:
    if remote is None:
        return None
    budget = getattr(remote, "response_budget", None)
    if budget is None:
        return None
    return ByteBudgetMetrics(
        used_bytes=max(0, int(getattr(budget, "used_bytes", 0))),
        capacity_bytes=max(0, int(getattr(budget, "capacity_bytes", 0))),
    )


async def collect_http_io_metrics(
    app_state: Any,
    *,
    upload_settings: UploadIngressSettings,
    download_settings: DownloadEgressSettings,
) -> tuple[dict[str, AdmissionMetrics], dict[str, ByteBudgetMetrics]]:
    http_io: dict[str, AdmissionMetrics] = {}
    budgets: dict[str, ByteBudgetMetrics] = {}

    upload = getattr(app_state, UPLOAD_CONTROLLER_STATE, None) if app_state is not None else None
    if isinstance(upload, UploadIngressController):
        receive_stats = await upload.receive_limiter.snapshot()
        http_io["upload_ingress"] = make_admission_metrics(
            receive_stats,
            capacity=upload.receive_limiter.max_active,
            queue_capacity=upload.receive_limiter.queue_capacity,
        )
        budgets["upload_buffer"] = ByteBudgetMetrics(
            used_bytes=upload.buffer_limiter.used,
            capacity_bytes=upload.buffer_limiter.capacity,
        )
    else:
        http_io["upload_ingress"] = AdmissionMetrics(
            capacity=upload_settings.max_concurrent_ingress,
            queue_capacity=upload_settings.queue_capacity,
        )
        budgets["upload_buffer"] = ByteBudgetMetrics(
            used_bytes=0,
            capacity_bytes=upload_settings.max_buffered_file_bytes,
        )

    download = (
        getattr(app_state, DOWNLOAD_CONTROLLER_STATE, None) if app_state is not None else None
    )
    if isinstance(download, DownloadEgressController):
        egress_stats = await download.egress_limiter.snapshot()
        open_file_stats = await download.open_file_limiter.snapshot()
        http_io["download_egress"] = make_admission_metrics(
            egress_stats,
            capacity=download.egress_limiter.max_active,
            queue_capacity=download.egress_limiter.queue_capacity,
        )
        http_io["download_open_files"] = make_admission_metrics(
            open_file_stats,
            capacity=download.open_file_limiter.max_active,
            queue_capacity=download.open_file_limiter.queue_capacity,
        )
        budgets["download_media"] = ByteBudgetMetrics(
            used_bytes=download.media_bytes_limiter.used,
            capacity_bytes=download.media_bytes_limiter.capacity,
        )
    else:
        http_io["download_egress"] = AdmissionMetrics(
            capacity=download_settings.max_concurrent_egress,
            queue_capacity=download_settings.queue_capacity,
        )
        http_io["download_open_files"] = AdmissionMetrics(
            capacity=download_settings.max_open_files,
            queue_capacity=download_settings.queue_capacity,
        )
        budgets["download_media"] = ByteBudgetMetrics(
            used_bytes=0,
            capacity_bytes=download_settings.max_media_bytes_in_flight,
        )

    return http_io, budgets


def _inspect_httpcore_pool(pool: Any) -> tuple[int, int, int]:
    if pool is None:
        return 0, 0, 0
    active = 0
    idle = 0
    try:
        connections = tuple(getattr(pool, "connections", None) or ())
    except TypeError:
        connections = ()
    for conn in connections:
        try:
            if conn.is_closed():
                continue
            if conn.is_idle():
                idle += 1
            else:
                active += 1
        except (AttributeError, TypeError):
            continue
    try:
        requests = tuple(getattr(pool, "_requests", None) or ())
        queued = sum(1 for req in requests if req.is_queued())
    except (AttributeError, TypeError):
        queued = 0
    return active, idle, queued


def collect_httpx_pool_metrics(
    client: Any,
    *,
    max_connections: int,
    max_keepalive_connections: int,
) -> OutboundHttpPoolMetrics:
    transports: list[Any] = [getattr(client, "_transport", None)]
    mounts = getattr(client, "_mounts", None)
    if isinstance(mounts, dict):
        transports.extend(mounts.values())
    active = 0
    idle = 0
    queued = 0
    seen_pools: set[int] = set()
    for transport in transports:
        pool = getattr(transport, "_pool", None)
        if pool is None or id(pool) in seen_pools:
            continue
        seen_pools.add(id(pool))
        t_active, t_idle, t_queued = _inspect_httpcore_pool(pool)
        active += t_active
        idle += t_idle
        queued += t_queued
    return OutboundHttpPoolMetrics(
        active=active,
        idle=idle,
        queued=queued,
        capacity=max(0, max_connections),
        keepalive_capacity=max(0, max_keepalive_connections),
    )


def collect_mcp_pool_metrics(
    remote: Any,
    *,
    max_connections: int = 100,
    max_keepalive_connections: int = 20,
) -> OutboundHttpPoolMetrics:
    transports = tuple(getattr(remote, "owned_transports", ()))
    active = 0
    idle = 0
    queued = 0
    for transport in transports:
        t_active, t_idle, t_queued = _inspect_httpcore_pool(getattr(transport, "_pool", None))
        active += t_active
        idle += t_idle
        queued += t_queued
    pool_count = max(1, len(transports))
    return OutboundHttpPoolMetrics(
        active=active,
        idle=idle,
        queued=queued,
        capacity=max(0, max_connections * pool_count),
        keepalive_capacity=max(0, max_keepalive_connections * pool_count),
    )


def collect_data_mcp_metrics(query_service: Any) -> DataMcpMetrics | None:
    if query_service is None:
        return None
    pools_obj = getattr(query_service, "pools", None)
    settings = getattr(query_service, "settings", None)
    if pools_obj is None or settings is None:
        return None
    raw_pools = getattr(pools_obj, "snapshot", lambda: ())()
    items = [
        DataMcpPoolItem(
            source_id=str(item["source_id"]),
            revision=max(1, int(item.get("revision", 1))),
            capacity=max(0, int(item.get("capacity", 0))),
            active=max(0, int(item.get("active", 0))),
            draining=bool(item.get("draining", False)),
        )
        for item in raw_pools
    ]
    queries = getattr(query_service, "_queries", None)
    active_queries = len(queries) if queries is not None else sum(p.active for p in items)
    return DataMcpMetrics(
        active_pools=len(items),
        max_active_pools=max(0, int(getattr(settings, "max_active_pools", 0))),
        used_pool_capacity=sum(p.capacity for p in items),
        max_pool_capacity=max(0, int(getattr(settings, "max_pool_capacity", 0))),
        active_queries=max(0, int(active_queries)),
        pools=items,
    )
