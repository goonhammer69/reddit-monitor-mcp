"""The tools themselves: inbox, posts, visibility, shadowban, market scan."""

from __future__ import annotations

import json

import respx

from reddit_mcp import server
from reddit_mcp.config import snapshot_file
from tests.conftest import TOKEN_RESPONSE, listing, message_data, post_data


def mock_token():
    respx.post("https://www.reddit.com/api/v1/access_token").respond(json=TOKEN_RESPONSE)


@respx.mock
async def test_reads_unread_inbox_and_labels_each_message_kind():
    mock_token()
    respx.get("https://oauth.reddit.com/message/unread").respond(
        json=listing(
            message_data(),
            message_data(id="msg2", name="t4_msg2", was_comment=True, subject="comment reply"),
        )
    )
    result = await server.get_inbox()
    assert result["unread_count"] == 2
    kinds = {m["kind"] for m in result["messages"]}
    assert kinds == {"private_message", "comment_reply"}


@respx.mock
async def test_filters_message_history_to_one_sender():
    mock_token()
    respx.get("https://oauth.reddit.com/message/inbox").respond(
        json=listing(
            message_data(author="buyer_a"),
            message_data(id="m2", name="t4_m2", author="buyer_b"),
            message_data(id="m3", name="t4_m3", author="buyer_a"),
        )
    )
    result = await server.get_messages(from_user="buyer_a")
    assert len(result["messages"]) == 2
    assert all(m["from"] == "buyer_a" for m in result["messages"])


@respx.mock
async def test_marks_messages_read_using_proper_fullnames():
    mock_token()
    route = respx.post("https://oauth.reddit.com/api/read_message").respond(json={})
    result = await server.mark_read(["msg1", "t4_msg2"])
    assert result["marked_read"] == ["t4_msg1", "t4_msg2"]
    assert route.called


@respx.mock
async def test_fetches_my_posts_and_saves_a_snapshot_of_each_one():
    mock_token()
    respx.get("https://oauth.reddit.com/user/irisaccount/submitted").respond(
        json=listing(post_data(), post_data(id="def456", name="t3_def456", score=99))
    )
    result = await server.get_my_posts()
    assert len(result["posts"]) == 2
    lines = snapshot_file().read_text().strip().splitlines()
    assert len(lines) == 2
    assert json.loads(lines[1])["score"] == 99


@respx.mock
async def test_post_details_include_the_comment_tree_and_engagement_history():
    mock_token()
    comment = {
        "id": "c1",
        "author": "fan",
        "score": 3,
        "body": "love this",
        "created_utc": 1_720_000_100.0,
        "replies": "",
    }
    respx.get("https://oauth.reddit.com/comments/abc123").respond(
        json=[
            listing(post_data()),
            {"kind": "Listing", "data": {"children": [{"kind": "t1", "data": comment}]}},
        ]
    )
    result = await server.get_post_details("abc123")
    assert result["post"]["id"] == "abc123"
    assert result["comments"][0]["body"] == "love this"
    # The fetch itself recorded a snapshot, so history has >= 1 observation.
    assert len(result["engagement_history"]) == 1


@respx.mock
async def test_detects_a_post_that_was_silently_removed_from_the_listing():
    mock_token()
    respx.get("https://oauth.reddit.com/api/info").respond(json=listing(post_data()))
    # /new shows OTHER posts from around the same time — ours is missing,
    # and the page reaches past our post's timestamp so the scan concludes.
    respx.get("https://oauth.reddit.com/r/testsub/new").respond(
        json=listing(
            post_data(id="other1", created_utc=1_720_000_500.0),
            post_data(id="other2", created_utc=1_719_999_000.0),
        )
    )
    result = await server.check_post_visibility("abc123")
    assert result["found_in_new_listing"] is False
    assert "SILENTLY REMOVED" in result["verdict"]


@respx.mock
async def test_confirms_a_visible_post_when_it_appears_in_the_listing():
    mock_token()
    respx.get("https://oauth.reddit.com/api/info").respond(json=listing(post_data()))
    respx.get("https://oauth.reddit.com/r/testsub/new").respond(
        json=listing(post_data(id="other1", created_utc=1_720_000_500.0), post_data())
    )
    result = await server.check_post_visibility("abc123")
    assert result["found_in_new_listing"] is True
    assert result["verdict"].startswith("Visible")


@respx.mock
async def test_shadowban_check_uses_the_other_account_as_witness():
    mock_token()
    respx.get("https://oauth.reddit.com/user/irisaccount/about").respond(
        json={"data": {"name": "irisaccount", "is_suspended": False}}
    )
    respx.get("https://oauth.reddit.com/user/irisaccount/submitted").respond(
        json=listing(post_data())
    )
    result = await server.check_shadowban("account_1")
    assert result["checked_by"] == "account_2"
    assert result["profile_visible"] is True
    assert "visible" in result["verdict"].lower()


@respx.mock
async def test_competitor_scan_excludes_both_of_our_own_accounts():
    mock_token()
    respx.get("https://oauth.reddit.com/r/sexsells/hot").respond(
        json=listing(
            post_data(id="p1", author="irisaccount"),
            post_data(id="p2", author="secondiris"),
            post_data(id="p3", author="rival_creator"),
        )
    )
    result = await server.get_competitor_posts("sexsells")
    authors = {p["author"] for p in result["posts"]}
    assert authors == {"rival_creator"}
    assert set(result["excluded_accounts"]) == {"irisaccount", "secondiris"}


@respx.mock
async def test_ranks_trending_flairs_by_median_score():
    mock_token()
    respx.get("https://oauth.reddit.com/r/sexsells/top").respond(
        json=listing(
            post_data(id="a", link_flair_text="Video", score=100),
            post_data(id="b", link_flair_text="Video", score=80),
            post_data(id="c", link_flair_text="Pics", score=10),
        )
    )
    result = await server.get_trending_flairs("sexsells")
    assert result["flairs"][0]["flair"] == "Video"
    assert result["flairs"][0]["median_score"] == 90
