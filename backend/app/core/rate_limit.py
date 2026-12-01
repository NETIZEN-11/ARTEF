import time
from functools import wraps

from fastapi import HTTPException, Request, status
from redis import asyncio as aioredis

from app.core.config import get_settings
from app.core.logging import get_logger

settings = get_settings()
logger = get_logger(__name__)


class RedisRateLimiter:
    def __init__(self):
        self.redis_client = None
        self._initialized = False

    async def _ensure_client(self):
        if not self._initialized:
            try:
                self.redis_client = await aioredis.from_url(
                    settings.REDIS_URL,
                    encoding="utf-8",
                    decode_responses=True
                )
                self._initialized = True
            except Exception as e:
                logger.warning("redis_connection_failed", error=str(e))
                self.redis_client = None

    async def check_rate_limit(
        self, key: str, limit: int = None, window: int = None
    ) -> tuple[bool, int, int]:
        limit = limit or settings.RATE_LIMIT_REQUESTS
        window = window or settings.RATE_LIMIT_WINDOW_SECONDS

        await self._ensure_client()

        if not self.redis_client:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Rate limiting service unavailable",
            )

        try:
            pipe = self.redis_client.pipeline()
            now = time.time()
            key_with_prefix = f"ratelimit:{key}"

            pipe.zremrangebyscore(key_with_prefix, 0, now - window)
            pipe.zcard(key_with_prefix)
            pipe.zadd(key_with_prefix, {str(now): now})
            pipe.expire(key_with_prefix, window + 1)

            results = await pipe.execute()
            current = results[1]

            if current >= limit:
                oldest = await self.redis_client.zrange(key_with_prefix, 0, 0, withscores=True)
                if oldest:
                    retry_after = int(oldest[0][1] + window - now) + 1
                else:
                    retry_after = window
                return False, current, max(retry_after, 1)

            return True, current + 1, window

        except Exception as e:
            logger.error("rate_limit_check_failed", error=str(e))
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Rate limiting service unavailable",
            ) from e

    async def get_remaining(self, key: str, limit: int = None, window: int = None) -> int:
        limit = limit or settings.RATE_LIMIT_REQUESTS
        window = window or settings.RATE_LIMIT_WINDOW_SECONDS

        await self._ensure_client()

        if not self.redis_client:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Rate limiting service unavailable",
            )

        try:
            now = time.time()
            key_with_prefix = f"ratelimit:{key}"

            await self.redis_client.zremrangebyscore(key_with_prefix, 0, now - window)
            current = await self.redis_client.zcard(key_with_prefix)

            return max(0, limit - current)
        except Exception:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Rate limiting service unavailable",
            )


class RateLimiter:
    """In-process sliding-window limiter.

    Used outside production (single-process deployments and tests). The key
    space is bounded so that an attacker rotating paths or source addresses
    cannot grow the dictionary without limit.
    """

    MAX_KEYS = 10_000

    def __init__(self):
        self._windows: dict[str, list[float]] = {}
        self._cleanup_interval = 60
        self._last_cleanup = time.time()

    def _cleanup(self):
        now = time.time()
        if now - self._last_cleanup > self._cleanup_interval:
            cutoff = now - settings.RATE_LIMIT_WINDOW_SECONDS
            for key in list(self._windows.keys()):
                self._windows[key] = [ts for ts in self._windows[key] if ts > cutoff]
                if not self._windows[key]:
                    del self._windows[key]
            self._last_cleanup = now

        # Bound the key space: drop the oldest keys when the limit is reached.
        if len(self._windows) > self.MAX_KEYS:
            overflow = len(self._windows) - self.MAX_KEYS
            oldest = sorted(self._windows, key=lambda k: self._windows[k][-1] if self._windows[k] else 0)
            for key in oldest[:overflow]:
                del self._windows[key]

    def check_rate_limit(
        self, key: str, limit: int = None, window: int = None
    ) -> tuple[bool, int, int]:
        limit = limit or settings.RATE_LIMIT_REQUESTS
        window = window or settings.RATE_LIMIT_WINDOW_SECONDS
        self._cleanup()

        now = time.time()
        cutoff = now - window

        if key not in self._windows:
            self._windows[key] = []

        self._windows[key] = [ts for ts in self._windows[key] if ts > cutoff]
        current = len(self._windows[key])

        if current >= limit:
            retry_after = int(self._windows[key][0] + window - now) + 1
            return False, current, max(retry_after, 1)

        self._windows[key].append(now)
        return True, current + 1, window

    def get_remaining(self, key: str, limit: int = None, window: int = None) -> int:
        limit = limit or settings.RATE_LIMIT_REQUESTS
        window = window or settings.RATE_LIMIT_WINDOW_SECONDS
        self._cleanup()

        now = time.time()
        cutoff = now - window

        if key not in self._windows:
            return limit

        current = len([ts for ts in self._windows[key] if ts > cutoff])
        return max(0, limit - current)


