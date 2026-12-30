"""Multi-instance runtime heartbeat reporter and cluster-wide overview aggregation."""

from __future__ import annotations

import asyncio
import inspect
import logging
import os
import socket
import time
from collections.abc import Awaitable, Callable, Sequence
from contextlib import suppress
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from pydantic import ValidationError
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from sqlalchemy.pool import QueuePool

from gewu_core.database import db_now
from gewu_core.ids import new_entity_id
from gewu_core.runtime_health import RuntimeReadinessSnapshot
from zhizhi_platform.runtime_monitor.collectors import collect_process_metrics
from zhizhi_platform.runtime_monitor.contracts import (
    HEARTBEAT_INTERVAL_SECONDS,
    ONLINE_THRESHOLD_SECONDS,
    SERVICE_ROLE_DESCRIPTIONS,
    SERVICE_ROLE_LABELS,
    SERVICE_ROLES,
    STALE_CLEANUP_SECONDS,
    AdmissionMetrics,
    AggregatedRoleMetrics,
    ByteBudgetMetrics,
    DataMcpMetrics,
    DataMcpPoolItem,
    DbPoolMetrics,
    LaneMetrics,
    LoggingQueueMetrics,
    OutboundHttpPoolMetrics,
    ProcessMetrics,
    RuntimeInstanceMetrics,
    RuntimeInstanceView,
    RuntimeMonitorOverview,
    RuntimeMonitorSummary,
    ScheduledJobMetrics,
    ServiceRole,
    ServiceRoleSummary,
    WorkerMetrics,
    normalize_service_role,
)
from zhizhi_platform.runtime_monitor.models import RuntimeInstanceSnapshotModel

logger = logging.getLogger(__name__)

_REPORT_TIMEOUT_SECONDS = 2.0
_SHUTDOWN_DELETE_TIMEOUT_SECONDS = 1.5
_ERROR_LOG_INTERVAL_SECONDS = 60.0
_MAX_INT64 = 9_223_372_036_854_775_807

MetricsResult = RuntimeInstanceMetrics | dict[str, Any]
MetricsProvider = Callable[[], MetricsResult | Awaitable[MetricsResult]]
ReadinessProvider = Callable[[], RuntimeReadinessSnapshot]


def _ensure_utc(value: datetime | None, fallback: datetime) -> datetime:
    if value is None:
        return fallback
    return value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _sum_admission(items: Sequence[AdmissionMetrics]) -> AdmissionMetrics | None:
    if not items:
        return None
    return AdmissionMetrics(
        active=sum(item.active for item in items),
        capacity=sum(item.capacity for item in items),
        queued=sum(item.queued for item in items),
        queue_capacity=sum(item.queue_capacity for item in items),
        admitted_total=sum(item.admitted_total for item in items),
        rejected_total=sum(item.rejected_total for item in items),
    )


def _sum_db_pools(items: Sequence[DbPoolMetrics]) -> DbPoolMetrics | None:
    if not items:
        return None
    types = {item.pool_type for item in items}
    return DbPoolMetrics(
        pool_type=next(iter(types)) if len(types) == 1 else "mixed",
        checked_out=sum(item.checked_out for item in items),
        checked_in=sum(item.checked_in for item in items),
        overflow=sum(item.overflow for item in items),
        capacity=sum(item.capacity for item in items),
    )


def _merge_lanes(lane_maps: Sequence[dict[str, LaneMetrics]]) -> dict[str, LaneMetrics]:
    keys = sorted({key for mapping in lane_maps for key in mapping})
    merged: dict[str, LaneMetrics] = {}
    for key in keys:
        values = [mapping[key] for mapping in lane_maps if key in mapping]
        merged[key] = LaneMetrics(
            running=sum(item.running for item in values),
            capacity=sum(item.capacity for item in values),
            queued=sum(item.queued for item in values),
            queue_capacity=sum(item.queue_capacity for item in values),
            rejected_total=sum(item.rejected_total for item in values),
            admission_timeout_total=sum(item.admission_timeout_total for item in values),
            failed_total=sum(item.failed_total for item in values),
            oldest_running_seconds=max(item.oldest_running_seconds for item in values),
            max_execution_seconds=max(item.max_execution_seconds for item in values),
            saturated_seconds=max(item.saturated_seconds for item in values),
        )
    return merged


