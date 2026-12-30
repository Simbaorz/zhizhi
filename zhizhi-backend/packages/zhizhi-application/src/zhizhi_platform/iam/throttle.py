"""Shared, bounded login failure throttling for 致知 identities."""

from __future__ import annotations

import asyncio
import hashlib
import time
from collections import OrderedDict
from collections.abc import Awaitable, Callable
from typing import Protocol

from pydantic import BaseModel, ConfigDict

from gewu_core.redis import observe_redis
from zhizhi_platform.iam.codes import canonical_stable_code
from zhizhi_platform.iam.settings import LoginThrottleSettings


class LoginThrottleDecision(BaseModel):
    """Result of checking one login attempt against failure limits."""

    model_config = ConfigDict(frozen=True)

    blocked: bool = False
    retry_after_seconds: int = 0


class LoginThrottleBackend(Protocol):
    async def retry_after(
        self,
        keys: tuple[str, ...],
        *,
        max_failures: int,
        lockout_seconds: int = 60,
    ) -> int: ...

    async def register_failure(
        self,
        keys: tuple[str, ...],
        *,
        max_failures: int,
        window_seconds: int,
        lockout_seconds: int,
    ) -> None: ...

    async def clear(self, key: str) -> None: ...


class MemoryLoginThrottleBackend:
    """Store bounded failure counters in the current development process."""

    def __init__(self, max_keys: int = 10_000) -> None:
        if max_keys < 1:
            raise ValueError("max_keys must be at least 1")
        self._max_keys = max_keys
        self._counters: OrderedDict[str, tuple[int, float]] = OrderedDict()
        self._lock = asyncio.Lock()

    async def retry_after(
        self,
        keys: tuple[str, ...],
        *,
        max_failures: int,
        lockout_seconds: int = 60,
    ) -> int:
        del lockout_seconds
        now = time.monotonic()
        async with self._lock:
            self._evict(now)
            retry_after = 0
            for key in keys:
                count, expires_at = self._counters.get(key, (0, 0.0))
                if count >= max_failures and expires_at > now:
                    retry_after = max(retry_after, int(expires_at - now) + 1)
            return retry_after

    async def register_failure(
        self,
        keys: tuple[str, ...],
        *,
        max_failures: int,
        window_seconds: int,
        lockout_seconds: int,
    ) -> None:
        now = time.monotonic()
        async with self._lock:
            self._evict(now)
            for key in keys:
                count, expires_at = self._counters.get(key, (0, 0.0))
                if expires_at <= now:
                    count = 0
                count += 1
                lifetime = lockout_seconds if count >= max_failures else window_seconds
                self._counters[key] = (count, now + lifetime)
                self._counters.move_to_end(key)
            while len(self._counters) > self._max_keys:
                self._counters.popitem(last=False)

    async def clear(self, key: str) -> None:
        async with self._lock:
            self._counters.pop(key, None)

    def _evict(self, now: float) -> None:
        for key in [key for key, (_, expires_at) in self._counters.items() if expires_at <= now]:
            self._counters.pop(key, None)
        while len(self._counters) > self._max_keys:
            self._counters.popitem(last=False)


class RedisCommands(Protocol):
    async def get(self, key: str) -> object: ...

    async def incr(self, key: str) -> object: ...

    async def expire(self, key: str, seconds: int) -> object: ...

    async def ttl(self, key: str) -> object: ...

    async def delete(self, key: str) -> object: ...


class RedisLoginThrottleBackend:
    """Store login counters in one already-initialized shared Redis client."""

    def __init__(self, redis: RedisCommands) -> None:
        self._redis = redis

    async def retry_after(
        self,
        keys: tuple[str, ...],
        *,
        max_failures: int,
        lockout_seconds: int = 60,
    ) -> int:
        values = await observe_redis(
            "login.retry_after.get",
            asyncio.gather(*(self._redis.get(key) for key in keys)),
        )
        blocked = [
            key
            for key, value in zip(keys, values, strict=True)
            if _int_value(value) >= max_failures
        ]
        if not blocked:
            return 0
        ttls = await observe_redis(
            "login.retry_after.ttl",
            asyncio.gather(*(self._redis.ttl(key) for key in blocked)),
        )
        repair_ttl = max(int(lockout_seconds), 1)
        repaired: list[int] = []
        for key, ttl in zip(blocked, ttls, strict=True):
            ttl_val = _int_value(ttl)
            if ttl_val == -1:
                await observe_redis("login.retry_after.repair", self._redis.expire(key, repair_ttl))
                ttl_val = repair_ttl
            repaired.append(max(ttl_val, 1))
        return max(repaired, default=1)

    async def register_failure(
        self,
        keys: tuple[str, ...],
        *,
        max_failures: int,
        window_seconds: int,
        lockout_seconds: int,
    ) -> None:
        await asyncio.gather(
            *(
                self._increment(
                    key,
                    max_failures=max_failures,
                    window_seconds=window_seconds,
                    lockout_seconds=lockout_seconds,
                )
                for key in keys
            )
        )

    async def clear(self, key: str) -> None:
        await observe_redis("login.clear", self._redis.delete(key))

    async def _increment(
        self,
        key: str,
        *,
        max_failures: int,
        window_seconds: int,
        lockout_seconds: int,
    ) -> None:
        eval_fn = getattr(self._redis, "eval", None)
        if callable(eval_fn):
            script = (
                "local count = redis.call('INCR', KEYS[1]) "
                "local ttl = redis.call('TTL', KEYS[1]) "
                "if count == 1 or ttl == -1 then redis.call('EXPIRE', KEYS[1], tonumber(ARGV[1])) end "
                "if count == tonumber(ARGV[2]) or (count > tonumber(ARGV[2]) and ttl == -1) then "
                "redis.call('EXPIRE', KEYS[1], tonumber(ARGV[3])) end "
                "return count"
            )
            await observe_redis(
                "login.failure.eval",
                eval_fn(script, 1, key, window_seconds, max_failures, lockout_seconds),
            )
            return
        count = _int_value(await observe_redis("login.failure.incr", self._redis.incr(key)))
        if count == 1:
            await observe_redis("login.failure.expire", self._redis.expire(key, window_seconds))
        if count == max_failures:
            await observe_redis("login.lockout.expire", self._redis.expire(key, lockout_seconds))


