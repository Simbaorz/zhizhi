"""Typed process configuration for the 致知 Web API."""

from pathlib import Path

from pydantic import Field, SecretStr, model_validator

from gewu_core import StorageEncryptionSettings
from gewu_core.config import SettingsModel
from gewu_core.http import HttpInfrastructureSettings, RuntimeFilesystemSettings
from zhizhi_platform import (
    ChatMediaSettings,
    ZhizhiBootstrapSettings,
    ZhizhiDatabaseSettings,
    ZhizhiRedisSettings,
)
from zhizhi_platform.data_source.settings import DataMcpClientSettings
from zhizhi_platform.llm import OutboundHttpSettings
from zhizhi_platform.prompt import ZHIZHI_ASSISTANT_NAME, ZHIZHI_DEFAULT_LANGUAGE
from zhizhi_platform.workspace import ZhizhiWorkspaceSettings

WEB_CONFIG_FILE = Path("conf/web.yml")


class WebApiBootstrapSettings(ZhizhiBootstrapSettings):
    config_file: Path = Field(default=WEB_CONFIG_FILE, alias="CONFIG_FILE")
    require_complete_context_token_cache: bool = Field(
        default=False,
        alias="REQUIRE_COMPLETE_CONTEXT_TOKEN_CACHE",
    )


class AgentSettings(SettingsModel):
    assistant_name: str = ZHIZHI_ASSISTANT_NAME
    language: str = Field(default=ZHIZHI_DEFAULT_LANGUAGE, min_length=1)
    max_iterations: int = Field(default=50, ge=1)
    max_concurrent_turns_per_process: int = Field(default=32, ge=1)
    queue_capacity: int = Field(default=128, ge=0)
    admission_timeout_seconds: float = Field(default=5.0, gt=0)
    state_cache_ttl_seconds: int = Field(default=24 * 60 * 60, ge=1)
    run_lease_ttl_seconds: int = Field(default=300, ge=3)
    ask_user_timeout_seconds: int = Field(default=300, ge=1)
    pending_ask_cleanup_interval_seconds: int = Field(default=60, ge=1)
    micro_compact_keep_recent_tool_results: int = Field(default=5, ge=0)
    full_compaction_enabled: bool = True
    full_compaction_wall_time_seconds: float = Field(default=180.0, ge=30.0)
    full_compaction_trigger_percent: int = Field(default=75, ge=1, le=99)
    full_compaction_target_percent: int = Field(default=50, ge=1, le=98)
    full_compaction_hard_limit_percent: int = Field(default=90, ge=1, le=100)
    full_compaction_max_output_tokens: int = Field(default=4096, ge=256)
    business_data_max_tool_result_bytes: int = Field(default=512 * 1024, ge=2048)
    mcp_validate_output_schema: bool = False
    encrypt_tool_results: bool = False
    encrypt_compaction_summaries: bool = False
    image_raw_in_flight_bytes: int = Field(default=128 * 1024 * 1024, ge=1)
    image_encoded_in_flight_bytes: int = Field(default=256 * 1024 * 1024, ge=1)
    image_provider_payload_in_flight_bytes: int = Field(default=256 * 1024 * 1024, ge=1)
    image_admission_timeout_seconds: float = Field(default=2.0, gt=0)
    agent_snapshot_refresh_interval_seconds: float = Field(default=300.0, ge=0.0)
    runtime_monitor_interval_seconds: float = Field(default=5.0, ge=0.0)
    service_auth_token: SecretStr = Field(default=SecretStr(""))

    @model_validator(mode="after")
    def reject_whitespace_service_token(self) -> "AgentSettings":
        raw = self.service_auth_token.get_secret_value()
        if raw and not raw.strip():
            raise ValueError("agent.service_auth_token must not be whitespace-only.")
        return self


class WebRuntimeSettings(RuntimeFilesystemSettings):
    """Process-local runtime filesystem and global-config cache settings."""

    platform_config_cache_ttl_seconds: float = Field(default=60.0, ge=0, allow_inf_nan=False)


class WebApiSettings(HttpInfrastructureSettings):
    runtime: WebRuntimeSettings = Field(default_factory=WebRuntimeSettings)
    data_mcp: DataMcpClientSettings = Field(default_factory=DataMcpClientSettings)
    db: ZhizhiDatabaseSettings = Field(default_factory=ZhizhiDatabaseSettings)
    redis: ZhizhiRedisSettings = Field(default_factory=ZhizhiRedisSettings)
    storage_encryption: StorageEncryptionSettings = Field(default_factory=StorageEncryptionSettings)
    media: ChatMediaSettings = Field(default_factory=ChatMediaSettings)
    workspace: ZhizhiWorkspaceSettings = Field(default_factory=ZhizhiWorkspaceSettings)
    outbound_http: OutboundHttpSettings = Field(default_factory=OutboundHttpSettings)
    agent: AgentSettings = Field(default_factory=AgentSettings)

    @model_validator(mode="after")
    def require_workspace_root(self) -> "WebApiSettings":
        if not self.workspace.storage_root.strip():
            raise ValueError("workspace.storage_root is required")
        if not self.media.oss_enable and not self.media.root.strip():
            raise ValueError("media.root is required when media.oss_enable is false")
        return self