def _merge_byte_budgets(
    budget_maps: Sequence[dict[str, ByteBudgetMetrics]],
) -> dict[str, ByteBudgetMetrics]:
    keys = sorted({key for mapping in budget_maps for key in mapping})
    merged: dict[str, ByteBudgetMetrics] = {}
    for key in keys:
        values = [mapping[key] for mapping in budget_maps if key in mapping]
        merged[key] = ByteBudgetMetrics(
            used_bytes=sum(item.used_bytes for item in values),
            capacity_bytes=sum(item.capacity_bytes for item in values),
        )
    return merged


def _merge_http_io(
    io_maps: Sequence[dict[str, AdmissionMetrics]],
) -> dict[str, AdmissionMetrics]:
    keys = sorted({key for mapping in io_maps for key in mapping})
    merged: dict[str, AdmissionMetrics] = {}
    for key in keys:
        values = [mapping[key] for mapping in io_maps if key in mapping]
        combined = _sum_admission(values)
        if combined is not None:
            merged[key] = combined
    return merged


def _merge_outbound_http_pools(
    pool_maps: Sequence[dict[str, OutboundHttpPoolMetrics]],
) -> dict[str, OutboundHttpPoolMetrics]:
    keys = sorted({key for mapping in pool_maps for key in mapping})
    merged: dict[str, OutboundHttpPoolMetrics] = {}
    for key in keys:
        values = [mapping[key] for mapping in pool_maps if key in mapping]
        merged[key] = OutboundHttpPoolMetrics(
            active=sum(item.active for item in values),
            idle=sum(item.idle for item in values),
            queued=sum(item.queued for item in values),
            capacity=sum(item.capacity for item in values),
            keepalive_capacity=sum(item.keepalive_capacity for item in values),
        )
    return merged


def _merge_logging(items: Sequence[LoggingQueueMetrics]) -> LoggingQueueMetrics | None:
    if not items:
        return None
    return LoggingQueueMetrics(
        queued=sum(item.queued for item in items),
        capacity=sum(item.capacity for item in items),
        dropped_total=sum(item.dropped_total for item in items),
        listener_alive=all(item.listener_alive for item in items),
    )


def _merge_data_mcp(items: Sequence[DataMcpMetrics]) -> DataMcpMetrics | None:
    if not items:
        return None
    pools_by_source: dict[str, DataMcpPoolItem] = {}
    for item in items:
        for pool in item.pools:
            existing = pools_by_source.get(pool.source_id)
            if existing is None:
                pools_by_source[pool.source_id] = pool
            else:
                pools_by_source[pool.source_id] = DataMcpPoolItem(
                    source_id=pool.source_id,
                    revision=max(existing.revision, pool.revision),
                    capacity=existing.capacity + pool.capacity,
                    active=existing.active + pool.active,
                    draining=existing.draining or pool.draining,
                )
    return DataMcpMetrics(
        active_pools=sum(item.active_pools for item in items),
        max_active_pools=sum(item.max_active_pools for item in items),
        used_pool_capacity=sum(item.used_pool_capacity for item in items),
        max_pool_capacity=sum(item.max_pool_capacity for item in items),
        active_queries=sum(item.active_queries for item in items),
        pools=[pools_by_source[key] for key in sorted(pools_by_source)],
    )


