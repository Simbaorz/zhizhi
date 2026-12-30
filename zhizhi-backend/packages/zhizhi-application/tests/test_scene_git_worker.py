from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, cast

import pytest

from zhizhi_platform.git import (
    GitCheckoutRequest,
    GitCheckoutSnapshot,
    ManagedGitRepository,
    WorkspaceSceneGitConfig,
)
from zhizhi_platform.iam import AdminScopeRef, AdminScopeType
from zhizhi_platform.scene.git_worker import SceneGitWorkerService
from zhizhi_platform.workspace import WorkspaceSceneAsset


class _GitClient:
    def __init__(self, remote_commit: str) -> None:
        self.remote_commit = remote_commit
        self.checkout_count = 0

    async def resolve_commit(self, request: GitCheckoutRequest) -> str:
        return self.remote_commit

    @asynccontextmanager
    async def checkout_snapshot(
        self,
        request: GitCheckoutRequest,
    ) -> AsyncIterator[GitCheckoutSnapshot]:
        self.checkout_count += 1
        yield GitCheckoutSnapshot(
            commit_sha=self.remote_commit,
            content_path=Path("stage"),
        )


class _WorkspaceRepository:
    max_scene_package_bytes = 500 * 1024 * 1024

    def __init__(self, existing_directory: Path | None) -> None:
        self.existing_directory = existing_directory
        self.replace_count = 0

    async def resolve_managed_directory_async(
        self,
        scope: AdminScopeRef,
        path: str,
    ) -> Path | None:
        return self.existing_directory

    @asynccontextmanager
    async def serialize_mutation(self, scope: AdminScopeRef) -> AsyncIterator[None]:
        yield

    async def replace_directory_from_path_async(
        self,
        scope: AdminScopeRef,
        path: str,
        source_path: Path,
    ) -> None:
        self.replace_count += 1


class _JobRepository:
    def __init__(self) -> None:
        self.progress: list[tuple[int, str]] = []

    async def update_progress(
        self,
        job_id: str,
        *,
        progress: int,
        message: str,
    ) -> None:
        self.progress.append((progress, message))


class _AssetRepository:
    def __init__(self, asset: WorkspaceSceneAsset | None) -> None:
        self.asset = asset

    async def get_scene(
        self,
        *,
        tenant_id: str,
        scope_type: str,
        owner_user_id: str | None,
        asset_key: str,
    ) -> WorkspaceSceneAsset | None:
        return self.asset


class _SceneGitRepository:
    def __init__(self, config: WorkspaceSceneGitConfig | None) -> None:
        self.config = config

    async def get_config(
        self,
        *,
        tenant_id: str,
        scope_type: str,
        owner_user_id: str | None,
        scene_asset_key: str,
    ) -> WorkspaceSceneGitConfig | None:
        return self.config


def _service(
    git_client: _GitClient,
    workspace_repository: _WorkspaceRepository,
    job_repository: _JobRepository,
    *,
    asset_repository: _AssetRepository | None = None,
    scene_git_repository: _SceneGitRepository | None = None,
) -> SceneGitWorkerService:
    unused = cast(Any, object())
    return SceneGitWorkerService(
        git_repository=unused,
        git_client=cast(Any, git_client),
        credential_cipher=unused,
        org_repository=unused,
        workspace_repository=cast(Any, workspace_repository),
        asset_repository=cast(Any, asset_repository if asset_repository is not None else unused),
        scene_git_repository=cast(
            Any, scene_git_repository if scene_git_repository is not None else unused
        ),
        job_repository=cast(Any, job_repository),
    )


async def _sync_snapshot(
    *,
    last_commit_sha: str,
    existing_directory: Path | None,
    post_checkout_asset: WorkspaceSceneAsset | None = ...,  # type: ignore[assignment]
    post_checkout_config: WorkspaceSceneGitConfig | None = ...,  # type: ignore[assignment]
) -> tuple[str, bool, _GitClient, _WorkspaceRepository, _JobRepository]:
    git_client = _GitClient("a" * 40)
    workspace_repository = _WorkspaceRepository(existing_directory)
    job_repository = _JobRepository()
    asset = WorkspaceSceneAsset(
        tenant_id="tenant-1",
        scope_type="tenant",
        asset_key="scene-1",
        name="git-scene",
        source="git",
    )
    config = WorkspaceSceneGitConfig(
        tenant_id="tenant-1",
        scope_type="tenant",
        scene_asset_key="scene-1",
        git_repository_id="repository-1",
        branch="main",
        last_commit_sha=last_commit_sha,
    )
    asset_repo = _AssetRepository(asset if post_checkout_asset is ... else post_checkout_asset)
    config_repo = _SceneGitRepository(
        config if post_checkout_config is ... else post_checkout_config
    )
    commit_sha, applied = await _service(
        git_client,
        workspace_repository,
        job_repository,
        asset_repository=asset_repo,
        scene_git_repository=config_repo,
    )._sync_snapshot(
        asset,
        config,
        ManagedGitRepository(
            alias="repository-1",
            repo_url="https://git.example.com/group/repository.git",
            default_branch="main",
        ),
        AdminScopeRef(
            scope_type=AdminScopeType.TENANT,
            scope_tenant_id="tenant-1",
            scope_tenant_storage_key="tenant-storage-1",
        ),
        "job-1",
    )
    return commit_sha, applied, git_client, workspace_repository, job_repository


