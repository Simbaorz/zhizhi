"""Celery tasks for 致知 Scene Git synchronization."""

from __future__ import annotations

import asyncio
import logging
from importlib import import_module
from typing import Any

from gewu_core.blocking import run_external_task
from zhizhi_worker.runtime import get_worker_runtime, run_worker_coroutine

logger = logging.getLogger(__name__)
SCENE_GIT_SYNC_TASK = "zhizhi.scene_git.sync"
SCENE_GIT_DISPATCH_TASK = "zhizhi.scene_git.dispatch_due_syncs"


def sync_scene_git_job(job_id: str) -> None:
    """Execute one persisted Scene Git synchronization job."""

    run_worker_coroutine(_sync_scene_git_job(job_id))


def dispatch_due_scene_git_syncs_job() -> list[str]:
    """Dispatch all currently due automatic Scene Git jobs."""

    return run_worker_coroutine(_dispatch_due_scene_git_syncs_job())


async def _sync_scene_git_job(job_id: str) -> None:
    runtime = await get_worker_runtime()
    service = runtime.scene_git_sync_service
    if service is None:
        raise RuntimeError("Scene Git worker service is not configured.")
    provider = getattr(runtime, "platform_config_provider", None)
    if provider is not None:
        await provider.get()
    await service.execute(job_id)


async def _dispatch_due_scene_git_syncs_job() -> list[str]:
    from gewu_core.file_tasks import run_file_task
    from zhizhi_platform.git import cleanup_stale_scene_git_workspaces
    from zhizhi_platform.workspace.adapters.mysql.background_jobs import (
        MysqlBackgroundJobRepository,
    )
    from zhizhi_worker.runtime import (
        _recover_stale_scene_git_jobs,
        update_worker_scheduled_intervals,
    )

    runtime = await get_worker_runtime()
    service = runtime.scene_git_sync_service
    if service is None:
        raise RuntimeError("Scene Git worker service is not configured.")
    provider = getattr(runtime, "platform_config_provider", None)
    if provider is not None:
        config = await provider.get()
        update_worker_scheduled_intervals(
            cleanup_interval_seconds=config.media_workspace.media_cleanup_interval_seconds,
            scene_git_dispatch_interval_seconds=(
                config.sync_scheduler.scene_git_dispatch_interval_seconds
            ),
        )
    time_limit_seconds = getattr(
        getattr(getattr(runtime, "settings", None), "celery", None),
        "scene_git_time_limit_seconds",
        None,
    )
    sessions = getattr(runtime, "sessions", None)
    if isinstance(time_limit_seconds, int) and time_limit_seconds >= 1:
        try:
            await run_file_task(
                cleanup_stale_scene_git_workspaces,
                older_than_seconds=time_limit_seconds,
                wait_on_cancel=True,
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "Stale Scene Git workspace cleanup failed; continuing dispatch exception_type=%s",
                type(exc).__name__,
            )
        if sessions is not None:
            try:
                await _recover_stale_scene_git_jobs(
                    MysqlBackgroundJobRepository(sessions),
                    time_limit_seconds=time_limit_seconds,
                )
            except Exception as exc:  # noqa: BLE001
                logger.warning(
                    "Stale Scene Git job recovery failed; continuing dispatch exception_type=%s",
                    type(exc).__name__,
                )

    async def enqueue(job_id: str) -> str:
        return await publish_scene_git_sync_task(
            job_id,
            queue=runtime.settings.celery.scene_git_queue,
            timeout_seconds=runtime.settings.celery.publish_timeout_seconds,
        )

    return await service.dispatch_due(enqueue)


async def publish_scene_git_sync_task(
    job_id: str,
    *,
    queue: str,
    timeout_seconds: float,
) -> str:
    """Publish one worker task through Celery's current configured application."""

    current_app: Any = import_module("celery").current_app

    def publish() -> str:
        result = current_app.send_task(
            SCENE_GIT_SYNC_TASK,
            args=(job_id,),
            queue=queue,
            retry=False,
        )
        return str(result.id)

    async with asyncio.timeout(timeout_seconds):
        return await run_external_task(publish)