def _merge_worker(items: Sequence[WorkerMetrics]) -> WorkerMetrics | None:
    if not items:
        return None
    jobs_by_id: dict[str, ScheduledJobMetrics] = {}
    for item in items:
        for job in item.scheduled_jobs:
            existing = jobs_by_id.get(job.job_id)
            if existing is None:
                jobs_by_id[job.job_id] = job
            else:
                pick_new_time = job.last_run_at is not None and (
                    existing.last_run_at is None or job.last_run_at >= existing.last_run_at
                )
                jobs_by_id[job.job_id] = ScheduledJobMetrics(
                    job_id=job.job_id,
                    task_name=job.task_name or existing.task_name,
                    interval_seconds=job.interval_seconds or existing.interval_seconds,
                    last_run_at=job.last_run_at if pick_new_time else existing.last_run_at,
                    last_status=job.last_status if pick_new_time else existing.last_status,
                    run_count=existing.run_count + job.run_count,
                    failure_count=existing.failure_count + job.failure_count,
                )
    return WorkerMetrics(
        consumer_instances=sum(item.consumer_instances for item in items),
        connected_consumers=sum(item.connected_consumers for item in items),
        active_tasks=sum(item.active_tasks for item in items),
        handled_total=sum(item.handled_total for item in items),
        failed_total=sum(item.failed_total for item in items),
        dead_letter_total=sum(item.dead_letter_total for item in items),
        scheduled_jobs=[jobs_by_id[key] for key in sorted(jobs_by_id)],
    )


def _aggregate_online(instances: Sequence[RuntimeInstanceView]) -> AggregatedRoleMetrics:
    if not instances:
        return AggregatedRoleMetrics()
    metrics = [instance.metrics for instance in instances]
    loops = [item.event_loop for item in metrics if item.event_loop is not None]
    versions = sorted({v for inst in instances if (v := inst.agent_snapshot_version.strip())})
    return AggregatedRoleMetrics(
        total_rss_bytes=sum(item.process.rss_bytes for item in metrics),
        max_event_loop_current_ms=(max(item.current_ms for item in loops) if loops else None),
        max_event_loop_max_ms=(max(item.max_ms for item in loops) if loops else None),
        db_pool=_sum_db_pools([item.db_pool for item in metrics if item.db_pool is not None]),
        blocking_lanes=_merge_lanes([item.blocking_lanes for item in metrics]),
        logging_queue=_merge_logging(
            [item.logging_queue for item in metrics if item.logging_queue is not None]
        ),
        agent_turns=_sum_admission(
            [item.agent_turns for item in metrics if item.agent_turns is not None]
        ),
        memory_budgets=_merge_byte_budgets([item.memory_budgets for item in metrics]),
        http_io=_merge_http_io([item.http_io for item in metrics]),
        outbound_http_pools=_merge_outbound_http_pools(
            [item.outbound_http_pools for item in metrics]
        ),
        data_mcp=_merge_data_mcp([item.data_mcp for item in metrics if item.data_mcp is not None]),
        worker=_merge_worker([item.worker for item in metrics if item.worker is not None]),
        snapshot_versions=versions,
    )


def _decode_row_metrics(
    row: RuntimeInstanceSnapshotModel,
    *,
    started_at: datetime,
    reported_at: datetime,
) -> tuple[bool, list[str], RuntimeInstanceMetrics]:
    extra = dict(row.extra or {})
    raw_metrics = extra.get("metrics")
    if isinstance(raw_metrics, dict):
        try:
            metrics = RuntimeInstanceMetrics.model_validate(raw_metrics)
        except ValidationError:
            metrics = _fallback_metrics_from_columns(row, started_at, reported_at)
    else:
        metrics = _fallback_metrics_from_columns(row, started_at, reported_at)
    ready_raw = extra.get("ready")
    ready = bool(ready_raw) if isinstance(ready_raw, bool) else (row.status == "healthy")
    raw_reasons = extra.get("readiness_reasons")
    reasons = [str(r) for r in raw_reasons] if isinstance(raw_reasons, list) else []
    if not ready and not reasons and row.status and row.status != "healthy":
        reasons = [row.status]
    return ready, reasons, metrics


def _fallback_metrics_from_columns(
    row: RuntimeInstanceSnapshotModel,
    started_at: datetime,
    reported_at: datetime,
) -> RuntimeInstanceMetrics:
    uptime = max(0.0, (reported_at - started_at).total_seconds())
    agent_turns = None
    if row.max_concurrent_turns > 0 or row.active_turns > 0 or row.queued_turns > 0:
        agent_turns = AdmissionMetrics(
            active=max(0, row.active_turns),
            capacity=max(0, row.max_concurrent_turns),
            queued=max(0, row.queued_turns),
            queue_capacity=0,
        )
    return RuntimeInstanceMetrics(
        process=ProcessMetrics(
            rss_bytes=max(0, row.rss_bytes),
            uptime_seconds=round(uptime, 1),
        ),
        agent_turns=agent_turns,
        agent_snapshot_version=row.agent_snapshot_version or "",
    )


