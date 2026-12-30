"""Tests for multi-role runtime monitor collectors, reporting, and aggregation."""

from __future__ import annotations

from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from gewu_core.database import TimezoneAwareDateTime
from zhizhi_platform.database import ZhizhiBase
from zhizhi_platform.runtime_monitor import (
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
    RuntimeInstanceMetrics,
    RuntimeInstanceSnapshotModel,
    RuntimeMonitorReporter,
    RuntimeMonitorRepository,
    collect_blocking_lanes,
    collect_db_pool_metrics,
    collect_process_metrics,
    normalize_service_role,
)

pytestmark = pytest.mark.asyncio


@pytest.fixture
async def sessions() -> AsyncIterator[async_sessionmaker[AsyncSession]]:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(ZhizhiBase.metadata.create_all)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    try:
        yield factory
    finally:
        await engine.dispose()


async def test_multi_role_aggregation_and_offline_filtering(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    now = datetime(2026, 6, 1, 12, 0, 0, tzinfo=UTC)

    web_1 = RuntimeMonitorReporter(
        sessions,
        service_name="zhizhi-web-api",
        metrics_provider=lambda: RuntimeInstanceMetrics(
            process=ProcessMetrics(rss_bytes=200 * 1024 * 1024, uptime_seconds=120.5, open_fds=42),
            event_loop=EventLoopMetrics(running=True, current_ms=4.2, max_ms=18.5, sample_count=60),
            db_pool=DbPoolMetrics(
                pool_type="queue", checked_out=3, checked_in=7, overflow=0, capacity=20
            ),
            blocking_lanes={
                "cpu": LaneMetrics(
                    running=1,
                    capacity=4,
                    queued=0,
                    queue_capacity=16,
                    oldest_running_seconds=0.12,
                    max_execution_seconds=0.8,
                )
            },
            logging_queue=LoggingQueueMetrics(
                queued=4, capacity=8192, dropped_total=0, listener_alive=True
            ),
            agent_turns=AdmissionMetrics(
                active=3, capacity=32, queued=1, queue_capacity=128, admitted_total=12
            ),
            memory_budgets={
                "image_raw": ByteBudgetMetrics(
                    used_bytes=16 * 1024 * 1024, capacity_bytes=128 * 1024 * 1024
                )
            },
            outbound_http_pools={
                "llm_provider": OutboundHttpPoolMetrics(
                    active=2, idle=5, queued=0, capacity=100, keepalive_capacity=20
                )
            },
            agent_snapshot_version="snap-v1",
        ),
        interval_seconds=0,
    )
    web_2 = RuntimeMonitorReporter(
        sessions,
        service_name="web-api",
        metrics_provider=lambda: RuntimeInstanceMetrics(
            process=ProcessMetrics(rss_bytes=150 * 1024 * 1024, uptime_seconds=90.0, open_fds=35),
            event_loop=EventLoopMetrics(running=True, current_ms=9.8, max_ms=12.0, sample_count=50),
            db_pool=DbPoolMetrics(
                pool_type="queue", checked_out=2, checked_in=8, overflow=1, capacity=20
            ),
            blocking_lanes={
                "cpu": LaneMetrics(
                    running=2,
                    capacity=4,
                    queued=1,
                    queue_capacity=16,
                    oldest_running_seconds=0.45,
                    max_execution_seconds=0.5,
                )
            },
            logging_queue=LoggingQueueMetrics(
                queued=6, capacity=8192, dropped_total=1, listener_alive=True
            ),
            agent_turns=AdmissionMetrics(
                active=2, capacity=32, queued=0, queue_capacity=128, admitted_total=8
            ),
            agent_snapshot_version="snap-v2",
        ),
        interval_seconds=0,
    )
    mcp_1 = RuntimeMonitorReporter(
        sessions,
        service_name="data-mcp",
        metrics_provider=lambda: RuntimeInstanceMetrics(
            process=ProcessMetrics(rss_bytes=90 * 1024 * 1024, uptime_seconds=300.0, open_fds=28),
            data_mcp=DataMcpMetrics(
                active_pools=1,
                max_active_pools=8,
                used_pool_capacity=5,
                max_pool_capacity=40,
                active_queries=2,
                pools=[DataMcpPoolItem(source_id="src-1", revision=2, capacity=5, active=2)],
            ),
        ),
        interval_seconds=0,
    )
    await web_1.report_once()
    await web_2.report_once()
    await mcp_1.report_once()

    # Insert one recently offline instance and one expired instance (>300s)
    async with sessions() as session, session.begin():
        rows = (await session.scalars(RuntimeInstanceSnapshotModel.__table__.select())).all()
        assert len(rows) == 3
        await session.execute(
            RuntimeInstanceSnapshotModel.__table__.update().values(heartbeat_at=now)
        )
        session.add(
            RuntimeInstanceSnapshotModel(
                instance_id="admin-api-offline-1",
                service_name="admin-api",
                hostname="node-old",
                pid=999,
                status="healthy",
                started_at=now - timedelta(minutes=10),
                heartbeat_at=now - timedelta(seconds=60),
                extra={"ready": True, "readiness_reasons": []},
            )
        )
        session.add(
            RuntimeInstanceSnapshotModel(
                instance_id="worker-expired-1",
                service_name="worker",
                hostname="node-dead",
                pid=1000,
                status="healthy",
                started_at=now - timedelta(hours=1),
                heartbeat_at=now - timedelta(seconds=600),
                extra={"ready": True, "readiness_reasons": []},
            )
        )

    repo = RuntimeMonitorRepository(
        sessions,
        online_threshold_seconds=20.0,
        stale_cleanup_seconds=300.0,
        now_provider=lambda: now,
    )

    online_only = await repo.overview(include_offline=False)
    assert online_only.summary.online_instances == 3
    assert online_only.summary.offline_instances == 1
    assert online_only.summary.total_instances == 4  # expired worker row was pruned
    assert online_only.summary.total_active_turns == 5
    assert online_only.summary.total_queued_turns == 1

    by_role = {svc.role: svc for svc in online_only.services}
    web = by_role["web-api"]
    assert web.online_instances == 2
    assert web.aggregated.total_rss_bytes == 350 * 1024 * 1024
    assert web.aggregated.max_event_loop_current_ms == 9.8
    assert web.aggregated.max_event_loop_max_ms == 18.5
    assert web.aggregated.db_pool is not None
    assert web.aggregated.db_pool.checked_out == 5
    assert web.aggregated.db_pool.capacity == 40
    assert web.aggregated.blocking_lanes["cpu"].running == 3
    assert web.aggregated.blocking_lanes["cpu"].capacity == 8
    assert web.aggregated.blocking_lanes["cpu"].oldest_running_seconds == 0.45
    assert web.aggregated.logging_queue is not None
    assert web.aggregated.logging_queue.dropped_total == 1
    assert web.aggregated.snapshot_versions == ["snap-v1", "snap-v2"]

    admin = by_role["admin-api"]
    assert admin.online_instances == 0
    assert admin.offline_instances == 1
    assert admin.instances == []

    with_offline = await repo.overview(include_offline=True)
    admin_with_offline = next(s for s in with_offline.services if s.role == "admin-api")
    assert len(admin_with_offline.instances) == 1
    assert admin_with_offline.instances[0].status == "offline"
    assert admin_with_offline.instances[0].readiness_reasons == ["heartbeat_timeout"]

    data_mcp = by_role["data-mcp"]
    assert data_mcp.aggregated.data_mcp is not None
    assert data_mcp.aggregated.data_mcp.active_queries == 2
    assert len(data_mcp.aggregated.data_mcp.pools) == 1


async def test_local_collectors_and_role_normalization() -> None:
    assert normalize_service_role("zhizhi-web-api") == "web-api"
    assert normalize_service_role("admin-api") == "admin-api"
    assert normalize_service_role("zhizhi-data-mcp") == "data-mcp"
    assert normalize_service_role("zhizhi-worker") == "worker"

    proc = collect_process_metrics(0.0)
    assert proc.rss_bytes >= 0
    assert proc.uptime_seconds >= 0.0

    lanes = collect_blocking_lanes(include_filesystem=True)
    assert "cpu" in lanes
    assert "external" in lanes
    assert "file_interactive" in lanes
    assert "file_bulk" in lanes

    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    try:
        pool = collect_db_pool_metrics(engine)
        assert pool is not None
        assert pool.pool_type in {"static", "null", "queue"}
    finally:
        await engine.dispose()
    assert isinstance(TimezoneAwareDateTime(), TimezoneAwareDateTime)


async def test_reporter_clamps_large_rss_and_cleans_up_on_stop(
    sessions: async_sessionmaker[AsyncSession],
) -> None:
    large_rss = 3 * 1024 * 1024 * 1024  # 3 GiB > INT32 max
    reporter = RuntimeMonitorReporter(
        sessions,
        service_name="web-api",
        metrics_provider=lambda: RuntimeInstanceMetrics(
            process=ProcessMetrics(rss_bytes=large_rss, uptime_seconds=12.0),
        ),
        interval_seconds=0,
    )
    ok = await reporter.report_once()
    assert ok is True

    repo = RuntimeMonitorRepository(sessions)
    overview = await repo.overview()
    web = next(svc for svc in overview.services if svc.role == "web-api")
    assert web.online_instances == 1
    assert web.aggregated.total_rss_bytes == large_rss

    await reporter.stop()
    after_stop = await repo.overview(include_offline=True)
    assert after_stop.summary.total_instances == 0
