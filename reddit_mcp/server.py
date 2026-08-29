"""Reddit monitoring MCP server — read-only, two accounts.

Seventeen tools across six groups: inbox, post performance, subreddit
activity, mentions/discovery, account health, timing analytics, and market
scan. Every tool takes an optional `account` parameter ("account_1" or
"account_2"); omitted means the default account from .env.

Run: python -m reddit_mcp.server   (stdio transport)
"""

from __future__ import annotations

from typing import Any, Literal

from fastmcp import FastMCP

from . import analytics
from .client import PublicRedditClient, RedditAPIError, RedditClient
from .config import ConfigError, load_accounts, resolve_alias
from .parsing import comment_tree, listing_children, summarize_message, summarize_post
from .snapshots import read_snapshots_for_post, record_post_snapshots

mcp = FastMCP(
    "reddit-monitor",
    instructions=(
        "Read-only Reddit monitoring for two accounts. Tools accept an optional "
        "`account` parameter: 'account_1' or 'account_2'. Nothing here can post, "
        "vote, or reply — the only state it can change is marking the account's "
        "own inbox messages read. Subreddit/search tools also accept "
        "account='public' (automatic when no credentials are configured): "
        "keyless logged-out browsing, which cannot see NSFW content."
    ),
)

_clients: dict[str, RedditClient] = {}
_public_client: PublicRedditClient | None = None


def get_public_client() -> PublicRedditClient:
    global _public_client
    if _public_client is None:
        _public_client = PublicRedditClient()
    return _public_client


def get_reader(account: str | None) -> RedditClient | PublicRedditClient:
    """For tools that only read public data: an authenticated client when one
    is available, else the logged-out public window (SFW only)."""
    if account == "public":
        return get_public_client()
    try:
        return get_client(account)
    except ConfigError:
        if account is None:
            try:
                load_accounts()
            except ConfigError:
                # Nothing configured at all — public mode is better than failing.
                return get_public_client()
        raise


def get_client(account: str | None) -> RedditClient:
    accounts = load_accounts()
    cfg = resolve_alias(account, accounts)
    if cfg.alias not in _clients:
        _clients[cfg.alias] = RedditClient(cfg)
    return _clients[cfg.alias]


def _alias(client: RedditClient | PublicRedditClient) -> str:
    account = getattr(client, "account", None)
    return account.alias if account else "public"


def other_client(account: str | None) -> RedditClient | None:
    """The second witness: the configured account that is NOT `account`."""
    accounts = load_accounts()
    cfg = resolve_alias(account, accounts)
    for alias, other_cfg in accounts.items():
        if alias != cfg.alias:
            if alias not in _clients:
                _clients[alias] = RedditClient(other_cfg)
            return _clients[alias]
    return None


async def _paginate(
    client: RedditClient, path: str, params: dict[str, Any], max_items: int
) -> list[dict[str, Any]]:
    """Follow `after` cursors until max_items collected or the listing ends."""
    items: list[dict[str, Any]] = []
    after: str | None = None
    while len(items) < max_items:
        page_params = {**params, "limit": min(100, max_items - len(items))}
        if after:
            page_params["after"] = after
        payload = await client.get(path, params=page_params)
        children = listing_children(payload)
        if not children:
            break
        items.extend(children)
        after = payload.get("data", {}).get("after")
        if not after:
            break
    return items[:max_items]


# ---------------------------------------------------------------------------
# Inbox & messages
# ---------------------------------------------------------------------------


@mcp.tool(annotations={"readOnlyHint": True})
async def get_inbox(account: str | None = None, limit: int = 25) -> dict[str, Any]:
    """Unread inbox: private messages, comment replies, and username mentions."""
    client = get_client(account)
    payload = await client.get("/message/unread", params={"limit": min(limit, 100)})
    messages = [summarize_message(m) for m in listing_children(payload)]
    return {"account": client.account.alias, "unread_count": len(messages), "messages": messages}


