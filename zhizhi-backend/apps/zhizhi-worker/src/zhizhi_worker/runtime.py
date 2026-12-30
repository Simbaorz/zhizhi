"""Lazy composition root for 致知 background worker resources."""

from __future__ import annotations

import asyncio
import logging
import threading
from collections.abc import Coroutine
from datetime import datetime, timedelta
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, SkipValidation
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)

from gewu_agent_runtime import AttachmentCleanupService
from gewu_agent_runtime.adapters.mysql import SqlAlchemyRuntimeStore
from gewu_core import ConfiguredJsonSecretCipher
from gewu_core.apollo_config import load_settings_once
from gewu_core.blocking import configure_blocking_task_runners
from gewu_core.config import BootstrapSettings, load_bootstrap_settings_as, load_settings
from gewu_core.database import build_async_engine_kwargs, resolve_async_db_url
from gewu_core.file_tasks import configure_file_task_runners, run_file_task
from gewu_core.logging import configure_logging, shutdown_logging
from gewu_core.observability import (
    FilesystemScanRecorder,
    configure_filesystem_scan_recorder,
)
from gewu_core.runtime_health import EventLoopLagMonitor, RuntimeReadinessSnapshot
from gewu_core.runtime_temp import (
    prepare_runtime_temp_subdirs,
    resolve_runtime_temp_root,
    set_runtime_temp_root_provider,
)
from gewu_core.time import utc_now
from zhizhi import MysqlSharedSceneAssetRepository
from zhizhi_platform.adapters import build_zhizhi_chat_media_store
from zhizhi_platform.bootstrap import (
    should_auto_create_schema,
    should_enforce_strong_secrets,
)
from zhizhi_platform.chat_media import ZhizhiChatMediaStore
from zhizhi_platform.git import (
    ConfiguredGitCredentialCipher,
    RestrictedGitRepositoryClient,
    cleanup_stale_scene_git_workspaces,
)
from zhizhi_platform.git.adapters.mysql import MysqlAdminGitRepository
from zhizhi_platform.iam.adapters.mysql import MysqlAdminOrgReadRepository
from zhizhi_platform.platform_config import (
    MediaWorkspaceConfig,
    PlatformConfigProvider,
    PlatformConfigRepository,
    PlatformConfigSnapshot,
    SyncSchedulerConfig,
    clamp_platform_int,
)
from zhizhi_platform.runtime_monitor import (
    HEARTBEAT_INTERVAL_SECONDS,
    RuntimeInstanceMetrics,
    RuntimeMonitorReporter,
    ScheduledJobMetrics,
    WorkerMetrics,
    collect_blocking_lanes,
    collect_db_pool_metrics,
    collect_event_loop_metrics,
    collect_logging_queue_metrics,
    collect_process_metrics,
)
from zhizhi_platform.scene import SceneGitWorkerService
from zhizhi_platform.schema import ensure_schema
from zhizhi_platform.security import validate_storage_secret
from zhizhi_platform.workspace import (
    FilesystemManagedWorkspaceRepository,
    MysqlBackgroundJobRepository,
    MysqlWorkspaceSceneGitRepository,
    resolve_workspace_storage_root,
)
from zhizhi_platform.workspace.observability import (
    install_zhizhi_filesystem_metrics,
)
from zhizhi_worker.broker import celery_broker_url
from zhizhi_worker.loop import WorkerAsyncLoop
from zhizhi_worker.settings import (
    ZhizhiWorkerBootstrapSettings,
    ZhizhiWorkerSettings,
)


class ZhizhiWorkerRuntime(BaseModel):
    """Long-lived resources and handlers owned by one Celery child process."""

    model_config = ConfigDict(frozen=True, arbitrary_types_allowed=True)

    bootstrap: BootstrapSettings
    settings: ZhizhiWorkerSettings
    db_engine: SkipValidation[AsyncEngine]
    sessions: SkipValidation[async_sessionmaker[AsyncSession]]
    media_store: SkipValidation[ZhizhiChatMediaStore]
    runtime_store: SkipValidation[SqlAlchemyRuntimeStore]
    attachment_cleanup: SkipValidation[AttachmentCleanupService]
    platform_config: SkipValidation[PlatformConfigRepository | None] = None
    platform_config_provider: SkipValidation[PlatformConfigProvider | None] = None
    scene_git_sync_service: SkipValidation[SceneGitWorkerService | None] = None
    lag_monitor: SkipValidation[EventLoopLagMonitor | None] = None
    monitor_reporter: SkipValidation[RuntimeMonitorReporter | None] = None


