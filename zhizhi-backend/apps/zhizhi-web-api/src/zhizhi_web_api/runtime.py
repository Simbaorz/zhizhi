"""Composition root for the 致知 Web API process."""

from __future__ import annotations

import logging
from typing import Any, cast

import httpx
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from gewu_agent_runtime import AgentRuntime, ImagePayloadManager, initialize_context_token_encodings
from gewu_agent_runtime.adapters.llm import DefaultProviderChatModelFactory
from gewu_agent_runtime.adapters.mysql import SqlAlchemyRuntimeStore
from gewu_agent_runtime.adapters.redis import RedisRunLease, RedisStateCache
from gewu_agent_runtime.compaction import CompactionPolicy, MicroCompactPolicy
from gewu_agent_runtime.subagents import SubAgentExecutor
from gewu_core import ConfiguredJsonSecretCipher
from gewu_core.apollo_config import load_settings_once
from gewu_core.config import (
    ApolloBootstrapSettings,
    BootstrapSettings,
    load_settings,
)
from gewu_core.database import DatabaseRuntime
from gewu_core.http import HttpInfrastructureRuntime
from gewu_core.redis import RedisClient
from gewu_core.runtime_health import RuntimeReadinessSnapshot
from zhizhi import (
    AgentWorkbenchService,
    MysqlSharedAssetRepository,
    ZhizhiRuntimeProvider,
)
from zhizhi.runtime_capabilities import ZhizhiCapabilityResolver
from zhizhi.shared_catalogs import SharedCatalogs
from zhizhi.title_generation import ConversationTitleCoordinator
from zhizhi_platform import (
    ZhizhiModelBindingResolver,
    resolve_instance_namespace,
    should_auto_create_schema,
    should_enforce_strong_secrets,
)
from zhizhi_platform.adapters import build_zhizhi_chat_media_store
from zhizhi_platform.adapters.filesystem import (
    ZhizhiFilesystemWorkspaceBackendFactory,
)
from zhizhi_platform.adapters.mysql import (
    MysqlModelRuntimeRepository,
)
from zhizhi_platform.agents.repository import load_agent_snapshot, resolve_default_agent_id
from zhizhi_platform.agents.snapshot import AgentSnapshotStore
from zhizhi_platform.chat_media import ZhizhiChatMediaStore
from zhizhi_platform.data_source.mcp_client import DataMcpClient
from zhizhi_platform.data_source.repository import DataSourceRepository
from zhizhi_platform.data_source.resolution import DataSourceResolver
from zhizhi_platform.iam.adapters.mysql import MysqlOrganizationDirectory
from zhizhi_platform.llm import ConfiguredLLMCredentialCipher
from zhizhi_platform.llm.capability import ZhizhiModelCapabilityBuilder
from zhizhi_platform.mcp.client import McpRemoteClient
from zhizhi_platform.mcp.repository import McpRepository
from zhizhi_platform.mcp.runtime import ManagedMcpRuntime
from zhizhi_platform.platform_config import (
    DEFAULT_PLATFORM_CONFIG_CACHE_TTL_SECONDS,
    ContextCompactionConfig,
    ConversationRuntimeConfig,
    MediaWorkspaceConfig,
    PlatformConfigProvider,
    PlatformConfigRepository,
    PlatformConfigSnapshot,
    SyncSchedulerConfig,
    clamp_platform_int,
)
from zhizhi_platform.prompt_management.presets import seed_prompt_presets
from zhizhi_platform.resource_access.repository import ResourceAccessRepository
from zhizhi_platform.runtime_monitor import (
    RuntimeInstanceMetrics,
    RuntimeMonitorReporter,
    collect_blocking_lanes,
    collect_db_pool_metrics,
    collect_event_loop_metrics,
    collect_http_io_metrics,
    collect_httpx_pool_metrics,
    collect_image_budget_metrics,
    collect_logging_queue_metrics,
    collect_mcp_pool_metrics,
    collect_mcp_response_budget,
    collect_process_metrics,
    make_admission_metrics,
)
from zhizhi_platform.schema import ensure_schema
from zhizhi_platform.security import validate_storage_secret
from zhizhi_platform.turn_feedback import MysqlTurnFeedbackRepository, seed_turn_feedback_options
from zhizhi_platform.workspace import resolve_workspace_storage_root
from zhizhi_web_api.mysql_scope import MysqlAgentScopeResolver
from zhizhi_web_api.run_streams import RedisRunEventStreamStore, TurnStreamManager
from zhizhi_web_api.settings import WebApiSettings
from zhizhi_web_api.slash_catalog import MysqlSlashCatalog

