"""Authenticated, rate-limited Reddit API client — one per account.

Auth: OAuth2 password grant ("script" app). The access token is cached and
reused until shortly before expiry, so a batch of tool calls costs one
token request, not twenty.

Rate limiting: a sliding 60-second window capped below Reddit's allowance,
plus obedience to the X-Ratelimit-Remaining/Reset headers Reddit sends
back. On 429 the client backs off and retries instead of failing.

Strictly read-only by design: the only POST this client ever makes outside
token fetching is /api/read_message (marking your own inbox read), which is
allowlisted explicitly.
"""

from __future__ import annotations

import asyncio
import time
from collections import deque
from typing import Any

import httpx

from .config import AccountConfig

TOKEN_URL = "https://www.reddit.com/api/v1/access_token"
API_BASE = "https://oauth.reddit.com"
PUBLIC_BASE = "https://www.reddit.com"

# Reddit allows 60 requests/min per OAuth client; stay politely under it.
MAX_REQUESTS_PER_MINUTE = 55
TOKEN_EXPIRY_MARGIN_SECONDS = 60

# The single non-GET endpoint this read-only server is allowed to touch.
ALLOWED_POST_PATHS = frozenset({"/api/read_message"})


class RedditAPIError(Exception):
    """A Reddit API call failed in a way the caller should hear about."""


class RedditAuthError(RedditAPIError):
    """Authentication failed — almost always bad credentials in .env."""


class _RateLimiter:
    """Sliding-window limiter: at most N request timestamps per 60 seconds."""

    def __init__(self, max_per_minute: int = MAX_REQUESTS_PER_MINUTE):
        self.max_per_minute = max_per_minute
        self._timestamps: deque[float] = deque()
        self._lock = asyncio.Lock()

    async def acquire(self) -> None:
        async with self._lock:
            while True:
                now = time.monotonic()
                while self._timestamps and now - self._timestamps[0] > 60:
                    self._timestamps.popleft()
                if len(self._timestamps) < self.max_per_minute:
                    self._timestamps.append(now)
                    return
                wait = 60 - (now - self._timestamps[0]) + 0.05
                await asyncio.sleep(wait)


class PublicRedditClient:
    """Unauthenticated client for public Reddit JSON — no account, no login.

    Sees exactly what a logged-out visitor sees, which means NO 18+ content:
    NSFW subreddits and profiles are invisible in this mode. Useful for
    monitoring SFW subreddits without any API credentials. Deliberately has
    no post() at all — public mode cannot change anything, anywhere.
    """

    user_agent = "python:iris-reddit-mcp:0.1.0 (public read-only mode)"

    def __init__(self, http: httpx.AsyncClient | None = None):
        self._http = http or httpx.AsyncClient(timeout=30, follow_redirects=True)
        # Unauthenticated access gets far less tolerance than OAuth — go gently.
        self._limiter = _RateLimiter(max_per_minute=20)

    async def aclose(self) -> None:
        await self._http.aclose()

    async def get(
        self, path: str, params: dict[str, Any] | None = None, _retried: bool = False
    ) -> Any:
        await self._limiter.acquire()
        url = PUBLIC_BASE + path + ("" if path.endswith(".json") else ".json")
        response = await self._http.get(
            url,
            params={"raw_json": 1, **(params or {})},
            headers={"User-Agent": self.user_agent},
        )
        if response.status_code == 429 and not _retried:
            await asyncio.sleep(10)
            return await self.get(path, params=params, _retried=True)
        if response.status_code in (401, 403):
            raise RedditAPIError(
                f"Public Reddit refused {path} (HTTP {response.status_code}). "
                "Logged-out access cannot see NSFW/private subreddits, and Reddit "
                "blocks unauthenticated requests from many networks (cloud IPs "
                "especially). Configure account credentials for full access."
            )
        if response.status_code == 404:
            raise RedditAPIError(
                f"Public Reddit returned 404 for {path}. The subreddit, user, or "
                "post may not exist — or may be NSFW/quarantined, which is "
                "invisible when logged out."
            )
        response.raise_for_status()
        return response.json() if response.content else {}


