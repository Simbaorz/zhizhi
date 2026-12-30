"""Data-source configuration, grants, and multi-source selections."""

from __future__ import annotations

import ipaddress
import socket
from typing import Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

_CARRIER_GRADE_NAT_NET = ipaddress.IPv4Network("100.64.0.0/10")
_ALIBABA_METADATA_IP = ipaddress.IPv4Address("100.100.100.200")
_AWS_IPV6_METADATA_IP = ipaddress.IPv6Address("fd00:ec2::254")
_IPV4_COMPATIBLE_V6 = ipaddress.IPv6Network("::/96")


def is_forbidden_ip_address(address: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return True if an IP (or its IPv4-embedded equivalent) targets metadata/link-local/reserved space."""
    candidates: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = [address]
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped is not None:
            candidates.append(address.ipv4_mapped)
        if address.sixtofour is not None:
            candidates.append(address.sixtofour)
        if address.teredo is not None:
            candidates.extend(address.teredo)
        # Check RFC 6052 well-known NAT64 prefix 64:ff9b::/96 and deprecated ::/96 IPv4-compatible
        packed = address.packed
        if packed[:12] == b"\x00\x64\xff\x9b\x00\x00\x00\x00\x00\x00\x00\x00" or (
            address in _IPV4_COMPATIBLE_V6 and not address.is_unspecified and not address.is_loopback
        ):
            candidates.append(ipaddress.IPv4Address(packed[12:]))
    for ip in candidates:
        if ip.is_link_local or ip.is_unspecified or ip.is_multicast or ip.is_reserved:
            return True
        if isinstance(ip, ipaddress.IPv4Address):
            if ip in _CARRIER_GRADE_NAT_NET or ip == _ALIBABA_METADATA_IP:
                return True
        elif ip == _AWS_IPV6_METADATA_IP:
            return True
    return False


class DataSourceConfig(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = ""
    source_key: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9_-]+$")
    tag: str = Field(min_length=1, max_length=32, pattern=r"^[A-Z][A-Z0-9_-]*$")
    display_name: str = Field(default="", max_length=128)
    description: str = Field(default="", max_length=512)
    driver: Literal["mysql", "postgresql"] = "mysql"
    host: str = Field(min_length=1, max_length=255)
    port: int = Field(default=3306, ge=1, le=65535)
    database: str = Field(min_length=1, max_length=128)
    username: str = Field(min_length=1, max_length=128)
    credentials_ciphertext: str = Field(default="", repr=False)
    server_id: str = Field(default="main", min_length=1, max_length=64, pattern=r"^[A-Za-z0-9_-]+$")
    endpoint_url: str = "http://127.0.0.1:8002/mcp"
    status: Literal["active", "inactive"] = "active"
    connection_revision: int = Field(default=1, ge=1)
    revision: int = Field(default=1, ge=1)
    pool_size: int = Field(default=3, ge=1, le=32)
    pool_timeout_seconds: float = Field(default=5, gt=0, le=60)
    connect_timeout_seconds: float = Field(default=5, gt=0, le=60)
    query_timeout_seconds: float = Field(default=30, gt=0, le=300)
    max_rows: int = Field(default=500, ge=1, le=10000)
    max_result_bytes: int = Field(default=262144, ge=2048, le=1048576)
    allowed_schemas: tuple[str, ...] = ()
    tls: bool = False
    last_test_status: str = "untested"

    @field_validator("host")
    @classmethod
    def validate_db_host(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned or any(ord(char) < 0x21 or ord(char) > 0x7E for char in cleaned):
            raise ValueError("Database host must contain only printable ASCII characters.")
        host = cleaned.rstrip(".").strip("[]")
        literal_ip: ipaddress.IPv4Address | ipaddress.IPv6Address | None = None
        try:
            literal_ip = ipaddress.ip_address(host)
        except ValueError:
            try:
                literal_ip = ipaddress.IPv4Address(socket.inet_aton(host))
            except OSError:
                literal_ip = None
        if literal_ip is not None:
            if is_forbidden_ip_address(literal_ip):
                raise ValueError("Database host IP address is not permitted.")
        return cleaned

    @field_validator("tag", mode="before")
    @classmethod
    def normalize_tag(cls, value: str) -> str:
        return value.strip().upper()

    @field_validator("endpoint_url")
    @classmethod
    def require_http_endpoint(cls, value: str) -> str:
        if any(ord(char) < 0x21 or ord(char) > 0x7E for char in value):
            raise ValueError("MCP endpoint must contain only printable ASCII characters.")
        try:
            parsed = urlsplit(value)
            _ = parsed.port
        except ValueError as exc:
            raise ValueError("MCP endpoint URL is invalid.") from exc
        if (
            parsed.scheme not in {"http", "https"}
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or "?" in value
            or "#" in value
        ):
            raise ValueError(
                "MCP endpoint must be an HTTP(S) URL without embedded credentials, query, or fragment."
            )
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
            if is_forbidden_ip_address(literal_ip):
                raise ValueError("MCP endpoint IP address is not permitted.")
        return value.rstrip("/")

    def public(self, *, detailed: bool = False) -> dict[str, object]:
        if detailed:
            result = self.model_dump(mode="json", exclude={"credentials_ciphertext"})
        else:
            result = self.model_dump(
                mode="json",
                include={
                    "id",
                    "source_key",
                    "tag",
                    "display_name",
                    "description",
                    "driver",
                    "status",
                    "max_rows",
                    "last_test_status",
                },
            )
        result["has_credentials"] = bool(self.credentials_ciphertext)
        return result


class SourceEntitlement(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = ""
    tenant_id: str = Field(min_length=1)
    organization_unit_id: str = ""
    source_id: str = Field(min_length=1)


class SourceBinding(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: str = ""
    tenant_id: str = Field(min_length=1)
    organization_unit_id: str = ""
    source_ids: tuple[str, ...] = Field(min_length=1, max_length=32)
    default_source_id: str = Field(min_length=1)
    status: Literal["active", "inactive"] = "active"

    @model_validator(mode="after")
    def validate_selection(self) -> SourceBinding:
        if (
            len(set(self.source_ids)) != len(self.source_ids)
            or self.default_source_id not in self.source_ids
        ):
            raise ValueError("Bound sources must be unique and include the default source.")
        return self


class SourceSelection(BaseModel):
    model_config = ConfigDict(frozen=True)
    sources: tuple[DataSourceConfig, ...]
    default_tag: str