logger = logging.getLogger(__name__)
SUBSCRIBER_ID = "zhizhi"


def _initial_platform_config_from_settings(settings: Any) -> PlatformConfigSnapshot:
    agent = getattr(settings, "agent", None)
    media = getattr(settings, "media", None)
    workspace = getattr(settings, "workspace", None)
    if agent is not None:
        hard_limit = clamp_platform_int(
            getattr(agent, "full_compaction_hard_limit_percent", 90),
            minimum=2,
            maximum=100,
            default=90,
        )
        trigger = clamp_platform_int(
            getattr(agent, "full_compaction_trigger_percent", 75),
            minimum=2,
            maximum=min(99, hard_limit),
            default=min(75, hard_limit),
        )
        target = clamp_platform_int(
            getattr(agent, "full_compaction_target_percent", 50),
            minimum=1,
            maximum=min(98, trigger - 1),
            default=min(50, trigger - 1),
        )
        context_compaction = ContextCompactionConfig(
            full_compaction_enabled=bool(getattr(agent, "full_compaction_enabled", True)),
            full_compaction_wall_time_seconds=clamp_platform_int(
                getattr(agent, "full_compaction_wall_time_seconds", 180),
                minimum=30,
                maximum=900,
                default=180,
            ),
            full_compaction_trigger_percent=trigger,
            full_compaction_target_percent=target,
            full_compaction_hard_limit_percent=hard_limit,
            full_compaction_max_output_tokens=clamp_platform_int(
                getattr(agent, "full_compaction_max_output_tokens", 4096),
                minimum=512,
                maximum=16384,
                default=4096,
            ),
            micro_compact_keep_recent_tool_results=clamp_platform_int(
                getattr(agent, "micro_compact_keep_recent_tool_results", 5),
                minimum=0,
                maximum=50,
                default=5,
            ),
        )
    else:
        context_compaction = ContextCompactionConfig()

    return PlatformConfigSnapshot(
        context_compaction=context_compaction,
        conversation_runtime=ConversationRuntimeConfig(
            ask_user_timeout_seconds=clamp_platform_int(
                getattr(agent, "ask_user_timeout_seconds", 300) if agent is not None else 300,
                minimum=30,
                maximum=3600,
                default=300,
            ),
            run_lease_ttl_seconds=clamp_platform_int(
                getattr(agent, "run_lease_ttl_seconds", 300) if agent is not None else 300,
                minimum=30,
                maximum=3600,
                default=300,
            ),
            pending_ask_cleanup_interval_seconds=clamp_platform_int(
                getattr(agent, "pending_ask_cleanup_interval_seconds", 60)
                if agent is not None
                else 60,
                minimum=60,
                maximum=3600,
                default=60,
            ),
            state_cache_ttl_seconds=clamp_platform_int(
                getattr(agent, "state_cache_ttl_seconds", 24 * 60 * 60)
                if agent is not None
                else 24 * 60 * 60,
                minimum=60,
                maximum=7 * 24 * 60 * 60,
                default=24 * 60 * 60,
            ),
            snapshot_refresh_interval_seconds=clamp_platform_int(
                getattr(agent, "agent_snapshot_refresh_interval_seconds", 300)
                if agent is not None
                else 300,
                minimum=0,
                maximum=24 * 60 * 60,
                default=300,
            ),
            business_data_max_tool_result_bytes=clamp_platform_int(
                getattr(agent, "business_data_max_tool_result_bytes", 512 * 1024)
                if agent is not None
                else 512 * 1024,
                minimum=2048,
                maximum=16 * 1024 * 1024,
                default=512 * 1024,
            ),
        ),
        sync_scheduler=SyncSchedulerConfig(
            mcp_validate_output_schema=(
                bool(getattr(agent, "mcp_validate_output_schema", False))
                if agent is not None
                else False
            ),
        ),
        media_workspace=MediaWorkspaceConfig(
            max_image_bytes=clamp_platform_int(
                media.max_image_bytes if media is not None else 5 * 1024 * 1024,
                minimum=1024,
                maximum=50 * 1024 * 1024,
                default=5 * 1024 * 1024,
            ),
            max_images_per_message=clamp_platform_int(
                media.max_images_per_message if media is not None else 4,
                minimum=1,
                maximum=20,
                default=4,
            ),
            pending_attachment_ttl_hours=clamp_platform_int(
                media.pending_attachment_ttl_hours if media is not None else 24,
                minimum=1,
                maximum=720,
                default=24,
            ),
            media_cleanup_interval_seconds=clamp_platform_int(
                media.cleanup_interval_seconds if media is not None else 3600,
                minimum=60,
                maximum=24 * 60 * 60,
                default=3600,
            ),
            workspace_max_file_bytes=clamp_platform_int(
                workspace.max_file_bytes if workspace is not None else 5 * 1024 * 1024,
                minimum=1024,
                maximum=100 * 1024 * 1024,
                default=5 * 1024 * 1024,
            ),
            workspace_max_skill_package_bytes=clamp_platform_int(
                workspace.max_skill_package_bytes if workspace is not None else 50 * 1024 * 1024,
                minimum=1024 * 1024,
                maximum=500 * 1024 * 1024,
                default=50 * 1024 * 1024,
            ),
            workspace_max_scene_package_bytes=clamp_platform_int(
                workspace.max_scene_package_bytes if workspace is not None else 500 * 1024 * 1024,
                minimum=1024 * 1024,
                maximum=2 * 1024 * 1024 * 1024,
                default=500 * 1024 * 1024,
            ),
            workspace_max_listing_entries=clamp_platform_int(
                workspace.max_listing_entries if workspace is not None else 1000,
                minimum=10,
                maximum=20000,
                default=1000,
            ),
        ),
    )


