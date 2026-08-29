"""The timing math: does the analysis actually answer 'when should I post?'"""

from __future__ import annotations

from datetime import datetime
from zoneinfo import ZoneInfo

from reddit_mcp.analytics import activity_pattern, bucket_posts_by_time, flair_trends


def eastern_timestamp(year, month, day, hour) -> float:
    return datetime(year, month, day, hour, tzinfo=ZoneInfo("America/New_York")).timestamp()


def test_buckets_posts_into_the_right_local_weekday_and_hour():
    # July 8 2024 was a Monday. 8 PM Eastern must land in Monday/20:00.
    posts = [{"created_utc": eastern_timestamp(2024, 7, 8, 20), "score": 50}]
    result = bucket_posts_by_time(posts)
    assert result["by_day"] == {
        "Monday": {"posts": 1, "median_score": 50, "avg_score": 50.0, "best_score": 50}
    }
    assert list(result["by_hour"]) == ["20:00"]


def test_best_slots_require_at_least_two_posts_so_one_fluke_cannot_win():
    posts = [
        {"created_utc": eastern_timestamp(2024, 7, 8, 20), "score": 500},  # one fluke
        {"created_utc": eastern_timestamp(2024, 7, 9, 9), "score": 40},
        {"created_utc": eastern_timestamp(2024, 7, 16, 9), "score": 60},  # Tuesdays 9am x2
    ]
    result = bucket_posts_by_time(posts)
    assert len(result["best_slots"]) == 1
    assert result["best_slots"][0]["day"] == "Tuesday"
    assert result["best_slots"][0]["hour"] == 9


def test_activity_pattern_reports_the_subreddits_posting_rate():
    two_hours = [
        {"created_utc": eastern_timestamp(2024, 7, 8, 20)},
        {"created_utc": eastern_timestamp(2024, 7, 8, 21)},
        {"created_utc": eastern_timestamp(2024, 7, 8, 22)},
    ]
    result = activity_pattern(two_hours, [])
    assert result["recent_posting_rate_per_hour"] == 1.5


def test_flair_trends_put_unflaired_posts_in_their_own_bucket():
    trends = flair_trends([{"flair": None, "score": 10}, {"flair": "Video", "score": 90}])
    assert {t["flair"] for t in trends} == {"(no flair)", "Video"}
    assert trends[0]["flair"] == "Video"
