"""Append-only metric snapshots — the film, not the photograph.

Every time a tool fetches post metrics, it drops one JSON line per post
into a local file. Reddit only ever reports the score *right now*; these
accumulating lines are what later lets the timing/analytics tools (and the
future ad-assembly skill) see engagement over time. Stateless server, with
a diary on the side.
"""

from __future__ import annotations

import json
import time
from typing import Any

from .config import snapshot_file


def record_post_snapshots(account_alias: str, posts: list[dict[str, Any]]) -> None:
    """Append one line per post. Never raises — analytics must not break reads."""
    if not posts:
        return
    try:
        path = snapshot_file()
        path.parent.mkdir(parents=True, exist_ok=True)
        observed_at = time.time()
        with path.open("a", encoding="utf-8") as fh:
            for post in posts:
                if not post.get("id"):
                    continue
                fh.write(
                    json.dumps(
                        {
                            "observed_at": observed_at,
                            "account": account_alias,
                            "post_id": post.get("id"),
                            "subreddit": post.get("subreddit"),
                            "title": post.get("title"),
                            "score": post.get("score"),
                            "num_comments": post.get("num_comments"),
                            "upvote_ratio": post.get("upvote_ratio"),
                            "created_utc": post.get("created_utc"),
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                )
    except OSError:
        pass  # a full disk or read-only mount must never break a read tool


def read_snapshots_for_post(post_id: str) -> list[dict[str, Any]]:
    """Return every recorded observation of one post, oldest first."""
    path = snapshot_file()
    if not path.exists():
        return []
    rows = []
    with path.open(encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError:
                continue
            if row.get("post_id") == post_id:
                rows.append(row)
    rows.sort(key=lambda r: r.get("observed_at", 0))
    return rows
