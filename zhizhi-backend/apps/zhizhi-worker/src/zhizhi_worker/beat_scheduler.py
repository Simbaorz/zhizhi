"""Dynamic Celery Beat scheduler backed by zhizhi_platform_config."""

from __future__ import annotations

import logging
import time
from collections.abc import Callable
from typing import Any

from celery import schedules  # type: ignore[import-untyped]
from celery.beat import PersistentScheduler  # type: ignore[import-untyped]
from sqlalchemy.ext.asyncio import AsyncEngine, async_sessionmaker, create_async_engine

from gewu_core.apollo_config import load_settings_once
from gewu_core.config import BootstrapSettings, load_bootstrap_settings_as, load_settings
from gewu_core.database import build_async_engine_kwargs, resolve_async_db_url
from zhizhi_platform.platform_config import (
    MediaWorkspaceConfig,
    PlatformConfigProvider,
    PlatformConfigRepository,
    PlatformConfigSnapshot,
    SyncSchedulerConfig,
    clamp_platform_int,
)
from zhizhi_worker.loop import WorkerAsyncLoop
from zhizhi_worker.settings import ZhizhiWorkerBootstrapSettings, ZhizhiWorkerSettings

logger = logging.getLogger(__name__)

DEFAULT_BEAT_CONFIG_REFRESH_INTERVAL_SECONDS = 30.0
CLEANUP_SCHEDULE_KEY = "cleanup-chat-media"
SCENE_GIT_DISPATCH_SCHEDULE_KEY = "dispatch-due-scene-git-syncs"


def _initial_beat_platform_config(settings: ZhizhiWorkerSettings) -> PlatformConfigSnapshot:
    return PlatformConfigSnapshot(
        sync_scheduler=SyncSchedulerConfig(
            scene_git_dispatch_interval_seconds=clamp_platform_int(
                settings.celery.scene_git_dispatch_interval_seconds,
                minimum=10,
                maximum=3600,
                default=60,
            ),
        ),
        media_workspace=MediaWorkspaceConfig(
            media_cleanup_interval_seconds=clamp_platform_int(
                settings.media.cleanup_interval_seconds,
                minimum=60,
                maximum=24 * 60 * 60,
                default=3600,
            ),
        ),
    )


class BeatPlatformConfigLoader:
    """Lightweight DB-only platform config loader for Celery Beat (no worker runtime side effects)."""

    def __init__(
        self,
        *,
        bootstrap: BootstrapSettings | None = None,
        settings: ZhizhiWorkerSettings | None = None,
    ) -> None:
        self._bootstrap = bootstrap
        self._settings = settings
        self._loop = WorkerAsyncLoop(thread_name="zhizhi-beat-config")
        self._engine: AsyncEngine | None = None
        self._provider: PlatformConfigProvider | None = None
        self._closed = False

    def load_intervals(self) -> dict[str, int]:
        if self._closed:
            return {}
        return self._loop.run(self._load_intervals_async())

    async def _ensure_provider(self) -> PlatformConfigProvider | None:
        if self._provider is not None:
            return self._provider
        from zhizhi_worker.runtime import get_prepared_worker_settings

        prepared_bootstrap, prepared_settings = get_prepared_worker_settings()
        bootstrap = self._bootstrap or prepared_bootstrap or load_bootstrap_settings_as(
            ZhizhiWorkerBootstrapSettings
        )
        settings = self._settings or prepared_settings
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
        if not settings.db.enabled:
            return None
        db_url = resolve_async_db_url(settings.db, bootstrap.project_home)
        if not db_url:
            return None
        engine = create_async_engine(
            db_url,
            **build_async_engine_kwargs(settings.db, use_null_pool=True),
        )
        sessions = async_sessionmaker(engine, expire_on_commit=False)
        initial = _initial_beat_platform_config(settings)
        repo = PlatformConfigRepository(sessions)
        self._engine = engine
        self._provider = PlatformConfigProvider(
            lambda: repo.load(fallback=initial),
            initial=initial,
            cache_ttl_seconds=settings.runtime.platform_config_cache_ttl_seconds,
        )
        return self._provider

    async def _load_intervals_async(self) -> dict[str, int]:
        provider = await self._ensure_provider()
        if provider is None:
            return {}
        snapshot = await provider.get()
        return {
            CLEANUP_SCHEDULE_KEY: snapshot.media_workspace.media_cleanup_interval_seconds,
            SCENE_GIT_DISPATCH_SCHEDULE_KEY: (
                snapshot.sync_scheduler.scene_git_dispatch_interval_seconds
            ),
        }

    async def _dispose_async(self) -> None:
        engine = self._engine
        self._engine = None
        self._provider = None
        if engine is not None:
            await engine.dispose()

    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            if self._loop.is_running:
                self._loop.run(self._dispose_async())
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Failed to dispose Beat platform config engine exception_type=%s",
                type(exc).__name__,
            )
        finally:
            self._loop.shutdown()


