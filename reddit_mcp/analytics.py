"""Timing analytics: correlate post performance with when things were posted.

All bucketing happens in a configurable timezone (default Eastern, where
the posting hands actually live) so "8 PM" means the user's 8 PM, not UTC's.
"""

from __future__ import annotations

from collections import defaultdict
from datetime import datetime, timezone
from statistics import median
from typing import Any
from zoneinfo import ZoneInfo

DAY_NAMES = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]


def _local_dt(created_utc: float, tz: ZoneInfo) -> datetime:
    return datetime.fromtimestamp(created_utc, tz=timezone.utc).astimezone(tz)


def bucket_posts_by_time(
    posts: list[dict[str, Any]], tz_name: str = "America/New_York"
) -> dict[str, Any]:
    """Group posts by weekday and hour; report count and score stats per bucket."""
    tz = ZoneInfo(tz_name)
    by_day: dict[str, list[int]] = defaultdict(list)
    by_hour: dict[int, list[int]] = defaultdict(list)
    by_day_hour: dict[tuple[str, int], list[int]] = defaultdict(list)

    for post in posts:
        created = post.get("created_utc")
        if not created:
            continue
        score = int(post.get("score") or 0)
        local = _local_dt(created, tz)
        day = DAY_NAMES[local.weekday()]
        by_day[day].append(score)
        by_hour[local.hour].append(score)
        by_day_hour[(day, local.hour)].append(score)

    def stats(scores: list[int]) -> dict[str, Any]:
        return {
            "posts": len(scores),
            "median_score": median(scores) if scores else 0,
            "avg_score": round(sum(scores) / len(scores), 1) if scores else 0,
            "best_score": max(scores) if scores else 0,
        }

    best_slots = sorted(
        (
            {"day": day, "hour": hour, **stats(scores)}
            for (day, hour), scores in by_day_hour.items()
            if len(scores) >= 2
        ),
        key=lambda s: s["median_score"],
        reverse=True,
    )[:10]

    return {
        "timezone": tz_name,
        "posts_analyzed": sum(len(v) for v in by_day.values()),
        "by_day": {day: stats(by_day[day]) for day in DAY_NAMES if day in by_day},
        "by_hour": {f"{hour:02d}:00": stats(scores) for hour, scores in sorted(by_hour.items())},
        "best_slots": best_slots,
    }


def activity_pattern(
    new_posts: list[dict[str, Any]],
    top_posts: list[dict[str, Any]],
    tz_name: str = "America/New_York",
) -> dict[str, Any]:
    """When does a subreddit post (from /new) and when do winners post (from /top)?"""
    tz = ZoneInfo(tz_name)

    def hour_histogram(posts: list[dict[str, Any]]) -> dict[str, int]:
        counts: dict[int, int] = defaultdict(int)
        for post in posts:
            created = post.get("created_utc")
            if created:
                counts[_local_dt(created, tz).hour] += 1
        return {f"{hour:02d}:00": counts[hour] for hour in sorted(counts)}

    newest = [p.get("created_utc") for p in new_posts if p.get("created_utc")]
    posts_per_hour = None
    if len(newest) >= 2:
        span_hours = (max(newest) - min(newest)) / 3600
        if span_hours > 0:
            posts_per_hour = round(len(newest) / span_hours, 2)

    return {
        "timezone": tz_name,
        "recent_posting_rate_per_hour": posts_per_hour,
        "posting_volume_by_hour": hour_histogram(new_posts),
        "successful_posts_by_hour": hour_histogram(top_posts),
    }


def flair_trends(posts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Which flairs are getting traction, by volume and median score."""
    by_flair: dict[str, list[int]] = defaultdict(list)
    for post in posts:
        flair = post.get("flair") or "(no flair)"
        by_flair[flair].append(int(post.get("score") or 0))
    trends = [
        {
            "flair": flair,
            "posts": len(scores),
            "median_score": median(scores),
            "best_score": max(scores),
        }
        for flair, scores in by_flair.items()
    ]
    trends.sort(key=lambda t: (t["median_score"], t["posts"]), reverse=True)
    return trends
