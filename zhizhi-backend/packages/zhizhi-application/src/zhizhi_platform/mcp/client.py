"""Bounded remote MCP discovery/calls. Credentials are never model arguments."""

import asyncio
import ipaddress
import json
import re
import socket
from collections.abc import AsyncIterator, Mapping
from typing import Any, Protocol
from urllib.parse import urlsplit

import httpx2
from jsonschema import Draft202012Validator
from mcp import types
from mcp.client import Client
from mcp.client.streamable_http import streamable_http_client

from zhizhi_platform.mcp.domain import McpServerRecord
from zhizhi_platform.mcp.images import McpToolResult
from zhizhi_platform.mcp.response_budget import (
    MAX_RESPONSE_BYTES,
    McpResponseBudget,
    McpResponseBuffer,
)
from zhizhi_platform.variables import FORBIDDEN_HEADER_NAMES, HEADER_NAME_PATTERN


class McpCredentialCipher(Protocol):
    def encrypt(self, payload: dict[str, Any]) -> str: ...
    def decrypt(self, ciphertext: str) -> dict[str, Any]: ...


class _BoundedStream(httpx2.AsyncByteStream):
    def __init__(self, response: httpx2.Response, buffer: McpResponseBuffer) -> None:
        self.response, self.buffer = response, buffer

    async def __aiter__(self) -> AsyncIterator[bytes]:
        size = 0
        async for chunk in self.response.aiter_bytes():
            size += len(chunk)
            if size > MAX_RESPONSE_BYTES:
                raise ValueError("MCP response exceeds its size limit.")
            await self.buffer.charge(len(chunk))
            yield chunk

    async def aclose(self) -> None:
        await self.response.aclose()


def check_definitions(definitions: tuple[dict[str, Any], ...], profile: str) -> None:
    names: set[str] = set()
    if len(definitions) > 128 or len(json.dumps(definitions).encode()) > 1024 * 1024:
        raise ValueError("MCP tool catalog exceeds its limit.")
    for tool in definitions:
        name = tool.get("name")
        if (
            not isinstance(name, str)
            or not re.fullmatch(r"[A-Za-z0-9_.-]{1,128}", name)
            or name in names
        ):
            raise ValueError("Invalid or duplicate MCP tool name.")
        names.add(name)
        input_schema = tool.get("inputSchema")
        output_schema = tool.get("outputSchema")
        if not isinstance(input_schema, dict):
            raise ValueError("MCP inputSchema must be an object.")
        if output_schema is not None and not isinstance(output_schema, dict):
            raise ValueError("MCP outputSchema must be an object.")
        nodes: list[tuple[Any, int]] = [
            (input_schema, 0),
            (output_schema, 0),
        ]
        while nodes:
            node, depth = nodes.pop()
            if depth > 64:
                raise ValueError("MCP schema exceeds maximum nesting depth.")
            if isinstance(node, dict):
                for key in ("$ref", "$dynamicRef", "$recursiveRef"):
                    if key in node and not str(node[key]).startswith("#"):
                        raise ValueError("MCP schemas may only reference their own document.")
                for child in node.values():
                    nodes.append((child, depth + 1))
            elif isinstance(node, list):
                for child in node:
                    nodes.append((child, depth + 1))
        Draft202012Validator.check_schema(input_schema)
        if output_schema is not None:
            Draft202012Validator.check_schema(output_schema)
    if profile == "business_data" and names != {"query_business_data"}:
        raise ValueError("Data MCP must expose query_business_data.")
    if profile == "generic" and "query_business_data" in names:
        raise ValueError("Reserved business tools must use their reviewed adapters.")


def _reject_non_finite(token: str) -> Any:
    raise ValueError(f"Non-finite JSON constant: {token}")


def _maybe_parse_json_object(content: list[dict[str, Any]]) -> dict[str, Any] | None:
    if not all(item.get("type") in {"text", "image"} for item in content):
        return None
    text_blocks = [item.get("text") for item in content if item.get("type") == "text"]
    if len(text_blocks) != 1 or not isinstance(text_blocks[0], str):
        return None
    stripped = text_blocks[0].strip()
    if not stripped.startswith("{"):
        return None
    try:
        parsed = json.loads(stripped, parse_constant=_reject_non_finite)
    except ValueError:
        return None
    return parsed if isinstance(parsed, dict) else None


DEFAULT_MCP_MAX_CONNECTIONS = 100
DEFAULT_MCP_MAX_KEEPALIVE_CONNECTIONS = 20
DEFAULT_MCP_KEEPALIVE_EXPIRY_SECONDS = 30.0