@mcp.tool(annotations={"readOnlyHint": True})
async def get_messages(
    account: str | None = None,
    box: Literal["inbox", "sent"] = "inbox",
    limit: int = 25,
    from_user: str | None = None,
) -> dict[str, Any]:
    """Message history from the inbox or sent box, optionally filtered to one user."""
    client = get_client(account)
    fetch = min(limit * 4, 200) if from_user else limit
    raw = await _paginate(client, f"/message/{box}", {}, fetch)
    messages = [summarize_message(m) for m in raw]
    if from_user:
        wanted = from_user.lstrip("u/").lower()
        key = "from" if box == "inbox" else "to"
        messages = [m for m in messages if (m.get(key) or "").lower() == wanted]
    return {"account": client.account.alias, "box": box, "messages": messages[:limit]}


@mcp.tool(annotations={"readOnlyHint": False, "destructiveHint": False, "idempotentHint": True})
async def mark_read(message_ids: list[str], account: str | None = None) -> dict[str, Any]:
    """Mark inbox messages as read. Accepts ids from get_inbox (bare or fullname)."""
    client = get_client(account)
    fullnames = [mid if "_" in mid else f"t4_{mid}" for mid in message_ids]
    await client.post("/api/read_message", data={"id": ",".join(fullnames)})
    return {"account": client.account.alias, "marked_read": fullnames}


# ---------------------------------------------------------------------------
# Post performance
# ---------------------------------------------------------------------------


@mcp.tool(annotations={"readOnlyHint": True})
async def get_my_posts(account: str | None = None, limit: int = 25) -> dict[str, Any]:
    """The account's recent posts with score, comments, upvote ratio, and age.

    Side effect: appends a metrics snapshot per post to the local snapshot
    file, building the over-time record the timing tools use.
    """
    client = get_client(account)
    raw = await _paginate(
        client, f"/user/{client.account.username}/submitted", {"sort": "new"}, limit
    )
    posts = [summarize_post(p) for p in raw]
    record_post_snapshots(client.account.alias, posts)
    return {"account": client.account.alias, "posts": posts}


@mcp.tool(annotations={"readOnlyHint": True})
async def get_post_details(
    post_id: str, account: str | None = None, max_comments: int = 100
) -> dict[str, Any]:
    """Deep dive on one post: metrics, full comment tree, and its recorded
    engagement history from previous snapshots."""
    client = get_reader(account)
    clean_id = post_id.removeprefix("t3_")
    payload = await client.get(f"/comments/{clean_id}", params={"limit": max_comments})
    if not isinstance(payload, list) or len(payload) < 2:
        raise RedditAPIError(f"Unexpected response shape for post {post_id}.")
    post_children = listing_children(payload[0])
    if not post_children:
        raise RedditAPIError(f"Post {post_id} not found.")
    post = summarize_post(post_children[0])
    record_post_snapshots(_alias(client), [post])
    return {
        "account": _alias(client),
        "post": post,
        "comments": comment_tree(payload[1]),
        "engagement_history": read_snapshots_for_post(post["id"]),
    }


