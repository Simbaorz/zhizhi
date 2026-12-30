"""MCP connection metadata and stable tool identities, independent of credentials."""

import ipaddress
import re
import socket
from hashlib import sha256
from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    JsonValue,
    SecretStr,
    field_validator,
    model_validator,
)

from zhizhi_platform.mcp.arguments import model_schema
from zhizhi_platform.variables import (
    validate_bindings,
    validate_header_name,
    validate_header_value,
    validate_header_variable_key,
    validate_service_variables,
)

McpProfile = Literal["generic", "business_data"]

RESERVED_BUILTIN_TOOL_NAMES = frozenset(
    {
        "list",
        "read",
        "glob",
        "grep",
        "skill",
        "ask_user",
        "delegate_agent",
        "query_business_data",
    }
)


def public_tool_name(server_id: str, name: str) -> str:
    """Keep remote names out of the host-wide namespace and provider length limits."""
    suffix = sha256(f"{server_id}:{name}".encode()).hexdigest()[:16]
    return f"mcp_{suffix}_{re.sub(r'[^A-Za-z0-9_-]', '_', name[:43])}"


class McpSelection(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")
    tool_ids: tuple[str, ...] = Field(default=(), max_length=128)

    @field_validator("tool_ids")
    @classmethod
    def unique_ids(cls, values: tuple[str, ...]) -> tuple[str, ...]:
        if len(values) != len(set(values)) or any(not value or len(value) > 64 for value in values):
            raise ValueError("Tool IDs must be nonempty and unique.")
        return values


class McpHeaderInput(BaseModel):
    """One MCP HTTP header: either an encrypted static value or a runtime variable binding."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1, max_length=128)
    source: Literal["static", "variable"]
    value: SecretStr | None = Field(default=None, repr=False)
    variable_key: str = Field(default="", max_length=128)

    @field_validator("name")
    @classmethod
    def valid_name(cls, value: str) -> str:
        return validate_header_name(value)

    @field_validator("value")
    @classmethod
    def valid_value(cls, value: SecretStr | None) -> SecretStr | None:
        if value is not None and value.get_secret_value() != "":
            return SecretStr(validate_header_value(value.get_secret_value()))
        return value

    @model_validator(mode="after")
    def valid_source(self) -> "McpHeaderInput":
        if self.source == "variable":
            if self.value and self.value.get_secret_value():
                raise ValueError("变量类型请求头不能同时填写固定值。")
            validate_header_variable_key(self.variable_key)
        else:
            if self.variable_key:
                raise ValueError("固定值请求头不能同时绑定变量。")
        return self


class McpHeaderSpec(BaseModel):
    """Non-secret persisted definition of one MCP HTTP header."""

    model_config = ConfigDict(frozen=True)

    name: str
    source: Literal["static", "variable"]
    variable_key: str = ""
    has_value: bool = False


class McpServerInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1, max_length=128)
    endpoint_url: str = Field(max_length=2048)
    profile: McpProfile = "generic"
    host: str = Field(default="", max_length=255)
    verify_tls: bool = True
    timeout_seconds: int = Field(default=60, ge=1, le=300)
    refresh_interval_seconds: int = Field(default=60, ge=10, le=86400)
    status: Literal["active", "inactive"] = "active"
    version: int = Field(default=0, ge=0)
    variables: dict[str, JsonValue] = Field(default_factory=dict)
    headers: tuple[McpHeaderInput, ...] = Field(default=(), max_length=32)

    @field_validator("variables")
    @classmethod
    def valid_variables(cls, value: dict[str, JsonValue]) -> dict[str, JsonValue]:
        return validate_service_variables(value)

    @field_validator("headers")
    @classmethod
    def unique_headers(cls, values: tuple[McpHeaderInput, ...]) -> tuple[McpHeaderInput, ...]:
        seen: set[str] = set()
        for item in values:
            lower = item.name.lower()
            if lower in seen:
                raise ValueError(f"请求头名称重复（不区分大小写）：{item.name}")
            seen.add(lower)
        return values

    @model_validator(mode="after")
    def validate_authentication(self) -> "McpServerInput":
        if self.profile == "business_data" and any(
            item.source == "variable" for item in self.headers
        ):
            raise ValueError("数据库查询服务仅支持固定值请求头。")
        return self

    @field_validator("endpoint_url")
    @classmethod
    def http_endpoint(cls, value: str) -> str:
        if any(ord(char) < 0x21 or ord(char) > 0x7E for char in value):
            raise ValueError("Use an HTTP(S) endpoint without whitespace or control characters.")
        try:
            parsed = urlsplit(value)
            _ = parsed.port
        except ValueError as exc:
            raise ValueError("Invalid HTTP(S) endpoint URL.") from exc
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or "?" in value
            or "#" in value
        ):
            raise ValueError("Use an HTTP(S) endpoint without credentials or fragments.")
        host = parsed.hostname.rstrip(".").strip("[]")
        literal_ip: ipaddress.IPv4Address | ipaddress.IPv6Address | None = None
        try:
            literal_ip = ipaddress.ip_address(host)
        except ValueError:
            try:
                literal_ip = ipaddress.IPv4Address(socket.inet_aton(host))
            except OSError:
                literal_ip = None
        if literal_ip is not None:
            from zhizhi_platform.mcp.client import is_forbidden_http_ip

            if is_forbidden_http_ip(literal_ip):
                raise ValueError("MCP endpoint IP address is not permitted.")
        return value

    @field_validator("host")
    @classmethod
    def safe_host(cls, value: str) -> str:
        if value and (
            any(ord(char) < 0x21 or ord(char) > 0x7E for char in value)
            or any(char in value for char in "/?#@")
        ):
            raise ValueError("Host must contain only a host name or IP and optional port.")
        return value


class McpServerRecord(BaseModel):
    model_config = ConfigDict(frozen=True)
    id: str
    name: str
    endpoint_url: str
    profile: McpProfile
    host: str = ""
    authorization_ciphertext: str = Field(default="", exclude=True, repr=False)
    verify_tls: bool = True
    timeout_seconds: int = 60
    refresh_interval_seconds: int = 60
    status: str = "active"
    version: int = 0
    has_authorization: bool = False
    discovery_error: str = ""
    variables: dict[str, JsonValue] = Field(default_factory=dict)
    headers: tuple[McpHeaderSpec, ...] = ()

    @property
    def variable_header_bindings(self) -> dict[str, str]:
        return {
            item.name: item.variable_key
            for item in self.headers
            if item.source == "variable" and item.variable_key
        }


class McpToolRecord(BaseModel):
    model_config = ConfigDict(frozen=True)
    id: str
    server_id: str
    remote_name: str
    name: str
    display_name: str = ""
    original_description: str = ""
    custom_description: str = ""
    input_schema: dict[str, Any]
    output_schema: dict[str, Any] | None = None
    available: bool = True
    enabled: bool = True
    version: int = 0
    custom_name: str = ""
    argument_bindings: dict[str, str] = Field(default_factory=dict)

    @property
    def model_name(self) -> str:
        return self.custom_name or self.name

    @property
    def description(self) -> str:
        return self.custom_description or self.original_description

    def base_input_schema(self, _profile: McpProfile | None = None) -> dict[str, Any]:
        return self.input_schema

    def effective_input_schema(self, profile: McpProfile) -> dict[str, Any]:
        return model_schema(self.base_input_schema(profile), self.argument_bindings)

    def configuration_error(self, profile: McpProfile) -> str:
        if not self.argument_bindings:
            return ""
        try:
            self.effective_input_schema(profile)
            return ""
        except ValueError as exc:
            return str(exc)


class McpToolUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    display_name: str = Field(default="", max_length=128)
    custom_description: str = Field(default="", max_length=32000)
    enabled: bool = True
    version: int = Field(ge=0)
    custom_name: str = ""
    argument_bindings: dict[str, str] = Field(default_factory=dict)

    @field_validator("custom_name")
    @classmethod
    def valid_name(cls, value: str) -> str:
        if value and (
            not re.fullmatch(r"[A-Za-z][A-Za-z0-9_]{0,63}", value) or value.startswith("mcp_")
        ):
            raise ValueError(
                "模型调用名称以字母开头，仅含字母、数字、下划线，最多 64 字符；mcp_ 前缀由系统保留。"
            )
        return value

    @field_validator("argument_bindings")
    @classmethod
    def valid_bindings(cls, value: dict[str, str]) -> dict[str, str]:
        return validate_bindings(value)


class McpServerVariablesUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")
    variables: dict[str, JsonValue] = Field(default_factory=dict)
    version: int = Field(ge=0)

    @field_validator("variables")
    @classmethod
    def valid_variables(cls, value: dict[str, JsonValue]) -> dict[str, JsonValue]:
        return validate_service_variables(value)