_CGNAT_NETWORK = ipaddress.ip_network("100.64.0.0/10")
_AWS_IPV6_IMDS = ipaddress.ip_network("fd00:ec2::254/128")
_NAT64_WELL_KNOWN = ipaddress.ip_network("64:ff9b::/96")
_IPV4_COMPATIBLE_V6 = ipaddress.ip_network("::/96")


def is_forbidden_http_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
    """Return True if an IP (or any IPv6-embedded IPv4 form) targets blocked ranges."""
    candidates: list[ipaddress.IPv4Address | ipaddress.IPv6Address] = [ip]
    if isinstance(ip, ipaddress.IPv6Address):
        if ip.ipv4_mapped is not None:
            candidates.append(ip.ipv4_mapped)
        if ip.sixtofour is not None:
            candidates.append(ip.sixtofour)
        if ip.teredo is not None:
            candidates.extend(ip.teredo)
        if ip in _NAT64_WELL_KNOWN or (
            ip in _IPV4_COMPATIBLE_V6 and not ip.is_unspecified and not ip.is_loopback
        ):
            candidates.append(ipaddress.IPv4Address(int(ip) & 0xFFFFFFFF))
    for candidate in candidates:
        if (
            candidate.is_link_local
            or candidate.is_unspecified
            or candidate.is_multicast
            or candidate.is_reserved
        ):
            return True
        if isinstance(candidate, ipaddress.IPv4Address) and candidate in _CGNAT_NETWORK:
            return True
        if isinstance(candidate, ipaddress.IPv6Address) and candidate in _AWS_IPV6_IMDS:
            return True
    return False


async def resolve_and_validate_http_hosts(
    hostname: str,
    port: int,
    *,
    error_prefix: str = "MCP endpoint",
) -> tuple[str, ...]:
    """Resolve hostname, reject forbidden IP ranges, and return all validated IP strings."""
    normalized_host = hostname.rstrip(".").strip("[]")
    if not normalized_host:
        raise ValueError(f"{error_prefix} host is required.")
    try:
        infos = await asyncio.to_thread(
            socket.getaddrinfo, normalized_host, port, type=socket.SOCK_STREAM
        )
    except OSError as exc:
        raise ValueError(f"{error_prefix} host could not be resolved.") from exc
    if not infos:
        raise ValueError(f"{error_prefix} host could not be resolved.")
    validated: list[str] = []
    seen: set[str] = set()
    for info in infos:
        try:
            parsed_ip = ipaddress.ip_address(info[4][0])
        except ValueError as exc:
            raise ValueError(f"{error_prefix} DNS response is invalid.") from exc
        if is_forbidden_http_ip(parsed_ip):
            raise ValueError(f"{error_prefix} IP address is not permitted.")
        ip_text = str(parsed_ip)
        if ip_text not in seen:
            seen.add(ip_text)
            validated.append(ip_text)
    return tuple(validated)


async def resolve_and_validate_http_host(
    hostname: str,
    port: int,
    *,
    error_prefix: str = "MCP endpoint",
) -> str:
    """Resolve hostname, reject forbidden IP ranges, and return the first validated IP."""
    return (await resolve_and_validate_http_hosts(hostname, port, error_prefix=error_prefix))[0]


def _make_validated_network_backend(base_cls: type[Any], inner: Any, error_prefix: str) -> Any:
    """Wrap an httpcore/httpcore2 AsyncNetworkBackend with DNS validation + dual-stack fallback."""

    class _ValidatedNetworkBackend(base_cls):  # type: ignore[valid-type, misc]
        async def connect_tcp(
            self,
            host: str,
            port: int,
            timeout: float | None = None,  # noqa: ASYNC109
            local_address: str | None = None,
            socket_options: Any = None,
        ) -> Any:
            ips = await resolve_and_validate_http_hosts(host, port, error_prefix=error_prefix)
            last_error: Exception | None = None
            for ip_addr in ips:
                try:
                    return await inner.connect_tcp(
                        ip_addr,
                        port,
                        timeout=timeout,
                        local_address=local_address,
                        socket_options=socket_options,
                    )
                except Exception as exc:  # noqa: BLE001
                    last_error = exc
            assert last_error is not None
            raise last_error

        async def connect_unix_socket(
            self,
            path: str,
            timeout: float | None = None,  # noqa: ASYNC109
            socket_options: Any = None,
        ) -> Any:
            return await inner.connect_unix_socket(
                path, timeout=timeout, socket_options=socket_options
            )

        async def sleep(self, seconds: float) -> None:
            await inner.sleep(seconds)

    return _ValidatedNetworkBackend()