class RedditClient:
    def __init__(self, account: AccountConfig, http: httpx.AsyncClient | None = None):
        self.account = account
        self._http = http or httpx.AsyncClient(timeout=30)
        self._token: str | None = None
        self._token_expires_at: float = 0.0
        self._token_lock = asyncio.Lock()
        self._limiter = _RateLimiter()

    async def aclose(self) -> None:
        await self._http.aclose()

    # -- auth ---------------------------------------------------------------

    async def _get_token(self) -> str:
        async with self._token_lock:
            if self._token and time.monotonic() < self._token_expires_at:
                return self._token
            response = await self._http.post(
                TOKEN_URL,
                auth=(self.account.client_id, self.account.client_secret),
                data={
                    "grant_type": "password",
                    "username": self.account.username,
                    "password": self.account.password,
                },
                headers={"User-Agent": self.account.user_agent},
            )
            if response.status_code in (401, 403):
                raise RedditAuthError(
                    f"Reddit rejected the app credentials for {self.account.alias} "
                    f"(HTTP {response.status_code}). Check CLIENT_ID and CLIENT_SECRET "
                    "in .env — and that the app is registered as type 'script'."
                )
            response.raise_for_status()
            payload = response.json()
            if "access_token" not in payload:
                # Wrong username/password comes back 200 with an error field.
                raise RedditAuthError(
                    f"Reddit refused the login for {self.account.alias}: "
                    f"{payload.get('error', 'unknown error')}. Check USERNAME and "
                    "PASSWORD in .env. (2FA must be OFF for script apps.)"
                )
            self._token = payload["access_token"]
            expires_in = float(payload.get("expires_in", 3600))
            self._token_expires_at = (
                time.monotonic() + expires_in - TOKEN_EXPIRY_MARGIN_SECONDS
            )
            return self._token

    # -- requests -----------------------------------------------------------

    async def get(self, path: str, params: dict[str, Any] | None = None) -> Any:
        return await self._request("GET", path, params=params)

    async def post(self, path: str, data: dict[str, Any] | None = None) -> Any:
        if path not in ALLOWED_POST_PATHS:
            raise RedditAPIError(
                f"Refusing POST to {path}: this server is read-only. "
                f"Allowed POST endpoints: {sorted(ALLOWED_POST_PATHS)}."
            )
        return await self._request("POST", path, data=data)

    async def _request(
        self,
        method: str,
        path: str,
        params: dict[str, Any] | None = None,
        data: dict[str, Any] | None = None,
        _retried_auth: bool = False,
    ) -> Any:
        await self._limiter.acquire()
        token = await self._get_token()
        merged_params = {"raw_json": 1, **(params or {})}
        response = await self._http.request(
            method,
            API_BASE + path,
            params=merged_params,
            data=data,
            headers={
                "Authorization": f"Bearer {token}",
                "User-Agent": self.account.user_agent,
            },
        )

        if response.status_code == 401 and not _retried_auth:
            # Token died early — drop it and try once more with a fresh one.
            self._token = None
            return await self._request(
                method, path, params=params, data=data, _retried_auth=True
            )

        if response.status_code == 429:
            reset = response.headers.get("X-Ratelimit-Reset", "10")
            try:
                wait = min(float(reset), 60.0)
            except ValueError:
                wait = 10.0
            await asyncio.sleep(wait)
            return await self._request(
                method, path, params=params, data=data, _retried_auth=_retried_auth
            )

        if response.status_code == 403:
            raise RedditAPIError(
                f"Reddit returned 403 Forbidden for {path} on {self.account.alias}. "
                "Usually: private/banned subreddit, or the account lacks access."
            )
        if response.status_code == 404:
            raise RedditAPIError(
                f"Reddit returned 404 Not Found for {path}. "
                "The subreddit, user, or post may not exist — or may be deleted."
            )
        response.raise_for_status()

        if not response.content:
            return {}
        return response.json()
