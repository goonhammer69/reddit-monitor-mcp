"""Shared test scaffolding: fake credentials, fake Reddit responses.

No test in this suite ever touches the real Reddit — respx intercepts all
HTTP traffic and serves the canned payloads below.
"""

from __future__ import annotations

import pytest

from reddit_mcp import server

TOKEN_RESPONSE = {"access_token": "fake-token", "token_type": "bearer", "expires_in": 3600}


@pytest.fixture(autouse=True)
def fake_credentials(monkeypatch, tmp_path):
    """Both accounts configured with fake values; snapshots go to a temp file."""
    for n, name in ((1, "irisaccount"), (2, "secondiris")):
        monkeypatch.setenv(f"REDDIT_ACCOUNT{n}_CLIENT_ID", f"id{n}")
        monkeypatch.setenv(f"REDDIT_ACCOUNT{n}_CLIENT_SECRET", f"secret{n}")
        monkeypatch.setenv(f"REDDIT_ACCOUNT{n}_USERNAME", name)
        monkeypatch.setenv(f"REDDIT_ACCOUNT{n}_PASSWORD", f"pw{n}")
    monkeypatch.setenv("REDDIT_DEFAULT_ACCOUNT", "account_1")
    monkeypatch.setenv("REDDIT_SNAPSHOT_FILE", str(tmp_path / "snapshots.jsonl"))
    yield
    # Each test gets fresh clients so cached tokens can't leak between tests.
    server._clients.clear()
    server._public_client = None


def listing(*children_data, after=None):
    """Build a Reddit Listing envelope around post/message data dicts."""
    return {
        "kind": "Listing",
        "data": {
            "after": after,
            "children": [{"kind": "t3", "data": d} for d in children_data],
        },
    }


def post_data(**overrides):
    base = {
        "id": "abc123",
        "name": "t3_abc123",
        "title": "a post",
        "subreddit": "testsub",
        "author": "irisaccount",
        "score": 40,
        "upvote_ratio": 0.9,
        "num_comments": 5,
        "link_flair_text": "Selling",
        "over_18": True,
        "created_utc": 1_720_000_000.0,
        "removed_by_category": None,
        "permalink": "/r/testsub/comments/abc123/a_post/",
    }
    base.update(overrides)
    return base


def message_data(**overrides):
    base = {
        "id": "msg1",
        "name": "t4_msg1",
        "was_comment": False,
        "author": "somebuyer",
        "dest": "irisaccount",
        "subject": "hi",
        "body": "interested!",
        "subreddit": None,
        "new": True,
        "created_utc": 1_720_000_000.0,
    }
    base.update(overrides)
    return base
