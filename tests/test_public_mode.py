"""Keyless public mode: logged-out browsing for when no credentials exist."""

from __future__ import annotations

import pytest
import respx

from reddit_mcp import server
from reddit_mcp.client import PublicRedditClient, RedditAPIError
from reddit_mcp.config import ConfigError
from tests.conftest import listing, post_data

ALL_CRED_VARS = [
    f"REDDIT_ACCOUNT{n}_{key}"
    for n in (1, 2)
    for key in ("CLIENT_ID", "CLIENT_SECRET", "USERNAME", "PASSWORD")
]


def clear_credentials(monkeypatch):
    for var in ALL_CRED_VARS:
        monkeypatch.delenv(var, raising=False)


@respx.mock
async def test_falls_back_to_public_reddit_when_no_credentials_are_configured(monkeypatch):
    clear_credentials(monkeypatch)
    route = respx.get("https://www.reddit.com/r/houseplants/hot.json").respond(
        json=listing(post_data(subreddit="houseplants", over_18=False))
    )
    result = await server.get_subreddit_feed("houseplants")
    assert route.called
    assert result["posts"][0]["subreddit"] == "houseplants"


@respx.mock
async def test_explicit_public_account_skips_login_even_when_credentials_exist():
    route = respx.get("https://www.reddit.com/r/houseplants/hot.json").respond(
        json=listing(post_data(subreddit="houseplants", over_18=False))
    )
    result = await server.get_subreddit_feed("houseplants", account="public")
    assert route.called
    assert len(result["posts"]) == 1
    # No token request happened — public mode never logs in.
    token_calls = [c for c in respx.calls if "access_token" in str(c.request.url)]
    assert token_calls == []


async def test_inbox_tools_explain_whats_missing_instead_of_going_public(monkeypatch):
    clear_credentials(monkeypatch)
    with pytest.raises(ConfigError, match="No Reddit accounts configured"):
        await server.get_inbox()


async def test_public_client_physically_cannot_write():
    assert not hasattr(PublicRedditClient(), "post")


@respx.mock
async def test_public_mode_blames_the_nsfw_wall_when_reddit_refuses():
    respx.get("https://www.reddit.com/r/somesub/hot.json").respond(status_code=403)
    with pytest.raises(RedditAPIError, match="NSFW"):
        await PublicRedditClient().get("/r/somesub/hot")


@respx.mock
async def test_competitor_scan_still_works_in_public_mode_with_nothing_to_exclude(monkeypatch):
    clear_credentials(monkeypatch)
    respx.get("https://www.reddit.com/r/houseplants/hot.json").respond(
        json=listing(post_data(author="some_grower", over_18=False))
    )
    result = await server.get_competitor_posts("houseplants")
    assert result["excluded_accounts"] == []
    assert len(result["posts"]) == 1