class RuntimeMonitorRepository:
    """Query and aggregate multi-instance runtime status across Zhizhi service roles."""

    def __init__(
        self,
        sessions: Callable[[], AsyncSession],
        *,
        online_threshold_seconds: float = ONLINE_THRESHOLD_SECONDS,
        stale_cleanup_seconds: float = STALE_CLEANUP_SECONDS,
        now_provider: Callable[[], datetime] | None = None,
    ) -> None:
        self.sessions = sessions
        self._online_threshold_seconds = online_threshold_seconds
        self._stale_cleanup_seconds = stale_cleanup_seconds
        self._now = now_provider or (lambda: datetime.now(UTC))

    async def overview(self, *, include_offline: bool = False) -> RuntimeMonitorOverview:
        now = self._now()
        cleanup_cutoff = now - timedelta(seconds=self._stale_cleanup_seconds)
        async with self.sessions() as session:
            rows = list(
                await session.scalars(
                    select(RuntimeInstanceSnapshotModel).order_by(
                        RuntimeInstanceSnapshotModel.service_name,
                        RuntimeInstanceSnapshotModel.heartbeat_at.desc(),
                    )
                )
            )
        expired_ids = [
            row.instance_id
            for row in rows
            if _ensure_utc(row.heartbeat_at, now) < cleanup_cutoff
        ]
        if expired_ids:
            try:
                async with self.sessions() as session, session.begin():
                    await session.execute(
                        delete(RuntimeInstanceSnapshotModel).where(
                            RuntimeInstanceSnapshotModel.instance_id.in_(expired_ids),
                            RuntimeInstanceSnapshotModel.heartbeat_at < cleanup_cutoff,
                        )
                    )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Unable to prune expired runtime monitor rows error_type=%s",
                    type(exc).__name__,
                )
            expired_set = set(expired_ids)
            rows = [row for row in rows if row.instance_id not in expired_set]

        return self._build_overview(rows, now=now, include_offline=include_offline)

    def _build_overview(
        self,
        rows: Sequence[RuntimeInstanceSnapshotModel],
        *,
        now: datetime,
        include_offline: bool,
    ) -> RuntimeMonitorOverview:
        grouped: dict[ServiceRole, list[RuntimeInstanceView]] = {role: [] for role in SERVICE_ROLES}
        for row in rows:
            try:
                role = normalize_service_role(row.service_name)
            except ValueError:
                logger.warning(
                    "Skipping runtime monitor snapshot with unknown service_name=%r instance_id=%s",
                    row.service_name,
                    row.instance_id,
                )
                continue
            reported_at = _ensure_utc(row.heartbeat_at, now)
            started_at = _ensure_utc(row.started_at, reported_at)
            age_seconds = round(max(0.0, (now - reported_at).total_seconds()), 1)
            status: Literal["online", "offline"] = (
                "online" if age_seconds <= self._online_threshold_seconds else "offline"
            )
            ready, reasons, metrics = _decode_row_metrics(
                row, started_at=started_at, reported_at=reported_at
            )
            grouped[role].append(
                RuntimeInstanceView(
                    instance_id=row.instance_id,
                    service_role=role,
                    hostname=row.hostname or "unknown",
                    pid=max(0, row.pid),
                    status=status,
                    ready=ready if status == "online" else False,
                    readiness_reasons=(
                        reasons if status == "online" else ["heartbeat_timeout"]
                    ),
                    age_seconds=age_seconds,
                    started_at=started_at,
                    reported_at=reported_at,
                    agent_snapshot_version=(
                        row.agent_snapshot_version or metrics.agent_snapshot_version or ""
                    ),
                    metrics=metrics,
                )
            )

        services: list[ServiceRoleSummary] = []
        total_online = 0
        total_ready = 0
        total_offline = 0
        total_degraded = 0
        total_rss = 0
        total_active_turns = 0
        total_queued_turns = 0

        for role in SERVICE_ROLES:
            all_views = sorted(
                grouped[role],
                key=lambda view: (
                    0 if view.status == "online" else 1,
                    0 if not view.ready else 1,
                    view.hostname,
                    view.pid,
                ),
            )
            online_views = [view for view in all_views if view.status == "online"]
            ready_count = sum(1 for view in online_views if view.ready)
            degraded_count = len(online_views) - ready_count
            offline_count = len(all_views) - len(online_views)
            aggregated = _aggregate_online(online_views)

            total_online += len(online_views)
            total_ready += ready_count
            total_offline += offline_count
            total_degraded += degraded_count
            total_rss += aggregated.total_rss_bytes
            if aggregated.agent_turns is not None:
                total_active_turns += aggregated.agent_turns.active
                total_queued_turns += aggregated.agent_turns.queued

            services.append(
                ServiceRoleSummary(
                    role=role,
                    label=SERVICE_ROLE_LABELS[role],
                    description=SERVICE_ROLE_DESCRIPTIONS[role],
                    online_instances=len(online_views),
                    ready_instances=ready_count,
                    offline_instances=offline_count,
                    degraded_instances=degraded_count,
                    aggregated=aggregated,
                    instances=all_views if include_offline else online_views,
                )
            )

        return RuntimeMonitorOverview(
            generated_at=now,
            heartbeat_interval_seconds=int(HEARTBEAT_INTERVAL_SECONDS),
            online_threshold_seconds=int(self._online_threshold_seconds),
            summary=RuntimeMonitorSummary(
                total_instances=total_online + total_offline,
                online_instances=total_online,
                ready_instances=total_ready,
                offline_instances=total_offline,
                degraded_instances=total_degraded,
                total_rss_bytes=total_rss,
                total_active_turns=total_active_turns,
                total_queued_turns=total_queued_turns,
            ),
            services=services,
        )