def create_pinned_httpx2_transport(
    *,
    verify: bool = True,
    limits: httpx2.Limits | None = None,
    error_prefix: str = "MCP endpoint",
) -> httpx2.AsyncHTTPTransport:
    """Create an httpx2 transport that pins DNS at TCP connect without breaking TLS pooling."""
    import httpcore2

    kwargs: dict[str, Any] = {"verify": verify}
    if limits is not None:
        kwargs["limits"] = limits
    transport = httpx2.AsyncHTTPTransport(**kwargs)
    pool = getattr(transport, "_pool", None)
    inner_backend = getattr(pool, "_network_backend", None)
    if pool is None or inner_backend is None:
        raise RuntimeError("Failed to attach validated network backend to httpx2 transport.")
    pool._network_backend = _make_validated_network_backend(
        httpcore2.AsyncNetworkBackend, inner_backend, error_prefix
    )
    return transport


def create_pinned_httpx_transport(
    *,
    verify: bool = True,
    limits: Any = None,
    error_prefix: str = "LLM endpoint",
) -> Any:
    """Create an httpx transport that pins DNS at TCP connect without breaking TLS pooling."""
    import httpcore
    import httpx

    kwargs: dict[str, Any] = {"verify": verify}
    if limits is not None:
        kwargs["limits"] = limits
    transport = httpx.AsyncHTTPTransport(**kwargs)
    pool = getattr(transport, "_pool", None)
    inner_backend = getattr(pool, "_network_backend", None)
    if pool is None or inner_backend is None:
        raise RuntimeError("Failed to attach validated network backend to httpx transport.")
    pool._network_backend = _make_validated_network_backend(
        httpcore.AsyncNetworkBackend, inner_backend, error_prefix
    )
    return transport


class _SharedTransport(httpx2.AsyncBaseTransport):
    def __init__(self, inner: httpx2.AsyncBaseTransport) -> None:
        self._inner = inner

    async def handle_async_request(self, request: httpx2.Request) -> httpx2.Response:
        return await self._inner.handle_async_request(request)

    async def aclose(self) -> None:
        return None