logger = logging.getLogger(__name__)

_SCHEDULED_TASK_TO_JOB_ID: dict[str, str] = {
    "zhizhi.chat_media.cleanup": "cleanup-chat-media",
    "zhizhi.scene_git.dispatch_due_syncs": "dispatch-due-scene-git-syncs",
}


class _ScheduledJobState(BaseModel):
    model_config = ConfigDict(validate_assignment=True)

    job_id: str
    task_name: str
    interval_seconds: float | None = None
    last_run_at: datetime | None = None
    last_status: Literal["idle", "running", "ok", "error"] = "idle"
    run_count: int = 0
    failure_count: int = 0


class WorkerMetricsTracker:
    """Thread-safe tracker for Celery task execution and Beat scheduled jobs."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._consumer_instances = 1
        self._active_task_ids: set[str] = set()
        self._anon_active_tasks = 0
        self._handled_total = 0
        self._failed_total = 0
        self._jobs: dict[str, _ScheduledJobState] = {}

    def reset(self) -> None:
        with self._lock:
            self._active_task_ids.clear()
            self._anon_active_tasks = 0
            self._handled_total = 0
            self._failed_total = 0
            for job in self._jobs.values():
                job.last_run_at = None
                job.last_status = "idle"
                job.run_count = 0
                job.failure_count = 0

    def configure(
        self,
        *,
        consumer_instances: int,
        cleanup_interval_seconds: float,
        scene_git_dispatch_interval_seconds: float,
    ) -> None:
        with self._lock:
            self._consumer_instances = max(1, consumer_instances)
            self._ensure_job(
                "cleanup-chat-media",
                "zhizhi.chat_media.cleanup",
                cleanup_interval_seconds,
            )
            self._ensure_job(
                "dispatch-due-scene-git-syncs",
                "zhizhi.scene_git.dispatch_due_syncs",
                scene_git_dispatch_interval_seconds,
            )

    def update_intervals(
        self,
        *,
        cleanup_interval_seconds: float | None = None,
        scene_git_dispatch_interval_seconds: float | None = None,
    ) -> None:
        with self._lock:
            if cleanup_interval_seconds is not None:
                self._ensure_job(
                    "cleanup-chat-media",
                    "zhizhi.chat_media.cleanup",
                    cleanup_interval_seconds,
                )
            if scene_git_dispatch_interval_seconds is not None:
                self._ensure_job(
                    "dispatch-due-scene-git-syncs",
                    "zhizhi.scene_git.dispatch_due_syncs",
                    scene_git_dispatch_interval_seconds,
                )

    def _ensure_job(
        self, job_id: str, task_name: str, interval_seconds: float | None
    ) -> _ScheduledJobState:
        existing = self._jobs.get(job_id)
        if existing is None:
            existing = _ScheduledJobState(
                job_id=job_id,
                task_name=task_name,
                interval_seconds=interval_seconds,
            )
            self._jobs[job_id] = existing
        else:
            existing.task_name = task_name
            if interval_seconds is not None:
                existing.interval_seconds = interval_seconds
        return existing

    def record_task_started(self, task_id: str | None, task_name: str | None) -> None:
        with self._lock:
            if task_id:
                self._active_task_ids.add(task_id)
            else:
                self._anon_active_tasks += 1
            if task_name and task_name in _SCHEDULED_TASK_TO_JOB_ID:
                job_id = _SCHEDULED_TASK_TO_JOB_ID[task_name]
                job = self._ensure_job(job_id, task_name, None)
                job.last_run_at = utc_now()
                job.last_status = "running"

    def record_task_finished(
        self,
        task_id: str | None,
        task_name: str | None,
        *,
        state: str | None,
    ) -> None:
        failed = (state or "").upper() in {"FAILURE", "REVOKED"}
        with self._lock:
            if task_id:
                self._active_task_ids.discard(task_id)
            elif self._anon_active_tasks > 0:
                self._anon_active_tasks -= 1
            if failed:
                self._failed_total += 1
            else:
                self._handled_total += 1
            if task_name and task_name in _SCHEDULED_TASK_TO_JOB_ID:
                job_id = _SCHEDULED_TASK_TO_JOB_ID[task_name]
                job = self._ensure_job(job_id, task_name, None)
                job.last_run_at = utc_now()
                job.run_count += 1
                if failed:
                    job.failure_count += 1
                    job.last_status = "error"
                else:
                    job.last_status = "ok"

    def snapshot(self) -> WorkerMetrics:
        with self._lock:
            jobs = [
                ScheduledJobMetrics(
                    job_id=job.job_id,
                    task_name=job.task_name,
                    interval_seconds=job.interval_seconds,
                    last_run_at=job.last_run_at,
                    last_status=job.last_status,
                    run_count=job.run_count,
                    failure_count=job.failure_count,
                )
                for job in (self._jobs[k] for k in sorted(self._jobs))
            ]
            return WorkerMetrics(
                consumer_instances=self._consumer_instances,
                connected_consumers=self._consumer_instances,
                active_tasks=len(self._active_task_ids) + self._anon_active_tasks,
                handled_total=self._handled_total,
                failed_total=self._failed_total,
                dead_letter_total=0,
                scheduled_jobs=jobs,
            )


_runtime: ZhizhiWorkerRuntime | None = None
_runtime_lock: asyncio.Lock | None = None
_prepared_bootstrap: BootstrapSettings | None = None
_prepared_settings: ZhizhiWorkerSettings | None = None
_previous_filesystem_scan_recorder: FilesystemScanRecorder | None = None
_worker_async_loop = WorkerAsyncLoop(thread_name="zhizhi-worker-asyncio")
_worker_metrics = WorkerMetricsTracker()
_SCENE_GIT_STALE_GRACE_SECONDS = 60


def record_worker_task_started(task_id: str | None, task_name: str | None) -> None:
    _worker_metrics.record_task_started(task_id, task_name)


def record_worker_task_finished(
    task_id: str | None, task_name: str | None, *, state: str | None
) -> None:
    _worker_metrics.record_task_finished(task_id, task_name, state=state)


def update_worker_scheduled_intervals(
    *,
    cleanup_interval_seconds: float | None = None,
    scene_git_dispatch_interval_seconds: float | None = None,
) -> None:
    _worker_metrics.update_intervals(
        cleanup_interval_seconds=cleanup_interval_seconds,
        scene_git_dispatch_interval_seconds=scene_git_dispatch_interval_seconds,
    )


def get_worker_metrics_tracker() -> WorkerMetricsTracker:
    return _worker_metrics


def prepare_worker_settings(
    bootstrap: BootstrapSettings,
    settings: ZhizhiWorkerSettings,
) -> None:
    """Store the parent-resolved immutable snapshot for Celery child processes."""

    global _prepared_bootstrap, _prepared_settings
    _prepared_bootstrap = bootstrap
    _prepared_settings = settings


def get_prepared_worker_settings() -> tuple[BootstrapSettings | None, ZhizhiWorkerSettings | None]:
    """Return the parent-resolved settings snapshot, if already prepared."""

    return _prepared_bootstrap, _prepared_settings


async def _recover_stale_scene_git_jobs(
    repository: MysqlBackgroundJobRepository,
    *,
    time_limit_seconds: int,
) -> int:
    """Release reservations left running after a hard worker stop."""

    stale_before = utc_now() - timedelta(
        seconds=time_limit_seconds + _SCENE_GIT_STALE_GRACE_SECONDS
    )
    return await repository.fail_stale_running_jobs(
        job_type="scene_git_sync",
        stale_before=stale_before,
        message="Scene Git sync stopped before completion.",
        error="Worker execution exceeded its hard time limit or exited unexpectedly.",
    )


def run_worker_coroutine[T](coroutine: Coroutine[Any, Any, T]) -> T:
    """Run one synchronous Celery task on the process-owned asyncio loop."""

    return _worker_async_loop.run(coroutine)


_warmup_shutdown = threading.Event()


def _warmup_worker_runtime_background() -> None:
    """Initialize worker runtime eagerly so idle workers report monitor heartbeats."""
    if _warmup_shutdown.is_set():
        return
    try:
        _worker_async_loop.run(get_worker_runtime())
    except Exception as exc:  # noqa: BLE001
        logger.warning(
            "Worker runtime eager warmup failed; will retry on first task error_type=%s",
            type(exc).__name__,
        )


def prepare_worker_process_runtime() -> None:
    """Discard event-loop and resource state inherited after a process fork."""

    global _runtime, _runtime_lock, _previous_filesystem_scan_recorder
    _warmup_shutdown.clear()
    _worker_async_loop.reset_after_fork()
    _worker_metrics.reset()
    _runtime = None
    _runtime_lock = None
    _previous_filesystem_scan_recorder = None
    if _prepared_settings is not None and _prepared_settings.db.enabled:
        threading.Thread(
            target=_warmup_worker_runtime_background,
            name="zhizhi-worker-warmup",
            daemon=True,
        ).start()


def shutdown_worker_process_runtime() -> None:
    """Close async resources on their owning loop before the worker exits."""

    _warmup_shutdown.set()
    try:
        if _worker_async_loop.is_running:
            _worker_async_loop.run(_shutdown_worker_runtime())
    finally:
        _worker_async_loop.shutdown()
        shutdown_logging()


async def get_worker_runtime() -> ZhizhiWorkerRuntime:
    """Return the process-owned Worker runtime, building it once."""

    global _runtime, _runtime_lock
    if _runtime is not None:
        return _runtime
    if _runtime_lock is None:
        _runtime_lock = asyncio.Lock()
    async with _runtime_lock:
        if _warmup_shutdown.is_set():
            raise RuntimeError("Worker runtime is shutting down.")
        if _runtime is None:
            bootstrap = _prepared_bootstrap or load_bootstrap_settings_as(
                ZhizhiWorkerBootstrapSettings
            )
            settings = _prepared_settings
            if settings is None:
                if isinstance(bootstrap, ZhizhiWorkerBootstrapSettings):
                    settings = await load_settings_once(
                        ZhizhiWorkerSettings,
                        bootstrap,
                        required_paths=("redis.connection",),
                    )
                else:
                    settings = load_settings(
                        ZhizhiWorkerSettings,
                        bootstrap,
                        required_paths=("redis.connection",),
                    )
            built = await _build_worker_runtime(bootstrap, settings)
            if _warmup_shutdown.is_set():
                await _close_worker_runtime(built)
                raise RuntimeError("Worker runtime shut down during initialization.")
            _runtime = built
        return _runtime


async def _build_worker_runtime(
    bootstrap: BootstrapSettings,
    settings: ZhizhiWorkerSettings,
) -> ZhizhiWorkerRuntime:
    """Compose external clients on the event loop that will use them."""

    celery_broker_url(settings.redis)
    if not settings.db.enabled:
        raise RuntimeError("Database is not configured.")
    db_url = resolve_async_db_url(settings.db, bootstrap.project_home)
    if not db_url:
        raise RuntimeError("Database is not configured.")
    validate_storage_secret(
        settings.storage_encryption,
        enforce_strong_secrets=should_enforce_strong_secrets(bootstrap),
    )

    configure_logging(settings.log)
    configure_blocking_task_runners(settings.blocking_io)
    configure_file_task_runners(settings.blocking_io.filesystem)
    temp_root = resolve_runtime_temp_root(settings.runtime.temp_dir, bootstrap.project_home)
    set_runtime_temp_root_provider(lambda: temp_root)
    prepare_runtime_temp_subdirs(("extracts", "file-mutation-locks", "file-rollback", "scene-git"))
    await run_file_task(
        cleanup_stale_scene_git_workspaces,
        older_than_seconds=settings.celery.scene_git_time_limit_seconds,
        wait_on_cancel=True,
    )
    engine: AsyncEngine | None = None
    media_store: ZhizhiChatMediaStore | None = None
    lag_monitor: EventLoopLagMonitor | None = None
    monitor_reporter: RuntimeMonitorReporter | None = None
    try:
        engine = create_async_engine(
            db_url,
            **build_async_engine_kwargs(settings.db, use_null_pool=True),
        )
        await ensure_schema(
            engine,
            auto_create=should_auto_create_schema(bootstrap),
        )
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        platform_config_repository = PlatformConfigRepository(sessions)
        initial_platform_config = PlatformConfigSnapshot(
            sync_scheduler=SyncSchedulerConfig(
                scene_git_dispatch_interval_seconds=clamp_platform_int(
                    settings.celery.scene_git_dispatch_interval_seconds,
                    minimum=10,
                    maximum=3600,
                    default=60,
                ),
                scene_git_command_timeout_seconds=clamp_platform_int(
                    settings.scene_git.command_timeout_seconds,
                    minimum=10,
                    maximum=1800,
                    default=120,
                ),
            ),
            media_workspace=MediaWorkspaceConfig(
                max_image_bytes=clamp_platform_int(
                    settings.media.max_image_bytes,
                    minimum=1024,
                    maximum=50 * 1024 * 1024,
                    default=5 * 1024 * 1024,
                ),
                max_images_per_message=clamp_platform_int(
                    settings.media.max_images_per_message,
                    minimum=1,
                    maximum=20,
                    default=4,
                ),
                pending_attachment_ttl_hours=clamp_platform_int(
                    settings.media.pending_attachment_ttl_hours,
                    minimum=1,
                    maximum=720,
                    default=24,
                ),
                media_cleanup_interval_seconds=clamp_platform_int(
                    settings.media.cleanup_interval_seconds,
                    minimum=60,
                    maximum=24 * 60 * 60,
                    default=3600,
                ),
                workspace_max_file_bytes=clamp_platform_int(
                    settings.workspace.max_file_bytes,
                    minimum=1024,
                    maximum=100 * 1024 * 1024,
                    default=5 * 1024 * 1024,
                ),
                workspace_max_skill_package_bytes=clamp_platform_int(
                    settings.workspace.max_skill_package_bytes,
                    minimum=1024 * 1024,
                    maximum=500 * 1024 * 1024,
                    default=50 * 1024 * 1024,
                ),
                workspace_max_scene_package_bytes=clamp_platform_int(
                    settings.workspace.max_scene_package_bytes,
                    minimum=1024 * 1024,
                    maximum=2 * 1024 * 1024 * 1024,
                    default=500 * 1024 * 1024,
                ),
                workspace_max_listing_entries=clamp_platform_int(
                    settings.workspace.max_listing_entries,
                    minimum=10,
                    maximum=20000,
                    default=1000,
                ),
            ),
        )
        platform_config_provider = PlatformConfigProvider(
            lambda: platform_config_repository.load(fallback=initial_platform_config),
            initial=initial_platform_config,
            cache_ttl_seconds=settings.runtime.platform_config_cache_ttl_seconds,
        )
        initial_effective_config = await platform_config_provider.get(force_refresh=True)
        background_job_repository = MysqlBackgroundJobRepository(sessions)
        await _recover_stale_scene_git_jobs(
            background_job_repository,
            time_limit_seconds=settings.celery.scene_git_time_limit_seconds,
        )
        scene_git_sync_service = None
        if settings.workspace.storage_root.strip():
            workspace_root = resolve_workspace_storage_root(
                settings.workspace.storage_root, bootstrap.project_home
            )
            shared_scene_repository = MysqlSharedSceneAssetRepository(sessions)
            scene_git_sync_service = SceneGitWorkerService(
                git_repository=MysqlAdminGitRepository(sessions),
                git_client=RestrictedGitRepositoryClient(
                    settings.scene_git.command_timeout_seconds,
                    settings.scene_git.max_clone_overhead_bytes,
                    command_timeout_seconds_provider=lambda: (
                        platform_config_provider.cached().sync_scheduler.scene_git_command_timeout_seconds
                    ),
                ),
                credential_cipher=ConfiguredGitCredentialCipher(settings.storage_encryption.key),
                org_repository=MysqlAdminOrgReadRepository(sessions),
                workspace_repository=FilesystemManagedWorkspaceRepository(
                    storage_root=workspace_root,
                    max_file_bytes=settings.workspace.max_file_bytes,
                    max_skill_package_bytes=settings.workspace.max_skill_package_bytes,
                    max_scene_package_bytes=settings.workspace.max_scene_package_bytes,
                    max_listing_entries=settings.workspace.max_listing_entries,
                    limits_provider=lambda: platform_config_provider.cached().media_workspace,
                ),
                asset_repository=shared_scene_repository,
                scene_git_repository=MysqlWorkspaceSceneGitRepository(
                    sessions,
                    scene_assets=shared_scene_repository,
                ),
                job_repository=background_job_repository,
            )
        media_store = build_zhizhi_chat_media_store(
            settings.media,
            bootstrap.project_home,
        )
        store = SqlAlchemyRuntimeStore(
            sessions,
            protected_payload_cipher=ConfiguredJsonSecretCipher(
                settings.storage_encryption.key,
                setting_name="storage_encryption.key",
            ),
        )
        # Each prefork child reports its own heartbeat; report 1 consumer per worker process
        # so multi-process aggregation sums to worker_concurrency rather than N^2.
        _worker_metrics.configure(
            consumer_instances=1,
            cleanup_interval_seconds=(
                initial_effective_config.media_workspace.media_cleanup_interval_seconds
            ),
            scene_git_dispatch_interval_seconds=(
                initial_effective_config.sync_scheduler.scene_git_dispatch_interval_seconds
            ),
        )
        lag_monitor = EventLoopLagMonitor()
        lag_monitor.start()
        reporter_ref: list[RuntimeMonitorReporter] = []

        def _collect_worker_metrics() -> RuntimeInstanceMetrics:
            started_mono = reporter_ref[0].started_monotonic if reporter_ref else 0.0
            return RuntimeInstanceMetrics(
                process=collect_process_metrics(started_mono),
                event_loop=collect_event_loop_metrics(lag_monitor.snapshot()),
                db_pool=collect_db_pool_metrics(engine, settings.db),
                blocking_lanes=collect_blocking_lanes(include_filesystem=True),
                logging_queue=collect_logging_queue_metrics(),
                worker=_worker_metrics.snapshot(),
            )

        monitor_reporter = RuntimeMonitorReporter(
            sessions,
            service_name="worker",
            metrics_provider=_collect_worker_metrics,
            readiness_provider=lambda: RuntimeReadinessSnapshot(ready=True),
            db_engine=engine,
            interval_seconds=HEARTBEAT_INTERVAL_SECONDS,
        )
        reporter_ref.append(monitor_reporter)
        await monitor_reporter.start()

        runtime = ZhizhiWorkerRuntime(
            bootstrap=bootstrap,
            settings=settings,
            db_engine=engine,
            sessions=sessions,
            media_store=media_store,
            runtime_store=store,
            attachment_cleanup=AttachmentCleanupService(
                store=store,
                object_store=media_store,
                pending_ttl_hours=settings.media.pending_attachment_ttl_hours,
            ),
            platform_config=platform_config_repository,
            platform_config_provider=platform_config_provider,
            scene_git_sync_service=scene_git_sync_service,
            lag_monitor=lag_monitor,
            monitor_reporter=monitor_reporter,
        )
        global _previous_filesystem_scan_recorder
        _previous_filesystem_scan_recorder = install_zhizhi_filesystem_metrics()
        return runtime
    except BaseException:
        if monitor_reporter is not None:
            await monitor_reporter.stop()
        if lag_monitor is not None:
            await lag_monitor.stop()
        if media_store is not None:
            await media_store.close()
        if engine is not None:
            await engine.dispose()
        set_runtime_temp_root_provider(None)
        raise


async def _shutdown_worker_runtime() -> None:
    """Release every process-owned resource in reverse construction order."""

    global _runtime, _runtime_lock, _previous_filesystem_scan_recorder
    lock = _runtime_lock
    if lock is not None:
        async with lock:
            runtime = _runtime
            _runtime = None
            previous_recorder = _previous_filesystem_scan_recorder
            _previous_filesystem_scan_recorder = None
        _runtime_lock = None
    else:
        runtime = _runtime
        _runtime = None
        _runtime_lock = None
        previous_recorder = _previous_filesystem_scan_recorder
        _previous_filesystem_scan_recorder = None
    if previous_recorder is not None:
        configure_filesystem_scan_recorder(previous_recorder)
    if runtime is not None:
        await _close_worker_runtime(runtime)


async def _close_worker_runtime(runtime: ZhizhiWorkerRuntime) -> None:
    monitor_reporter = getattr(runtime, "monitor_reporter", None)
    if monitor_reporter is not None:
        await monitor_reporter.stop()
    lag_monitor = getattr(runtime, "lag_monitor", None)
    if lag_monitor is not None:
        await lag_monitor.stop()
    try:
        await runtime.media_store.close()
    finally:
        try:
            await runtime.db_engine.dispose()
        finally:
            set_runtime_temp_root_provider(None)