@mcp.tool(annotations={"readOnlyHint": True})
async def check_post_visibility(
    post_id: str, account: str | None = None, scan_depth: int = 300
) -> dict[str, Any]:
    """Detect silent removals: is this post actually visible in its subreddit's
    /new listing, or does it only exist on the profile?"""
    client = get_reader(account)
    fullname = post_id if post_id.startswith("t3_") else f"t3_{post_id}"
    info = await client.get("/api/info", params={"id": fullname})
    children = listing_children(info)
    if not children:
        return {"post_id": post_id, "exists": False, "verdict": "Post not found at all."}
    post = summarize_post(children[0])

    found_in_new = False
    scanned = 0
    after: str | None = None
    created = post.get("created_utc") or 0
    while scanned < scan_depth and not found_in_new:
        params: dict[str, Any] = {"limit": 100}
        if after:
            params["after"] = after
        payload = await client.get(f"/r/{post['subreddit']}/new", params=params)
        page = listing_children(payload)
        if not page:
            break
        scanned += len(page)
        for candidate in page:
            if candidate.get("id") == post["id"]:
                found_in_new = True
                break
        # Stop once the listing has scrolled past the post's timestamp.
        if page and (page[-1].get("created_utc") or 0) < created:
            break
        after = payload.get("data", {}).get("after")
        if not after:
            break

    removed_flag = post.get("removed_by_category")
    if removed_flag:
        verdict = f"REMOVED — Reddit marks it removed_by_category={removed_flag}."
    elif found_in_new:
        verdict = "Visible — the post appears in the subreddit's /new listing."
    elif scanned >= scan_depth and not found_in_new:
        verdict = (
            f"Inconclusive — scanned {scanned} newest posts without reaching the "
            "post's timestamp. Busy subreddit; raise scan_depth to keep looking."
        )
    else:
        verdict = (
            "LIKELY SILENTLY REMOVED — the post exists on the profile but did not "
            "appear in the subreddit's /new listing where its timestamp belongs."
        )
    return {
        "post_id": post["id"],
        "subreddit": post["subreddit"],
        "exists": True,
        "removed_by_category": removed_flag,
        "found_in_new_listing": found_in_new,
        "posts_scanned": scanned,
        "verdict": verdict,
        "post": post,
    }


# ---------------------------------------------------------------------------
# Subreddit activity
# ---------------------------------------------------------------------------


@mcp.tool(annotations={"readOnlyHint": True})
async def get_subreddit_feed(
    subreddit: str,
    sort: Literal["hot", "new", "rising"] = "hot",
    limit: int = 25,
    account: str | None = None,
) -> dict[str, Any]:
    """Current posts in a subreddit (hot, new, or rising)."""
    client = get_reader(account)
    sub = subreddit.removeprefix("r/")
    raw = await _paginate(client, f"/r/{sub}/{sort}", {}, limit)
    return {"subreddit": sub, "sort": sort, "posts": [summarize_post(p) for p in raw]}


@mcp.tool(annotations={"readOnlyHint": True})
async def get_subreddit_rules(subreddit: str, account: str | None = None) -> dict[str, Any]:
    """A subreddit's rules plus its posting requirements (flair, title rules)
    where Reddit exposes them."""
    client = get_reader(account)
    sub = subreddit.removeprefix("r/")
    rules_payload = await client.get(f"/r/{sub}/about/rules")
    rules = [
        {
            "rule": rule.get("short_name"),
            "description": rule.get("description"),
            "applies_to": rule.get("kind"),
        }
        for rule in rules_payload.get("rules", [])
    ]
    requirements: dict[str, Any] | str
    try:
        req = await client.get(f"/api/v1/{sub}/post_requirements")
        requirements = {
            "flair_required": req.get("is_flair_required"),
            "title_rules": req.get("title_text_regexes") or [],
            "body_restriction": req.get("body_restriction_policy"),
            "domain_whitelist": req.get("domain_whitelist") or [],
        }
    except RedditAPIError:
        requirements = "not exposed by this subreddit"
    return {"subreddit": sub, "rules": rules, "post_requirements": requirements}


@mcp.tool(annotations={"readOnlyHint": True})
async def get_subreddit_sidebar(subreddit: str, account: str | None = None) -> dict[str, Any]:
    """Sidebar/description, key stats, and the moderator list for a subreddit."""
    client = get_reader(account)
    sub = subreddit.removeprefix("r/")
    about = (await client.get(f"/r/{sub}/about")).get("data", {})
    mods: list[str] | str
    try:
        mods_payload = await client.get(f"/r/{sub}/about/moderators")
        mods = [m.get("name") for m in mods_payload.get("data", {}).get("children", [])]
    except RedditAPIError:
        mods = "moderator list not visible to this account"
    return {
        "subreddit": sub,
        "title": about.get("title"),
        "subscribers": about.get("subscribers"),
        "active_users": about.get("accounts_active"),
        "over_18": about.get("over18"),
        "public_description": about.get("public_description"),
        "sidebar": about.get("description"),
        "moderators": mods,
    }


# ---------------------------------------------------------------------------
# Mentions & discovery
# ---------------------------------------------------------------------------


