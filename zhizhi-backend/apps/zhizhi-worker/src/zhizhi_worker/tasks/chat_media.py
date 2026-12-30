"""Celery task for Runtime attachment lifecycle cleanup."""

from __future__ import annotations

from zhizhi_worker.runtime import get_worker_runtime, run_worker_coroutine


def cleanup_chat_media_job() -> dict[str, int]:
    """Delete one bounded batch of expired chat attachment objects."""

    return run_worker_coroutine(_cleanup_chat_media_job())


async def _cleanup_chat_media_job() -> dict[str, int]:
    from zhizhi_worker.runtime import update_worker_scheduled_intervals

    runtime = await get_worker_runtime()
    provider = getattr(runtime, "platform_config_provider", None)
    if provider is not None:
        config = await provider.get()
        update_worker_scheduled_intervals(
            cleanup_interval_seconds=config.media_workspace.media_cleanup_interval_seconds,
            scene_git_dispatch_interval_seconds=(
                config.sync_scheduler.scene_git_dispatch_interval_seconds
            ),
        )
        result = await runtime.attachment_cleanup.cleanup(
            pending_ttl_hours=config.media_workspace.pending_attachment_ttl_hours
        )
    else:
        result = await runtime.attachment_cleanup.cleanup()
    return result.model_dump(mode="json")