class LoginThrottle:
    """Throttle failures by client IP and canonical 致知 username."""

    def __init__(
        self,
        backend: LoginThrottleBackend,
        settings: LoginThrottleSettings,
        *,
        project_name: str,
        instance_namespace: str,
        namespace: str,
        settings_provider: Callable[[], Awaitable[LoginThrottleSettings]] | None = None,
    ) -> None:
        self._backend = backend
        self._settings = settings
        self._settings_provider = settings_provider
        self._prefix = (
            f"{project_name.strip() or 'zhizhi'}:" f"{instance_namespace.strip() or 'default'}:auth"
        )
        self._namespace = namespace

    async def _current_settings(self) -> LoginThrottleSettings:
        if self._settings_provider is not None:
            return await self._settings_provider()
        return self._settings

    async def check(self, client_ip: str, username: str) -> LoginThrottleDecision:
        current = await self._current_settings()
        if not current.enabled:
            return LoginThrottleDecision()
        retry_after = await self._backend.retry_after(
            self._keys(client_ip, username),
            max_failures=current.max_failures,
            lockout_seconds=current.lockout_seconds,
        )
        return LoginThrottleDecision(
            blocked=retry_after > 0,
            retry_after_seconds=retry_after,
        )

    async def check_key(self, dimension: str, value: str) -> LoginThrottleDecision:
        current = await self._current_settings()
        if not current.enabled:
            return LoginThrottleDecision()
        retry_after = await self._backend.retry_after(
            (self._key(dimension, value),),
            max_failures=current.max_failures,
            lockout_seconds=current.lockout_seconds,
        )
        return LoginThrottleDecision(
            blocked=retry_after > 0,
            retry_after_seconds=retry_after,
        )

    async def register_failure(self, client_ip: str, username: str) -> None:
        current = await self._current_settings()
        if not current.enabled:
            return
        await self._backend.register_failure(
            self._keys(client_ip, username),
            max_failures=current.max_failures,
            window_seconds=current.window_seconds,
            lockout_seconds=current.lockout_seconds,
        )

    async def register_key_failure(self, dimension: str, value: str) -> None:
        current = await self._current_settings()
        if not current.enabled:
            return
        await self._backend.register_failure(
            (self._key(dimension, value),),
            max_failures=current.max_failures,
            window_seconds=current.window_seconds,
            lockout_seconds=current.lockout_seconds,
        )

    async def register_success(self, username: str) -> None:
        current = await self._current_settings()
        if not current.enabled:
            return
        await self._backend.clear(self._key("username", canonical_stable_code(username)))

    async def clear_key(self, dimension: str, value: str) -> None:
        current = await self._current_settings()
        if not current.enabled:
            return
        await self._backend.clear(self._key(dimension, value))

    def _keys(self, client_ip: str, username: str) -> tuple[str, str]:
        return (
            self._key("ip", client_ip.strip() or "unknown"),
            self._key("username", canonical_stable_code(username)),
        )

    def _key(self, dimension: str, value: str) -> str:
        digest = hashlib.sha256(value.encode("utf-8")).hexdigest()
        return f"{self._prefix}:{self._namespace}:{dimension}:{digest}"


def validate_login_throttle_configuration(
    settings: LoginThrottleSettings,
    *,
    redis_enabled: bool,
) -> None:
    """Require shared counters whenever login throttling is enabled."""

    if settings.enabled and not redis_enabled:
        raise RuntimeError("Redis must be enabled when login throttling is enabled.")


def _int_value(value: object) -> int:
    if not isinstance(value, (str, bytes, bytearray, int, float)):
        return 0
    try:
        return int(value or 0)
    except (TypeError, ValueError):
        return 0