def _current_run_every_seconds(entry: Any) -> float | None:
    sched = getattr(entry, "schedule", None)
    run_every = getattr(sched, "run_every", None)
    if run_every is None:
        return None
    total = getattr(run_every, "total_seconds", None)
    if callable(total):
        return float(total())
    try:
        return float(run_every)
    except (TypeError, ValueError):
        return None


class PlatformConfigBeatScheduler(PersistentScheduler):  # type: ignore[misc]
    """Celery Beat scheduler that hot-reloads periodic job intervals from global config."""

    def __init__(
        self,
        *args: Any,
        interval_loader: Callable[[], dict[str, int]] | None = None,
        config_refresh_interval_seconds: float = DEFAULT_BEAT_CONFIG_REFRESH_INTERVAL_SECONDS,
        clock: Callable[[], float] = time.monotonic,
        **kwargs: Any,
    ) -> None:
        self._owned_loader: BeatPlatformConfigLoader | None = None
        if interval_loader is None:
            self._owned_loader = BeatPlatformConfigLoader()
            self._interval_loader = self._owned_loader.load_intervals
        else:
            self._interval_loader = interval_loader
        self._config_refresh_interval_seconds = max(1.0, float(config_refresh_interval_seconds))
        self._clock = clock
        self._next_config_refresh_at = float("-inf")
        super().__init__(*args, **kwargs)

    def refresh_dynamic_schedules(self, *, force: bool = False) -> bool:
        """Refresh beat entries from platform config; return True if any interval changed."""

        now = self._clock()
        if not force and now < self._next_config_refresh_at:
            return False
        self._next_config_refresh_at = now + self._config_refresh_interval_seconds
        try:
            desired_intervals = self._interval_loader()
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Failed to refresh dynamic Beat schedules; keeping existing intervals "
                "exception_type=%s",
                type(exc).__name__,
            )
            return False
        changed = False
        current_schedule = self.schedule
        for entry_name, seconds in desired_intervals.items():
            if isinstance(seconds, bool) or not isinstance(seconds, (int, float)) or seconds <= 0:
                continue
            entry = current_schedule.get(entry_name)
            if entry is None:
                continue
            existing_seconds = _current_run_every_seconds(entry)
            if existing_seconds is not None and abs(existing_seconds - float(seconds)) < 1e-6:
                continue
            current_schedule[entry_name] = self.Entry(
                name=entry.name,
                task=entry.task,
                schedule=schedules.schedule(run_every=float(seconds)),
                args=entry.args,
                kwargs=entry.kwargs,
                options=entry.options,
                last_run_at=entry.last_run_at,
                total_run_count=entry.total_run_count,
                app=self.app,
            )
            changed = True
            logger.info(
                "Updated dynamic Beat schedule entry=%s old_interval=%s new_interval=%s",
                entry_name,
                existing_seconds,
                seconds,
            )
        if changed:
            self._heap = None
        return changed

    def tick(self, *args: Any, **kwargs: Any) -> float:
        self.refresh_dynamic_schedules()
        delay: float = super().tick(*args, **kwargs)
        return min(delay, self._config_refresh_interval_seconds)

    def close(self) -> None:
        try:
            if self._owned_loader is not None:
                self._owned_loader.close()
        finally:
            super().close()