class InMemoryRateLimiter(RateLimiter):
    async def check_rate_limit(
        self, key: str, limit: int = None, window: int = None
    ) -> tuple[bool, int, int]:
        return super().check_rate_limit(key, limit, window)

    async def get_remaining(self, key: str, limit: int = None, window: int = None) -> int:
        return super().get_remaining(key, limit, window)


rate_limiter = RedisRateLimiter() if settings.is_production else InMemoryRateLimiter()


def _trusted_proxy_ips() -> set[str]:
    """Proxy addresses whose X-Forwarded-For header may be trusted.

    Configured through ``TRUSTED_PROXY_IPS``; the default covers loopback
    only, which is correct for a local development server. In a container
    deployment the real proxy addresses must be configured explicitly,
    otherwise every request is attributed to the proxy and the limit becomes
    global.
    """
    configured = settings.TRUSTED_PROXY_IPS
    return {ip.strip() for ip in configured.split(",") if ip.strip()}


def _get_client_ip(request: Request) -> str:
    """
    Get client IP with protection against spoofing.
    Only trusts X-Forwarded-For from known proxy IPs.
    """
    client_ip = request.client.host if request.client else "unknown"

    if client_ip in _trusted_proxy_ips():
        xff = request.headers.get("x-forwarded-for")
        if xff:
            ips = [ip.strip() for ip in xff.split(",")]
            if ips:
                return ips[0]

    return client_ip


async def rate_limit_dependency(
    request: Request,
    limit: int = None,
    window: int = None,
) -> None:
    client_ip = _get_client_ip(request)
    user_key = getattr(request.state, "user_id", None) or client_ip
    key = f"{user_key}:{request.url.path}"
    allowed, current, retry_after = await rate_limiter.check_rate_limit(key, limit, window)

    remaining = max(0, (limit or settings.RATE_LIMIT_REQUESTS) - current)

    request.state.rate_limit_limit = limit or settings.RATE_LIMIT_REQUESTS
    request.state.rate_limit_remaining = remaining
    request.state.rate_limit_reset = retry_after

    if not allowed:
        from app.monitoring import security_metrics

        security_metrics.record_rate_limit_hit(request.url.path, client_ip)
        logger.warning(
            "rate_limit_exceeded",
            client_ip=client_ip,
            path=request.url.path,
            limit=limit or settings.RATE_LIMIT_REQUESTS,
            window=window or settings.RATE_LIMIT_WINDOW_SECONDS,
        )
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Rate limit exceeded",
            headers={
                "X-RateLimit-Limit": str(limit or settings.RATE_LIMIT_REQUESTS),
                "X-RateLimit-Remaining": "0",
                "X-RateLimit-Reset": str(retry_after),
                "Retry-After": str(retry_after),
            },
        )


def rate_limit(limit: int = None, window: int = None):
    def decorator(func):
        @wraps(func)
        async def wrapper(*args, **kwargs):
            request = kwargs.get("request") or (
                args[0] if args and isinstance(args[0], Request) else None
            )
            if request:
                client_ip = _get_client_ip(request)
                key = f"{client_ip}:{request.url.path}"
                # `check_rate_limit` is a coroutine on both limiter
                # implementations; without `await` the result was a coroutine
                # object, which is always truthy, so the limit never applied.
                allowed, current, retry_after = await rate_limiter.check_rate_limit(
                    key, limit, window
                )
                if not allowed:
                    from app.monitoring import security_metrics

                    security_metrics.record_rate_limit_hit(request.url.path, client_ip)
                    raise HTTPException(
                        status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                        detail="Rate limit exceeded",
                        headers={
                            "X-RateLimit-Limit": str(limit or settings.RATE_LIMIT_REQUESTS),
                            "X-RateLimit-Remaining": "0",
                            "X-RateLimit-Reset": str(retry_after),
                            "Retry-After": str(retry_after),
                        },
                    )
            return await func(*args, **kwargs)

        return wrapper

    return decorator