class RuntimeMonitorReporter:
    """Periodic lightweight heartbeat writer for one backend service process."""

    def __init__(
        self,
        sessions: Callable[[], AsyncSession],
        *,
        service_name: str,
        metrics_provider: MetricsProvider,
        readiness_provider: ReadinessProvider | None = None,
        db_engine: AsyncEngine | None = None,
        interval_seconds: float = HEARTBEAT_INTERVAL_SECONDS,
    ) -> None:
        self._sessions = sessions
        self._service_role: ServiceRole = normalize_service_role(service_name)
        self._metrics_provider = metrics_provider
        self._readiness_provider = readiness_provider
        self._db_engine = db_engine
        self._interval_seconds = interval_seconds
        self._hostname = socket.gethostname()[:128]
        self._pid = os.getpid()
        self._instance_id = (
            f"{self._service_role}-{self._hostname}-{self._pid}-{new_entity_id()[:8]}"
        )[:128]
        self._started_at = db_now()
        self._started_monotonic = time.monotonic()
        self._task: asyncio.Task[None] | None = None
        self._last_error_logged_at: float = 0.0

    @property
    def started_monotonic(self) -> float:
        return self._started_monotonic

    @property
    def instance_id(self) -> str:
        return self._instance_id

    async def start(self) -> None:
        if self._task is not None or self._interval_seconds <= 0:
            return
        await self.report_once()
        self._task = asyncio.create_task(self._loop(), name=f"monitor-{self._service_role}")

    async def stop(self) -> None:
        task = self._task
        self._task = None
        if task is not None:
            task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await task
        await self._delete_best_effort()

    async def _collect_payload(
        self,
    ) -> tuple[bool, list[str], RuntimeInstanceMetrics]:
        raw = self._metrics_provider()
        if inspect.isawaitable(raw):
            raw = await raw

        readiness = self._readiness_provider() if self._readiness_provider is not None else None
        if isinstance(raw, RuntimeInstanceMetrics):
            ready = readiness.ready if readiness is not None else True
            reasons = list(readiness.reasons) if readiness is not None else []
            return ready, reasons, raw

        # Legacy dict provider compatibility
        data = dict(raw or {})
        status_str = str(data.get("status", "healthy"))
        ready = (
            readiness.ready
            if readiness is not None
            else (status_str == "healthy")
        )
        reasons = (
            list(readiness.reasons)
            if readiness is not None
            else ([] if ready else [status_str])
        )
        process = await asyncio.to_thread(collect_process_metrics, self._started_monotonic)
        active = int(data.get("active_turns", 0))
        queued = int(data.get("queued_turns", 0))
        max_conc = int(data.get("max_concurrent_turns", 0))
        agent_turns = (
            AdmissionMetrics(
                active=max(0, active),
                capacity=max(0, max_conc),
                queued=max(0, queued),
                queue_capacity=0,
            )
            if (max_conc > 0 or active > 0 or queued > 0)
            else None
        )
        metrics = RuntimeInstanceMetrics(
            process=process,
            agent_turns=agent_turns,
            agent_snapshot_version=str(data.get("agent_snapshot_version", ""))[:64],
        )
        return ready, reasons, metrics

    async def report_once(self) -> bool:
        try:
            if self._db_pool_near_saturated():
                return False
            async with asyncio.timeout(_REPORT_TIMEOUT_SECONDS):
                ready, reasons, metrics = await self._collect_payload()
                now = db_now()
                async with self._sessions() as session, session.begin():
                    row = await session.get(RuntimeInstanceSnapshotModel, self._instance_id)
                    if row is None:
                        row = RuntimeInstanceSnapshotModel(
                            instance_id=self._instance_id,
                            service_name=self._service_role,
                            hostname=self._hostname,
                            pid=self._pid,
                            started_at=self._started_at,
                        )
                        session.add(row)
                    row.service_name = self._service_role
                    row.status = "healthy" if ready else "degraded"
                    row.active_turns = metrics.agent_turns.active if metrics.agent_turns else 0
                    row.queued_turns = metrics.agent_turns.queued if metrics.agent_turns else 0
                    row.max_concurrent_turns = (
                        metrics.agent_turns.capacity if metrics.agent_turns else 0
                    )
                    row.agent_snapshot_version = metrics.agent_snapshot_version[:64]
                    row.rss_bytes = min(max(0, metrics.process.rss_bytes), _MAX_INT64)
                    row.extra = {
                        "ready": ready,
                        "readiness_reasons": reasons,
                        "metrics": metrics.model_dump(mode="json"),
                    }
                    row.heartbeat_at = now
                return True
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001
            self._log_error("Runtime monitor heartbeat failed", exc)
            return False

    async def _delete_best_effort(self) -> None:
        try:
            async with asyncio.timeout(_SHUTDOWN_DELETE_TIMEOUT_SECONDS):
                async with self._sessions() as session, session.begin():
                    await session.execute(
                        delete(RuntimeInstanceSnapshotModel).where(
                            RuntimeInstanceSnapshotModel.instance_id == self._instance_id
                        )
                    )
        except Exception as exc:  # noqa: BLE001
            logger.debug(
                "Unable to delete runtime monitor row on shutdown instance_id=%s error_type=%s",
                self._instance_id,
                type(exc).__name__,
            )

    def _db_pool_near_saturated(self) -> bool:
        sync_engine = getattr(self._db_engine, "sync_engine", None)
        if sync_engine is None:
            return False
        pool = getattr(sync_engine, "pool", None)
        if not isinstance(pool, QueuePool):
            return False
        max_total = pool.size() + max(0, getattr(pool, "_max_overflow", 0))
        return max_total > 1 and pool.checkedout() >= max_total - 1

    def _log_error(self, message: str, exc: Exception) -> None:
        now = time.monotonic()
        if (
            self._last_error_logged_at > 0.0
            and now - self._last_error_logged_at < _ERROR_LOG_INTERVAL_SECONDS
        ):
            return
        self._last_error_logged_at = now
        logger.warning(
            "%s service_role=%s instance_id=%s error_type=%s detail=%s",
            message,
            self._service_role,
            self._instance_id,
            type(exc).__name__,
            str(exc)[:200],
        )

    async def _loop(self) -> None:
        while True:
            await asyncio.sleep(self._interval_seconds)
            await self.report_once()