@mcp.tool(annotations={"readOnlyHint": True})
async def search_mentions(
    query: str,
    account: str | None = None,
    limit: int = 25,
    time_filter: Literal["hour", "day", "week", "month", "year", "all"] = "month",
) -> dict[str, Any]:
    """Search all of Reddit for a username or keyword (posts only — Reddit's
    search does not index comments; comment mentions arrive via get_inbox)."""
    client = get_reader(account)
    raw = await _paginate(
        client,
        "/search",
        {"q": query, "sort": "new", "t": time_filter, "include_over_18": "on"},
        limit,
    )
    return {"query": query, "results": [summarize_post(p) for p in raw]}


@mcp.tool(annotations={"readOnlyHint": True})
async def search_subreddit(
    subreddit: str,
    query: str,
    account: str | None = None,
    limit: int = 25,
    sort: Literal["relevance", "new", "top", "comments"] = "new",
) -> dict[str, Any]:
    """Search within one subreddit for keywords."""
    client = get_reader(account)
    sub = subreddit.removeprefix("r/")
    raw = await _paginate(
        client,
        f"/r/{sub}/search",
        {"q": query, "restrict_sr": 1, "sort": sort, "include_over_18": "on"},
        limit,
    )
    return {"subreddit": sub, "query": query, "results": [summarize_post(p) for p in raw]}


# ---------------------------------------------------------------------------
# Account health
# ---------------------------------------------------------------------------


@mcp.tool(annotations={"readOnlyHint": True})
async def get_account_stats(account: str | None = None) -> dict[str, Any]:
    """Karma breakdown, account age, and follower count for the account."""
    client = get_client(account)
    me = await client.get("/api/v1/me")
    about = (await client.get(f"/user/{client.account.username}/about")).get("data", {})
    return {
        "account": client.account.alias,
        "username": me.get("name"),
        "created_utc": me.get("created_utc"),
        "link_karma": me.get("link_karma"),
        "comment_karma": me.get("comment_karma"),
        "total_karma": me.get("total_karma"),
        "followers": about.get("subscribers"),
        "verified_email": me.get("has_verified_email"),
        "is_suspended": about.get("is_suspended", False),
    }


@mcp.tool(annotations={"readOnlyHint": True})
async def check_shadowban(account: str | None = None) -> dict[str, Any]:
    """Verify the account is visible to the rest of Reddit, using the OTHER
    configured account as an authenticated second witness."""
    client = get_client(account)
    witness = other_client(account)
    username = client.account.username
    if witness is None:
        return {
            "account": client.account.alias,
            "verdict": (
                "Cannot verify: no second account configured to act as witness. "
                "A shadowbanned account looks normal to itself — configure the "
                "other account in .env to enable this check."
            ),
        }
    try:
        about = (await witness.get(f"/user/{username}/about")).get("data", {})
        profile_visible = bool(about.get("name"))
    except RedditAPIError as exc:
        return {
            "account": client.account.alias,
            "checked_by": witness.account.alias,
            "profile_visible": False,
            "verdict": f"POSSIBLE SHADOWBAN — the witness account cannot see the profile ({exc}).",
        }
    submissions = listing_children(
        await witness.get(f"/user/{username}/submitted", params={"limit": 5})
    )
    posts_visible = len(submissions)
    verdict = (
        "Account visible — profile and recent posts appear normally to the witness account."
        if profile_visible
        else "POSSIBLE SHADOWBAN — profile not visible to the witness account."
    )
    return {
        "account": client.account.alias,
        "checked_by": witness.account.alias,
        "profile_visible": profile_visible,
        "recent_posts_visible_to_witness": posts_visible,
        "is_suspended_flag": about.get("is_suspended", False),
        "verdict": verdict,
    }


