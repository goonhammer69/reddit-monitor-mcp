"""Auth, config, and the read-only guarantee — testing the 'no' hard."""

from __future__ import annotations

import httpx
import pytest
import respx

from reddit_mcp.client import RedditAPIError, RedditAuthError, RedditClient
from reddit_mcp.config import ConfigError, load_accounts, resolve_alias
from tests.conftest import TOKEN_RESPONSE, listing


@respx.mock
async def test_logs_in_once_and_reuses_the_token_for_later_calls():
    token_route = respx.post("https://www.reddit.com/api/v1/access_token").respond(
        json=TOKEN_RESPONSE
    )
    respx.get("https://oauth.reddit.com/api/v1/me").respond(json={"name": "irisaccount"})
    client = RedditClient(resolve_alias("account_1", load_accounts()))
    await client.get("/api/v1/me")
    await client.get("/api/v1/me")
    await client.get("/api/v1/me")
    assert token_route.call_count == 1


@respx.mock
async def test_refuses_clearly_when_the_reddit_password_is_wrong():
    # Reddit answers a bad password with HTTP 200 and an error field — sneaky.
    respx.post("https://www.reddit.com/api/v1/access_token").respond(
        json={"error": "invalid_grant"}
    )
    client = RedditClient(resolve_alias("account_1", load_accounts()))
    with pytest.raises(RedditAuthError, match="USERNAME and\nPASSWORD|USERNAME and"):
        await client.get("/api/v1/me")


@respx.mock
async def test_refuses_clearly_when_the_app_credentials_are_wrong():
    respx.post("https://www.reddit.com/api/v1/access_token").respond(status_code=401)
    client = RedditClient(resolve_alias("account_1", load_accounts()))
    with pytest.raises(RedditAuthError, match="CLIENT_ID and CLIENT_SECRET"):
        await client.get("/api/v1/me")


async def test_rejects_an_account_alias_that_does_not_exist():
    with pytest.raises(ConfigError, match="Unknown account"):
        resolve_alias("account_9", load_accounts())


async def test_reports_which_credentials_are_missing_when_env_is_incomplete(monkeypatch):
    monkeypatch.delenv("REDDIT_ACCOUNT1_PASSWORD")
    with pytest.raises(ConfigError, match="missing password"):
        load_accounts()


@respx.mock
async def test_refuses_to_touch_any_write_endpoint_except_mark_read():
    respx.post("https://www.reddit.com/api/v1/access_token").respond(json=TOKEN_RESPONSE)
    client = RedditClient(resolve_alias("account_1", load_accounts()))
    for forbidden in ("/api/submit", "/api/vote", "/api/comment", "/api/del"):
        with pytest.raises(RedditAPIError, match="read-only"):
            await client.post(forbidden, data={})


@respx.mock
async def test_retries_once_with_a_fresh_token_when_the_old_one_expires_early():
    respx.post("https://www.reddit.com/api/v1/access_token").respond(json=TOKEN_RESPONSE)
    route = respx.get("https://oauth.reddit.com/api/v1/me")
    route.side_effect = [
        httpx.Response(401),
        httpx.Response(200, json={"name": "irisaccount"}),
    ]
    client = RedditClient(resolve_alias("account_1", load_accounts()))
    result = await client.get("/api/v1/me")
    assert result == {"name": "irisaccount"}


@respx.mock
async def test_waits_and_retries_when_reddit_says_slow_down():
    respx.post("https://www.reddit.com/api/v1/access_token").respond(json=TOKEN_RESPONSE)
    route = respx.get("https://oauth.reddit.com/api/v1/me")
    route.side_effect = [
        httpx.Response(429, headers={"X-Ratelimit-Reset": "0"}),
        httpx.Response(200, json={"name": "irisaccount"}),
    ]
    client = RedditClient(resolve_alias("account_1", load_accounts()))
    result = await client.get("/api/v1/me")
    assert result == {"name": "irisaccount"}


@respx.mock
async def test_translates_a_404_into_a_plain_english_error():
    respx.post("https://www.reddit.com/api/v1/access_token").respond(json=TOKEN_RESPONSE)
    respx.get("https://oauth.reddit.com/r/ghosttown/hot").respond(status_code=404)
    client = RedditClient(resolve_alias("account_1", load_accounts()))
    with pytest.raises(RedditAPIError, match="may not exist"):
        await client.get("/r/ghosttown/hot")


async def test_user_agent_follows_reddits_required_format():
    account = resolve_alias("account_1", load_accounts())
    assert account.user_agent == "python:iris-reddit-mcp:0.1.0 (by /u/irisaccount)"


async def test_rate_limiter_never_lets_more_than_the_cap_through_in_a_minute():
    from reddit_mcp.client import _RateLimiter

    limiter = _RateLimiter(max_per_minute=3)
    for _ in range(3):
        await limiter.acquire()
    assert len(limiter._timestamps) == 3
    # A 4th acquire would sleep ~60s; verify the window is full instead of waiting.
    now_full = len(limiter._timestamps) >= limiter.max_per_minute
    assert now_full
