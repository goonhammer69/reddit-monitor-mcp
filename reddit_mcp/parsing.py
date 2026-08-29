"""Turn Reddit's raw API JSON into compact, readable summaries.

Reddit wraps everything in {"kind": ..., "data": ...} envelopes; these
helpers unwrap them and keep only the fields the monitoring tools care
about, so tool output stays small enough to read at a glance.
"""

from __future__ import annotations

import time
from typing import Any


def _age_string(created_utc: float | None) -> str:
    if not created_utc:
        return "unknown age"
    seconds = max(0, time.time() - created_utc)
    if seconds < 3600:
        return f"{int(seconds // 60)}m"
    if seconds < 86400:
        return f"{seconds / 3600:.1f}h"
    return f"{seconds / 86400:.1f}d"


def listing_children(payload: Any) -> list[dict[str, Any]]:
    """Unwrap a Listing envelope into its children's data dicts."""
    if not isinstance(payload, dict):
        return []
    children = payload.get("data", {}).get("children", [])
    return [child.get("data", {}) for child in children if isinstance(child, dict)]


def summarize_post(post: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": post.get("id"),
        "fullname": post.get("name"),
        "title": post.get("title"),
        "subreddit": post.get("subreddit"),
        "author": post.get("author"),
        "score": post.get("score"),
        "upvote_ratio": post.get("upvote_ratio"),
        "num_comments": post.get("num_comments"),
        "flair": post.get("link_flair_text"),
        "nsfw": post.get("over_18"),
        "created_utc": post.get("created_utc"),
        "age": _age_string(post.get("created_utc")),
        "removed_by_category": post.get("removed_by_category"),
        "url": f"https://www.reddit.com{post.get('permalink', '')}",
    }


def summarize_message(message: dict[str, Any]) -> dict[str, Any]:
    kind = "comment_reply" if message.get("was_comment") else "private_message"
    if message.get("type") == "username_mention":
        kind = "username_mention"
    return {
        "id": message.get("id"),
        "fullname": message.get("name"),
        "kind": kind,
        "from": message.get("author"),
        "to": message.get("dest"),
        "subject": message.get("subject"),
        "body": message.get("body"),
        "subreddit": message.get("subreddit"),
        "is_new": message.get("new"),
        "created_utc": message.get("created_utc"),
        "age": _age_string(message.get("created_utc")),
    }


def summarize_comment(comment: dict[str, Any], max_body: int = 500) -> dict[str, Any]:
    body = comment.get("body") or ""
    if len(body) > max_body:
        body = body[:max_body] + "…"
    return {
        "id": comment.get("id"),
        "author": comment.get("author"),
        "score": comment.get("score"),
        "body": body,
        "created_utc": comment.get("created_utc"),
        "age": _age_string(comment.get("created_utc")),
    }


def comment_tree(payload: Any, max_depth: int = 10) -> list[dict[str, Any]]:
    """Flatten a comment Listing into nested summaries (replies inside parents)."""

    def walk(node: dict[str, Any], depth: int) -> dict[str, Any] | None:
        if node.get("body") is None:  # "more" stubs and deleted husks
            return None
        summary = summarize_comment(node)
        replies = node.get("replies")
        if isinstance(replies, dict) and depth < max_depth:
            children = [
                walked
                for child in listing_children(replies)
                if (walked := walk(child, depth + 1)) is not None
            ]
            if children:
                summary["replies"] = children
        return summary

    return [
        walked for child in listing_children(payload) if (walked := walk(child, 0)) is not None
    ]