@mcp.tool(annotations={"readOnlyHint": True})
async def get_karma_breakdown(account: str | None = None) -> dict[str, Any]:
    """Karma earned per subreddit, highest first."""
    client = get_client(account)
    payload = await client.get("/api/v1/me/karma")
    rows = payload.get("data", []) if isinstance(payload, dict) else []
    breakdown = sorted(
        (
            {
                "subreddit": row.get("sr"),
                "post_karma": row.get("link_karma"),
                "comment_karma": row.get("comment_karma"),
            }
            for row in rows
        ),
        key=lambda r: (r["post_karma"] or 0) + (r["comment_karma"] or 0),
        reverse=True,
    )
    return {"account": client.account.alias, "karma_by_subreddit": breakdown}


# ---------------------------------------------------------------------------
# Timing & analytics
# ---------------------------------------------------------------------------


@mcp.tool(annotations={"readOnlyHint": True})
async def get_post_timing_data(
    account: str | None = None,
    max_posts: int = 200,
    timezone_name: str = "America/New_York",
) -> dict[str, Any]:
    """Historical post performance bucketed by day-of-week and hour posted,
    in the given timezone. Answers: when do my posts do best?"""
    client = get_client(account)
    raw = await _paginate(
        client, f"/user/{client.account.username}/submitted", {"sort": "new"}, max_posts
    )
    posts = [summarize_post(p) for p in raw]
    record_post_snapshots(client.account.alias, posts)
    return {"account": client.account.alias, **analytics.bucket_posts_by_time(posts, timezone_name)}


@mcp.tool(annotations={"readOnlyHint": True})
async def get_subreddit_activity_pattern(
    subreddit: str,
    account: str | None = None,
    timezone_name: str = "America/New_York",
) -> dict[str, Any]:
    """When a subreddit is most active: posting volume by hour (from /new) and
    when its winning posts were submitted (from this week's /top)."""
    client = get_reader(account)
    sub = subreddit.removeprefix("r/")
    new_raw = await _paginate(client, f"/r/{sub}/new", {}, 100)
    top_raw = await _paginate(client, f"/r/{sub}/top", {"t": "week"}, 100)
    new_posts = [summarize_post(p) for p in new_raw]
    top_posts = [summarize_post(p) for p in top_raw]
    return {"subreddit": sub, **analytics.activity_pattern(new_posts, top_posts, timezone_name)}


# ---------------------------------------------------------------------------
# Market scan
# ---------------------------------------------------------------------------


@mcp.tool(annotations={"readOnlyHint": True})
async def get_competitor_posts(
    subreddit: str,
    sort: Literal["hot", "new", "top"] = "hot",
    limit: int = 25,
    account: str | None = None,
) -> dict[str, Any]:
    """Recent posts in a target subreddit excluding both of our own accounts —
    what the rest of the market is doing."""
    client = get_reader(account)
    try:
        own_usernames = {cfg.username.lower() for cfg in load_accounts().values()}
    except ConfigError:
        own_usernames = set()  # public mode: no accounts to exclude
    sub = subreddit.removeprefix("r/")
    params = {"t": "week"} if sort == "top" else {}
    raw = await _paginate(client, f"/r/{sub}/{sort}", params, limit + len(own_usernames) * 5)
    posts = [
        summarize_post(p)
        for p in raw
        if (p.get("author") or "").lower() not in own_usernames
    ][:limit]
    return {"subreddit": sub, "sort": sort, "excluded_accounts": sorted(own_usernames), "posts": posts}


@mcp.tool(annotations={"readOnlyHint": True})
async def get_trending_flairs(
    subreddit: str,
    time_filter: Literal["day", "week", "month"] = "week",
    account: str | None = None,
) -> dict[str, Any]:
    """Which flairs/categories are getting traction in a subreddit, ranked by
    median score across this period's top posts."""
    client = get_reader(account)
    sub = subreddit.removeprefix("r/")
    raw = await _paginate(client, f"/r/{sub}/top", {"t": time_filter}, 100)
    posts = [summarize_post(p) for p in raw]
    return {
        "subreddit": sub,
        "time_filter": time_filter,
        "posts_analyzed": len(posts),
        "flairs": analytics.flair_trends(posts),
    }


def main() -> None:
    mcp.run()


if __name__ == "__main__":
    main()