class McpRemoteClient:
    def __init__(
        self,
        cipher: McpCredentialCipher,
        *,
        response_budget: McpResponseBudget | None = None,
        transport: httpx2.AsyncBaseTransport | None = None,
        limits: httpx2.Limits | None = None,
        max_connections: int = DEFAULT_MCP_MAX_CONNECTIONS,
        max_keepalive_connections: int = DEFAULT_MCP_MAX_KEEPALIVE_CONNECTIONS,
        keepalive_expiry_seconds: float = DEFAULT_MCP_KEEPALIVE_EXPIRY_SECONDS,
    ) -> None:
        self.cipher = cipher
        self.response_budget = response_budget or McpResponseBudget()
        self.transport = transport
        self._limits = limits or httpx2.Limits(
            max_connections=max_connections,
            max_keepalive_connections=max_keepalive_connections,
            keepalive_expiry=keepalive_expiry_seconds,
        )
        self._owned_transports: dict[bool, httpx2.AsyncHTTPTransport] = {}

    @property
    def owned_transports(self) -> tuple[httpx2.AsyncHTTPTransport, ...]:
        return tuple(self._owned_transports.values())

    def _transport_for(self, verify_tls: bool) -> httpx2.AsyncBaseTransport:
        if self.transport is not None:
            return self.transport
        transport = self._owned_transports.get(verify_tls)
        if transport is None:
            transport = create_pinned_httpx2_transport(
                verify=verify_tls,
                limits=self._limits,
                error_prefix="MCP endpoint",
            )
            self._owned_transports[verify_tls] = transport
        return _SharedTransport(transport)

    async def aclose(self) -> None:
        transports = tuple(self._owned_transports.values())
        self._owned_transports.clear()
        for transport in transports:
            await transport.aclose()

    async def _bound_response(self, response: httpx2.Response) -> None:
        if response.is_stream_consumed:
            if len(response.content) > MAX_RESPONSE_BYTES:
                raise ValueError("MCP response exceeds its size limit.")
            await self.response_budget.current.charge(len(response.content))
            return
        if not isinstance(response.stream, httpx2.AsyncByteStream):
            raise ValueError("MCP requires an asynchronous response stream.")
        decoded = httpx2.Response(
            response.status_code, headers=response.headers, stream=response.stream
        )
        response.headers.pop("content-encoding", None)
        response.headers.pop("content-length", None)
        response.stream = _BoundedStream(decoded, self.response_budget.current)

    def _validate_custom_header(self, raw_name: Any, raw_value: Any) -> tuple[str, str]:
        if not isinstance(raw_name, str) or not isinstance(raw_value, str):
            raise ValueError("Invalid MCP credential.")
        name = raw_name.strip()
        lower = name.lower()
        if (
            not name
            or len(name) > 128
            or not HEADER_NAME_PATTERN.fullmatch(name)
            or lower in FORBIDDEN_HEADER_NAMES
            or any(ord(char) < 0x20 or ord(char) > 0x7E for char in raw_value)
        ):
            raise ValueError("Invalid MCP credential.")
        return name, raw_value

    def request_headers(
        self,
        server: McpServerRecord,
        *,
        extra_headers: Mapping[str, str] | None = None,
    ) -> dict[str, str]:
        decrypted = (
            self.cipher.decrypt(server.authorization_ciphertext)
            if server.authorization_ciphertext
            else {}
        )
        headers: dict[str, str] = {}
        raw_static_headers = decrypted.get("headers")
        if raw_static_headers is not None:
            if not isinstance(raw_static_headers, dict):
                raise ValueError("Invalid MCP credential.")
            for raw_name, raw_value in raw_static_headers.items():
                name, value = self._validate_custom_header(raw_name, raw_value)
                if value:
                    headers[name] = value
        if server.host:
            headers["Host"] = server.host
        if extra_headers:
            for raw_name, raw_value in extra_headers.items():
                name, value = self._validate_custom_header(raw_name, raw_value)
                lower = name.lower()
                for existing in list(headers):
                    if existing.lower() == lower:
                        del headers[existing]
                if value:
                    headers[name] = value
        return headers

    async def discover(self, server: McpServerRecord) -> tuple[dict[str, Any], ...]:
        async with self.response_budget.open():
            return await self._discover(server)

    async def _ensure_endpoint_allowed(self, endpoint_url: str) -> None:
        if self.transport is not None:
            return
        parsed = urlsplit(endpoint_url)
        hostname = (parsed.hostname or "").rstrip(".").strip("[]")
        port = parsed.port or (80 if parsed.scheme == "http" else 443)
        await resolve_and_validate_http_host(hostname, port, error_prefix="MCP endpoint")

    async def _discover(self, server: McpServerRecord) -> tuple[dict[str, Any], ...]:
        await self._ensure_endpoint_allowed(server.endpoint_url)
        headers = self.request_headers(server)
        async with (
            asyncio.timeout(server.timeout_seconds),
            httpx2.AsyncClient(
                headers=headers,
                verify=server.verify_tls,
                follow_redirects=False,
                timeout=server.timeout_seconds,
                event_hooks={"response": [self._bound_response]},
                transport=self._transport_for(server.verify_tls),
            ) as http,
        ):
            async with Client(
                streamable_http_client(server.endpoint_url, http_client=http),
                read_timeout_seconds=server.timeout_seconds,
                mode="legacy",
            ) as client:
                definitions_list: list[dict[str, Any]] = []
                cursor = None
                for _ in range(16):
                    result = await client.list_tools(cursor=cursor)
                    definitions_list.extend(
                        tool.model_dump(by_alias=True, exclude_none=True) for tool in result.tools
                    )
                    cursor = result.next_cursor
                    if not cursor:
                        break
                else:
                    raise ValueError("Too many MCP catalog pages.")
                definitions = tuple(definitions_list)
        check_definitions(definitions, server.profile)
        return definitions

    async def call(
        self,
        server: McpServerRecord,
        name: str,
        arguments: dict[str, Any],
        *,
        extra_headers: Mapping[str, str] | None = None,
    ) -> McpToolResult:
        _ = self.response_budget.current
        await self._ensure_endpoint_allowed(server.endpoint_url)
        headers = self.request_headers(server, extra_headers=extra_headers)
        async with (
            asyncio.timeout(server.timeout_seconds),
            httpx2.AsyncClient(
                headers=headers,
                verify=server.verify_tls,
                follow_redirects=False,
                timeout=server.timeout_seconds,
                event_hooks={"response": [self._bound_response]},
                transport=self._transport_for(server.verify_tls),
            ) as http,
        ):
            async with Client(
                streamable_http_client(server.endpoint_url, http_client=http),
                read_timeout_seconds=server.timeout_seconds,
                mode="legacy",
            ) as client:
                result = await client.session.send_request(
                    types.CallToolRequest(
                        params=types.CallToolRequestParams(name=name, arguments=arguments)
                    ),
                    types.CallToolResult,
                )
                if result.is_error:
                    raise ValueError("MCP tool failed.")
                content = [
                    part.model_dump(by_alias=True, exclude_none=True) for part in result.content
                ]
                if (
                    len(json.dumps([content, result.structured_content]).encode())
                    > MAX_RESPONSE_BYTES
                ):
                    raise ValueError("MCP result exceeds its limit.")
                structured = result.structured_content
                if structured is None:
                    structured = _maybe_parse_json_object(content)
                return McpToolResult(structured=structured or {}, content=content)
