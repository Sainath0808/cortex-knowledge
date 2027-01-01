"""Redis-backed sliding-window rate limiter.

Keyed by the verified JWT subject when a valid access token is present,
otherwise by client IP, so rotating or forging bearer strings cannot mint
fresh buckets. Uses a sorted set per key: scores are timestamps; entries
older than the window are trimmed atomically in a pipeline.
"""
import time
import uuid

import redis.asyncio as aioredis
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse

from app.core.config import get_settings
from app.core.exceptions import AuthError
from app.core.security import decode_token

EXEMPT_PATHS = ("/api/v1/health", "/metrics", "/docs", "/openapi.json")

_redis: aioredis.Redis | None = None


def get_redis() -> aioredis.Redis:
    global _redis
    if _redis is None:
        _redis = aioredis.from_url(get_settings().redis_url, decode_responses=True)
    return _redis


def _identity(request: Request) -> str:
    scheme, _, token = request.headers.get("authorization", "").partition(" ")
    if scheme.lower() == "bearer" and token:
        try:
            return f"user:{decode_token(token)['sub']}"
        except AuthError:
            pass
    return f"ip:{request.client.host if request.client else 'unknown'}"


class RateLimitMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        if request.url.path.startswith(EXEMPT_PATHS) or request.method == "OPTIONS":
            return await call_next(request)

        settings = get_settings()
        key = f"ratelimit:{_identity(request)}"
        now = time.time()
        window = settings.rate_limit_window_seconds

        try:
            r = get_redis()
            async with r.pipeline(transaction=True) as pipe:
                pipe.zremrangebyscore(key, 0, now - window)
                pipe.zadd(key, {f"{now}:{uuid.uuid4().hex}": now})
                pipe.zcard(key)
                pipe.expire(key, window)
                _, _, count, _ = await pipe.execute()
        except Exception:
            # Fail open: never take the API down because Redis is unavailable.
            return await call_next(request)

        if count > settings.rate_limit_requests:
            return JSONResponse(
                status_code=429,
                content={"detail": "Rate limit exceeded"},
                headers={"retry-after": str(window)},
            )
        return await call_next(request)