class ZhizhiApiRuntime:
    """Own all process resources for the 致知 Web API."""

    def __init__(
        self,
        bootstrap: BootstrapSettings,
        *,
        settings: WebApiSettings | None = None,
    ) -> None:
        self.bootstrap = bootstrap
        self.settings = settings
        self._database: DatabaseRuntime | None = None
        self._http: HttpInfrastructureRuntime | None = None
        self._redis: RedisClient | None = None
        self._http_client: httpx.AsyncClient | None = None
        self._model_factory: DefaultProviderChatModelFactory | None = None
        self._agent_runtime: AgentRuntime | None = None
        self._image_payload_manager: ImagePayloadManager | None = None
        self._media_store: ZhizhiChatMediaStore | None = None
        self._data_mcp_client: DataMcpClient | None = None
        self._mcp_remote_client: McpRemoteClient | None = None
        self._agent_snapshot_store: AgentSnapshotStore | None = None
        self._title_coordinator: ConversationTitleCoordinator | None = None
        self._monitor_reporter: RuntimeMonitorReporter | None = None
        self._app_state: Any = None
        self.platform_config_provider: PlatformConfigProvider | None = None
        self.turn_stream_manager: TurnStreamManager | None = None
        self.service: AgentWorkbenchService | None = None
        self.catalog: MysqlSlashCatalog | None = None
        self._started = False

    def attach_app_state(self, app_state: Any) -> None:
        self._app_state = app_state

    async def startup(self) -> None:
        if self._started:
            return
        settings = self.settings
        if settings is None:
            if isinstance(self.bootstrap, ApolloBootstrapSettings):
                settings = await load_settings_once(
                    WebApiSettings,
                    self.bootstrap,
                    required_paths=("redis.connection", "workspace.storage_root"),
                )
            else:
                settings = load_settings(
                    WebApiSettings,
                    self.bootstrap,
                    required_paths=("redis.connection", "workspace.storage_root"),
                )
        self.settings = settings
        try:
            await self._startup_components(settings)
        except BaseException:
            await self.shutdown()
            raise

    async def _startup_components(self, settings: WebApiSettings) -> None:
        """Build process resources after settings have been resolved."""

        self._http = HttpInfrastructureRuntime(self.bootstrap, settings=settings)
        await self._http.startup()  # noqa
        await initialize_context_token_encodings(
            require_complete_cache=bool(
                getattr(self.bootstrap, "require_complete_context_token_cache", False)
            )
        )
        enforce_strong = should_enforce_strong_secrets(self.bootstrap)
        validate_storage_secret(
            settings.storage_encryption,
            enforce_strong_secrets=enforce_strong,
        )
        if enforce_strong:
            svc_token = settings.agent.service_auth_token.get_secret_value().strip()
            if len(svc_token) < 16:
                raise ValueError(
                    "agent.service_auth_token must be configured (at least 16 chars) "
                    "when strong secrets are enforced."
                )
        self._database = DatabaseRuntime(settings.db, self.bootstrap.project_home)
        await self._database.startup()  # noqa
        engine = self._database.engine  # noqa
        sessions = self._database.sessions  # noqa
        if engine is None or sessions is None:
            raise RuntimeError("Database dependencies were not initialized.")
        await ensure_schema(
            engine,
            auto_create=should_auto_create_schema(self.bootstrap),
        )
        await seed_prompt_presets(sessions)
        await seed_turn_feedback_options(sessions)

        runtime_settings = getattr(settings, "runtime", None)
        cache_ttl_seconds = float(
            getattr(
                runtime_settings,
                "platform_config_cache_ttl_seconds",
                DEFAULT_PLATFORM_CONFIG_CACHE_TTL_SECONDS,
            )
        )
        initial_platform_config = _initial_platform_config_from_settings(settings)
        platform_config_repo = PlatformConfigRepository(sessions)
        platform_config_provider = PlatformConfigProvider(
            lambda: platform_config_repo.load(fallback=initial_platform_config),
            initial=initial_platform_config,
            cache_ttl_seconds=cache_ttl_seconds,
        )
        await platform_config_provider.get(force_refresh=True)
        self.platform_config_provider = platform_config_provider

        async def _load_snapshot_interval() -> float:
            snapshot = await platform_config_provider.get()
            return float(snapshot.conversation_runtime.snapshot_refresh_interval_seconds)

        initial_snapshot = await load_agent_snapshot(sessions, validate=False)
        self._agent_snapshot_store = AgentSnapshotStore(
            initial_snapshot,
            loader=lambda: load_agent_snapshot(sessions, validate=False),
            refresh_interval_seconds=settings.agent.agent_snapshot_refresh_interval_seconds,
            interval_provider=_load_snapshot_interval,
        )

        self._redis = RedisClient(settings.redis)
        await self._redis.initialize()  # noqa
        self._compose(engine, sessions, settings)
        assert self._agent_runtime is not None
        self._agent_runtime.start()
        await self._agent_snapshot_store.start()

        self._started = True
        if settings.agent.runtime_monitor_interval_seconds > 0:
            self._monitor_reporter = RuntimeMonitorReporter(
                sessions,
                service_name="web-api",
                metrics_provider=self._collect_monitor_metrics,
                readiness_provider=self.readiness_snapshot,
                db_engine=engine,
                interval_seconds=settings.agent.runtime_monitor_interval_seconds,
            )
            await self._monitor_reporter.start()

    def readiness_snapshot(self) -> RuntimeReadinessSnapshot:
        if not self._started or self._http is None or self.service is None or self.catalog is None:
            return RuntimeReadinessSnapshot(ready=False, reasons=("process_not_started",))
        snapshot = self._http.readiness_snapshot()
        reasons = list(snapshot.reasons)
        if self._database is None or not self._database.started:
            reasons.append("database_not_started")
        if self._redis is None or not self._redis.initialized:
            reasons.append("redis_not_started")
        return RuntimeReadinessSnapshot(ready=not reasons, reasons=tuple(reasons))

    async def _collect_monitor_metrics(self) -> RuntimeInstanceMetrics:
        started_mono = (
            self._monitor_reporter.started_monotonic if self._monitor_reporter is not None else 0.0
        )
        settings = self.settings
        snapshot_version = (
            self._agent_snapshot_store.current.version
            if self._agent_snapshot_store is not None
            else ""
        )
        agent_turns = None
        if self._agent_runtime is not None and settings is not None:
            stats = await self._agent_runtime.admission_stats()
            agent_turns = make_admission_metrics(
                stats,
                capacity=settings.agent.max_concurrent_turns_per_process,
                queue_capacity=settings.agent.queue_capacity,
            )
        http_io, memory_budgets = (
            await collect_http_io_metrics(
                self._app_state,
                upload_settings=settings.blocking_io.upload,
                download_settings=settings.blocking_io.download,
            )
            if settings is not None
            else ({}, {})
        )
        memory_budgets.update(collect_image_budget_metrics(self._image_payload_manager))
        mcp_budget = collect_mcp_response_budget(self._mcp_remote_client)
        if mcp_budget is not None:
            memory_budgets["mcp_response"] = mcp_budget

        outbound_pools = {}
        if self._http_client is not None and settings is not None:
            outbound_pools["llm_provider"] = collect_httpx_pool_metrics(
                self._http_client,
                max_connections=settings.outbound_http.max_connections,
                max_keepalive_connections=settings.outbound_http.max_keepalive_connections,
            )
        if self._mcp_remote_client is not None:
            outbound_pools["mcp_remote"] = collect_mcp_pool_metrics(self._mcp_remote_client)

        return RuntimeInstanceMetrics(
            process=collect_process_metrics(started_mono),
            event_loop=collect_event_loop_metrics(
                self._http.event_loop_lag_snapshot() if self._http is not None else None
            ),
            db_pool=collect_db_pool_metrics(
                self._database.engine if self._database is not None else None,
                settings.db if settings is not None else None,
            ),
            blocking_lanes=collect_blocking_lanes(include_filesystem=True),
            logging_queue=collect_logging_queue_metrics(),
            agent_turns=agent_turns,
            memory_budgets=memory_budgets,
            http_io=http_io,
            outbound_http_pools=outbound_pools,
            agent_snapshot_version=snapshot_version,
        )

    def _compose(
        self,
        engine: Any,
        sessions: async_sessionmaker[AsyncSession],
        settings: WebApiSettings,
    ) -> None:
        platform_config_provider = self.platform_config_provider
        if platform_config_provider is None:
            runtime_settings = getattr(settings, "runtime", None)
            cache_ttl_seconds = float(
                getattr(
                    runtime_settings,
                    "platform_config_cache_ttl_seconds",
                    DEFAULT_PLATFORM_CONFIG_CACHE_TTL_SECONDS,
                )
            )
            initial_platform_config = _initial_platform_config_from_settings(settings)
            platform_config_repo = PlatformConfigRepository(sessions)
            platform_config_provider = PlatformConfigProvider(
                lambda: platform_config_repo.load(fallback=initial_platform_config),
                initial=initial_platform_config,
                cache_ttl_seconds=cache_ttl_seconds,
            )
            self.platform_config_provider = platform_config_provider
        workspace_root = resolve_workspace_storage_root(
            settings.workspace.storage_root, self.bootstrap.project_home
        )
        workspace_backends = ZhizhiFilesystemWorkspaceBackendFactory(
            workspace_root,
            max_file_bytes=settings.workspace.max_file_bytes,
            max_file_bytes_provider=lambda: (
                platform_config_provider.cached().media_workspace.workspace_max_file_bytes
            ),
        )
        self._http_client = _build_http_client(settings)
        self._model_factory = DefaultProviderChatModelFactory(http_client=self._http_client)
        organization_directory = MysqlOrganizationDirectory(sessions)
        model_repository = MysqlModelRuntimeRepository(sessions, organization_directory)
        model_resolver = ZhizhiModelBindingResolver(
            model_repository,
            ZhizhiModelCapabilityBuilder(
                model_repository,
                self._model_factory,  # noqa
                ConfiguredLLMCredentialCipher(settings.storage_encryption.key),
                compaction_max_output_tokens_provider=lambda: (
                    platform_config_provider.cached().context_compaction.full_compaction_max_output_tokens
                ),
            ),
        )
        shared_assets = MysqlSharedAssetRepository(sessions)
        catalog_resolver = SharedCatalogs(shared_assets, workspace_backends)
        secret_cipher = ConfiguredJsonSecretCipher(
            settings.storage_encryption.key,
            setting_name="storage_encryption.key",
        )
        store = SqlAlchemyRuntimeStore(
            sessions,
            protected_payload_cipher=secret_cipher,
            encrypt_protected_payloads=settings.agent.encrypt_tool_results,
            encrypt_compactions=settings.agent.encrypt_compaction_summaries,
        )
        if self._redis is None:
            raise RuntimeError("Redis was not initialized.")
        redis_connection = cast(Any, self._redis.connection)
        prefix = (
            f"{self.bootstrap.project_name}:"
            f"{resolve_instance_namespace(self.bootstrap)}:web-agent"
        )
        image_payload_manager = ImagePayloadManager(
            raw_capacity_bytes=settings.agent.image_raw_in_flight_bytes,
            encoded_capacity_bytes=settings.agent.image_encoded_in_flight_bytes,
            provider_payload_capacity_bytes=(settings.agent.image_provider_payload_in_flight_bytes),
            admission_timeout_seconds=settings.agent.image_admission_timeout_seconds,
        )
        self._image_payload_manager = image_payload_manager
        self._agent_runtime = AgentRuntime(
            store=store,
            run_lease=RedisRunLease(
                redis_connection,
                key_prefix=prefix,
                ttl_seconds=settings.agent.run_lease_ttl_seconds,
                ttl_seconds_provider=lambda: (
                    platform_config_provider.cached().conversation_runtime.run_lease_ttl_seconds
                ),
            ),
            state_cache=RedisStateCache(
                redis_connection,
                key_prefix=f"{prefix}:state",
                default_ttl_seconds=settings.agent.state_cache_ttl_seconds,
                default_ttl_seconds_provider=lambda: (
                    platform_config_provider.cached().conversation_runtime.state_cache_ttl_seconds
                ),
            ),
            image_payload_manager=image_payload_manager,
            micro_compact_keep_recent_tool_results=(
                settings.agent.micro_compact_keep_recent_tool_results
            ),
            max_concurrent_turns=settings.agent.max_concurrent_turns_per_process,
            queue_capacity=settings.agent.queue_capacity,
            admission_timeout_seconds=settings.agent.admission_timeout_seconds,
            pending_ask_cleanup_interval_seconds=(
                settings.agent.pending_ask_cleanup_interval_seconds
            ),
            pending_ask_cleanup_interval_seconds_provider=lambda: (
                platform_config_provider.cached().conversation_runtime.pending_ask_cleanup_interval_seconds
            ),
        )
        scopes = MysqlAgentScopeResolver(engine)
        self._media_store = build_zhizhi_chat_media_store(
            settings.media,
            self.bootstrap.project_home,
        )
        if settings.data_mcp.enabled:
            self._data_mcp_client = DataMcpClient(settings.data_mcp)

        resource_access = ResourceAccessRepository(sessions)
        self._mcp_remote_client = McpRemoteClient(secret_cipher)
        mcp_runtime = ManagedMcpRuntime(
            McpRepository(sessions),
            self._mcp_remote_client,
            resource_access,
            validate_output_schema=settings.agent.mcp_validate_output_schema,
            validate_output_schema_provider=lambda: (
                platform_config_provider.cached().sync_scheduler.mcp_validate_output_schema
            ),
        )
        subagent_executor = SubAgentExecutor(store)
        self._title_coordinator = ConversationTitleCoordinator(
            store,
            language=settings.agent.language,
        )
        feedback_store = MysqlTurnFeedbackRepository(sessions)

        provider = ZhizhiRuntimeProvider(
            subscriber_id=SUBSCRIBER_ID,
            scopes=scopes,
            capabilities=ZhizhiCapabilityResolver(
                models=model_resolver,  # noqa
                catalogs=catalog_resolver,
                workspace_backends=workspace_backends,
                data_sources=DataSourceResolver(DataSourceRepository(sessions)),
                data_mcp_client=self._data_mcp_client,
                resource_access=resource_access,
                agent_snapshots=self._agent_snapshot_store,
                default_agent_resolver=lambda tid, orgs: resolve_default_agent_id(
                    sessions, tid, orgs
                ),
                mcp_runtime=mcp_runtime,
                image_payload_manager=image_payload_manager,
                subagent_executor=subagent_executor,
                max_iterations=settings.agent.max_iterations,
                ask_timeout_seconds=settings.agent.ask_user_timeout_seconds,
                business_data_max_result_bytes=settings.agent.business_data_max_tool_result_bytes,
                compaction_policy=CompactionPolicy(
                    enabled=settings.agent.full_compaction_enabled,
                    trigger_percent=settings.agent.full_compaction_trigger_percent,
                    target_percent=settings.agent.full_compaction_target_percent,
                    hard_limit_percent=settings.agent.full_compaction_hard_limit_percent,
                    wall_time_seconds=settings.agent.full_compaction_wall_time_seconds,
                    micro_compact=MicroCompactPolicy(
                        keep_recent_tool_results=(
                            settings.agent.micro_compact_keep_recent_tool_results
                        )
                    ),
                ),
                compaction_max_output_tokens=settings.agent.full_compaction_max_output_tokens,
                platform_config=platform_config_provider,
                assistant_name=settings.agent.assistant_name,
                language=settings.agent.language,
            ),
            attachment_loader=self._media_store,
        )
        self.service = AgentWorkbenchService(
            runtime=self._agent_runtime,  # noqa
            store=store,
            provider=provider,
            media=self._media_store,
            feedback_store=feedback_store,
            title_coordinator=self._title_coordinator,
            max_image_bytes=settings.media.max_image_bytes,
            max_images_per_message=settings.media.max_images_per_message,
            platform_config=platform_config_provider,
        )
        self.catalog = MysqlSlashCatalog(
            scopes=scopes,
            assets=shared_assets,
            provider=provider,
            store=store,
            resource_access=resource_access,
        )
        self.turn_stream_manager = TurnStreamManager(
            RedisRunEventStreamStore(redis_connection, key_prefix=prefix)
        )

    async def shutdown(self) -> None:
        self._started = False
        self.platform_config_provider = None
        self.service = None
        self.catalog = None
        steps: list[tuple[str, Any]] = []
        for name, attr, method in (
            ("turn_stream_manager", "turn_stream_manager", "shutdown"),
            ("monitor_reporter", "_monitor_reporter", "stop"),
            ("agent_snapshot_store", "_agent_snapshot_store", "stop"),
            ("title_coordinator", "_title_coordinator", "shutdown"),
            ("agent_runtime", "_agent_runtime", "stop"),
            ("mcp_remote_client", "_mcp_remote_client", "aclose"),
            ("media_store", "_media_store", "close"),
            ("data_mcp_client", "_data_mcp_client", "close"),
            ("model_factory", "_model_factory", "aclose"),
            ("http_client", "_http_client", "aclose"),
            ("redis", "_redis", "close"),
            ("database", "_database", "shutdown"),
            ("http", "_http", "shutdown"),
        ):
            resource = getattr(self, attr, None)
            setattr(self, attr, None)
            if resource is not None:
                steps.append((name, getattr(resource, method)))
        for name, close_fn in steps:
            try:
                await close_fn()
            except Exception:  # noqa: BLE001
                logger.exception("Error shutting down web-api component=%s", name)

    @property
    def ready(self) -> bool:
        return (
            self._started
            and self.service is not None
            and self.catalog is not None
            and self.turn_stream_manager is not None
        )


def _build_http_client(settings: WebApiSettings) -> httpx.AsyncClient:
    from zhizhi_platform.mcp.client import create_pinned_httpx_transport

    outbound = settings.outbound_http
    limits = httpx.Limits(
        max_connections=outbound.max_connections,
        max_keepalive_connections=outbound.max_keepalive_connections,
        keepalive_expiry=outbound.keepalive_expiry_seconds,
    )
    return httpx.AsyncClient(
        follow_redirects=False,
        transport=create_pinned_httpx_transport(limits=limits, error_prefix="LLM endpoint"),
        timeout=httpx.Timeout(
            timeout=600.0,
            connect=outbound.connect_timeout_seconds,
            pool=outbound.pool_timeout_seconds,
        ),
    )