@pytest.mark.asyncio
async def test_scene_git_sync_skips_checkout_when_commit_and_directory_are_unchanged(
    tmp_path: Path,
) -> None:
    commit_sha, applied, git_client, workspace_repository, job_repository = await _sync_snapshot(
        last_commit_sha="a" * 40,
        existing_directory=tmp_path / "git-scene",
    )

    assert commit_sha == "a" * 40
    assert applied is True
    assert git_client.checkout_count == 0
    assert workspace_repository.replace_count == 0
    assert job_repository.progress[-1] == (95, "远端提交未变化，跳过 Scene 内容替换")


@pytest.mark.asyncio
async def test_scene_git_sync_restores_missing_directory_for_unchanged_commit() -> None:
    _commit_sha, applied, git_client, workspace_repository, _job_repository = await _sync_snapshot(
        last_commit_sha="a" * 40,
        existing_directory=None,
    )

    assert applied is True
    assert git_client.checkout_count == 1
    assert workspace_repository.replace_count == 1


@pytest.mark.asyncio
async def test_scene_git_sync_aborts_replace_when_scene_deleted_mid_checkout() -> None:
    _commit_sha, applied, git_client, workspace_repository, _job_repository = await _sync_snapshot(
        last_commit_sha="",
        existing_directory=None,
        post_checkout_asset=None,
    )

    assert applied is False
    assert git_client.checkout_count == 1
    assert workspace_repository.replace_count == 0


@pytest.mark.asyncio
async def test_execute_reports_distinct_message_when_sync_skipped_due_to_config_change() -> None:
    from zhizhi_platform.workspace.background_jobs import BackgroundJob

    git_client = _GitClient("b" * 40)
    workspace_repository = _WorkspaceRepository(None)
    asset = WorkspaceSceneAsset(
        tenant_id="tenant-1",
        scope_type="tenant",
        asset_key="scene-1",
        name="git-scene",
        source="git",
    )
    initial_config = WorkspaceSceneGitConfig(
        tenant_id="tenant-1",
        scope_type="tenant",
        scene_asset_key="scene-1",
        git_repository_id="repository-1",
        branch="main",
        last_commit_sha="",
    )
    changed_config = initial_config.model_copy(update={"branch": "release"})

    class _ChangingConfigRepo:
        def __init__(self) -> None:
            self.calls = 0

        async def get_config(self, **_kwargs: Any) -> WorkspaceSceneGitConfig | None:
            self.calls += 1
            return initial_config if self.calls == 1 else changed_config

    class _GitRepo:
        async def get_repository(self, repo_id: str) -> ManagedGitRepository | None:
            return ManagedGitRepository(
                id=repo_id,
                alias="repository-1",
                repo_url="https://git.example.com/group/repository.git",
                default_branch="main",
                status="active",
            )

        async def get_entitlement_by_scope_repository(self, **_kwargs: Any) -> object:
            return type("Ent", (), {"status": "active"})()

    class _ExecJobRepo(_JobRepository):
        def __init__(self) -> None:
            super().__init__()
            self.succeeded: list[tuple[str, str]] = []

        async def mark_running(self, job_id: str, *, message: str) -> BackgroundJob:
            return BackgroundJob(
                job_id=job_id,
                job_type="scene_git_sync",
                status="running",
                trigger_type="manual",
                target_type="scene",
                target_id="scene-1",
                payload={
                    "tenant_id": "tenant-1",
                    "tenant_storage_key": "tenant-storage-1",
                    "scope_type": "tenant",
                },
            )

        async def mark_succeeded(self, job_id: str, *, message: str) -> None:
            self.succeeded.append((job_id, message))

    job_repo = _ExecJobRepo()
    service = SceneGitWorkerService(
        git_repository=cast(Any, _GitRepo()),
        git_client=cast(Any, git_client),
        credential_cipher=cast(Any, object()),
        org_repository=cast(Any, object()),
        workspace_repository=cast(Any, workspace_repository),
        asset_repository=cast(Any, _AssetRepository(asset)),
        scene_git_repository=cast(Any, _ChangingConfigRepo()),
        job_repository=cast(Any, job_repo),
    )

    await service.execute("job-skip-1")
    assert job_repo.succeeded == [("job-skip-1", "同步已跳过：配置已变更")]


@pytest.mark.asyncio
async def test_dispatch_due_releases_created_job_and_continues_when_prepare_fails() -> None:
    from datetime import UTC, datetime

    from zhizhi_platform.workspace.background_jobs import BackgroundJob

    cfg_fail = WorkspaceSceneGitConfig(
        tenant_id="tenant-1",
        scope_type="tenant",
        scene_asset_key="scene-fail",
        git_repository_id="repo-1",
        branch="main",
        auto_sync_enabled=True,
        daily_sync_time="02:00",
        timezone="UTC",
    )
    cfg_ok = WorkspaceSceneGitConfig(
        tenant_id="tenant-1",
        scope_type="tenant",
        scene_asset_key="scene-ok",
        git_repository_id="repo-1",
        branch="main",
        auto_sync_enabled=True,
        daily_sync_time="02:00",
        timezone="UTC",
    )

    class _DispatchAssetRepo:
        async def get_scene(self, *, asset_key: str, **_kwargs: Any) -> WorkspaceSceneAsset:
            return WorkspaceSceneAsset(
                tenant_id="tenant-1",
                scope_type="tenant",
                asset_key=asset_key,
                name=asset_key,
                source="git",
            )

    class _DispatchOrgRepo:
        async def hydrate_scope(self, scope: AdminScopeRef) -> AdminScopeRef:
            return scope.model_copy(update={"scope_tenant_storage_key": "tenant-storage-1"})

    class _DispatchSceneGitRepo:
        async def list_due_auto_sync_configs(self, **_kwargs: Any) -> list[WorkspaceSceneGitConfig]:
            return [cfg_fail, cfg_ok]

        async def update_sync_result(self, *, scene_asset_key: str, **_kwargs: Any) -> None:
            if scene_asset_key == "scene-fail":
                raise RuntimeError("db unavailable for scene-fail")

    class _DispatchJobRepo:
        def __init__(self) -> None:
            self.created: list[BackgroundJob] = []
            self.failed: list[tuple[str, tuple[str, ...]]] = []
            self.celery_ids: list[tuple[str, str]] = []

        async def create_or_get_active_job(
            self, job: BackgroundJob
        ) -> tuple[BackgroundJob, bool]:
            self.created.append(job)
            return job, True

        async def mark_failed(
            self,
            job_id: str,
            *,
            message: str,
            error: str,
            allowed_statuses: tuple[str, ...] = (),
        ) -> None:
            self.failed.append((job_id, allowed_statuses))

        async def set_celery_task_id(self, job_id: str, task_id: str) -> None:
            self.celery_ids.append((job_id, task_id))

    job_repo = _DispatchJobRepo()
    service = SceneGitWorkerService(
        git_repository=cast(Any, object()),
        git_client=cast(Any, object()),
        credential_cipher=cast(Any, object()),
        org_repository=cast(Any, _DispatchOrgRepo()),
        workspace_repository=cast(Any, object()),
        asset_repository=cast(Any, _DispatchAssetRepo()),
        scene_git_repository=cast(Any, _DispatchSceneGitRepo()),
        job_repository=cast(Any, job_repo),
    )
    enqueued: list[str] = []

    async def enqueue(job_id: str) -> str:
        enqueued.append(job_id)
        return f"task-{job_id}"

    dispatched = await service.dispatch_due(
        enqueue,
        now=datetime(2026, 4, 1, 3, 0, tzinfo=UTC),
    )

    assert len(job_repo.created) == 2
    # Failed scene's created job was marked failed with allowed_statuses=('queued',) to release active_key
    assert job_repo.failed == [(job_repo.created[0].job_id, ("queued",))]
    # Second due scene was still dispatched despite first scene's fallback update_sync_result also failing
    assert dispatched == [job_repo.created[1].job_id]
    assert enqueued == [job_repo.created[1].job_id]
