"""Comment-mention bridge — CommentCreated → comment_mention bell.

Claims about WHO gets told and WHEN NOBODY DOES:
* each mentioned user (except the author) → one comment_mention notification;
* the author mentioning themselves → not told;
* duplicate user mentions → one bell;
* team mentions → expanded to members (author excluded);
* no user mentions → nothing published;
* the action_url deep-links to the subject's comment;
* a delivery failure fails the source record (retried).
"""

from __future__ import annotations

import json
import os
from unittest.mock import MagicMock, patch

import pytest

from conftest import capture_deliveries

os.environ.setdefault("EVENT_BUS_NAME", "test-bus")

from .. import comment_mention_bridge_handler as bridge


@pytest.fixture(autouse=True)
def _reset_client():
    bridge._events_client = None
    yield
    bridge._events_client = None


def _detail(**overrides):
    detail = {
        "tenant_id": "tenant-a",
        "subject": {"kind": "asset", "assetId": "ast-1"},
        "subject_key": "ASSET#ast-1",
        "asset_id": "ast-1",
        "comment_id": "cmt_9",
        "author_id": "user-author",
        "mentions": [{"kind": "user", "id": "user-mentioned"}],
    }
    detail.update(overrides)
    return detail


def _run(detail_type="CommentCreated", **overrides):
    with capture_deliveries() as client:
        result = bridge.handler(
            {
                # A real EventBridge envelope carries id + time; the bridge REFUSES
                # a record without them (they key the idempotent write).
                "id": "evt-1",
                "time": "2026-01-01T00:00:00Z",
                "detail-type": detail_type,
                "detail": _detail(**overrides),
            },
            MagicMock(),
        )
        return result, client


def _entries(client):
    return client.put_events.call_args.kwargs["Entries"]


class TestRecipients:
    def test_mentioned_user_is_notified(self):
        result, client = _run()
        assert result["published"] == 1
        detail = json.loads(_entries(client)[0]["Detail"])
        assert detail["recipient_user_id"] == "user-mentioned"
        assert detail["notification_type"] == "comment_mention"
        assert detail["tenant_id"] == "tenant-a"  # single top-level field; no metadata copy
        assert detail["metadata"]["comment_id"] == "cmt_9"

    def test_action_url_deep_links_to_comment(self):
        _result, client = _run()
        detail = json.loads(_entries(client)[0]["Detail"])
        assert detail["action_url"] == "/assets/ast-1?comment=cmt_9"
        assert detail["metadata"]["subject_key"] == "ASSET#ast-1"

    def test_a_segment_comment_deep_links_to_the_owning_asset_at_the_extent(self):
        """Segments: the link opens the OWNING asset on the segment."""
        _result, client = _run(
            subject={
                "kind": "asset_segment",
                "assetId": "ast-1",
                "extent": {
                    "kind": "time_range",
                    "timeRange": {
                        "start_time": {"value": 12500, "rate": 1000},
                        "duration": {"value": 5750, "rate": 1000},
                    },
                },
            },
            subject_key="ASEG#ast-1#T#0000000012500000#0000000018250000",
        )
        detail = json.loads(_entries(client)[0]["Detail"])
        assert detail["action_url"] == "/assets/ast-1?seg=t:12.5-18.25&comment=cmt_9"
        assert detail["metadata"]["subject_kind"] == "asset_segment"
        assert detail["metadata"]["asset_id"] == "ast-1"

    def test_multiple_users_each_get_a_bell(self):
        result, client = _run(
            mentions=[
                {"kind": "user", "id": "u1"},
                {"kind": "user", "id": "u2"},
            ]
        )
        assert result["published"] == 2
        recipients = {
            json.loads(call.kwargs["Entries"][0]["Detail"])["recipient_user_id"]
            for call in client.put_events.call_args_list
        }
        assert recipients == {"u1", "u2"}

    def test_group_key_is_per_comment_per_recipient(self):
        _result, client = _run()
        detail = json.loads(_entries(client)[0]["Detail"])
        assert detail["group_key"] == "comment-mention:cmt_9:user-mentioned"


class TestSuppression:
    def test_author_self_mention_not_notified(self):
        result, _client = _run(mentions=[{"kind": "user", "id": "user-author"}])
        assert result["published"] == 0

    def test_duplicate_mention_dedups(self):
        result, client = _run(mentions=[{"kind": "user", "id": "u1"}, {"kind": "user", "id": "u1"}])
        assert result["published"] == 1

    def test_team_mentions_expand_to_members(self):
        with patch.object(
            bridge, "list_team_member_ids", return_value=["m1", "m2", "user-author"]
        ) as members:
            result, client = _run(
                mentions=[{"kind": "team", "id": "team-1"}], author_id="user-author"
            )
        members.assert_called_once()
        # Author excluded; both members notified.
        assert result["published"] == 2
        recipients = {
            json.loads(call.kwargs["Entries"][0]["Detail"])["recipient_user_id"]
            for call in client.put_events.call_args_list
        }
        assert recipients == {"m1", "m2"}

    def test_team_and_user_mentions_dedup(self):
        with patch.object(bridge, "list_team_member_ids", return_value=["m1", "u1"]):
            result, _client = _run(
                mentions=[{"kind": "user", "id": "u1"}, {"kind": "team", "id": "team-1"}]
            )
        # u1 mentioned directly AND a team member → one bell.
        assert result["published"] == 2

    def test_no_mentions_publishes_nothing(self):
        result, client = _run(mentions=[])
        assert result["published"] == 0
        client.put_events.assert_not_called()

    def test_wrong_detail_type_ignored(self):
        result, _client = _run(detail_type="CommentDeleted")
        assert result["published"] == 0

    def test_missing_tenant_skipped(self):
        result, _client = _run(tenant_id="")
        assert result["published"] == 0


class TestFailureContract:
    def test_a_delivery_failure_raises_so_the_record_is_retried(self):
        """Not swallowed. A transient failure for one recipient fails the SOURCE
        record on a direct invocation (and only that SQS record when buffered);
        the idempotent write makes re-delivering the other recipients a no-op."""
        with capture_deliveries(fail_on_call=1):
            with pytest.raises(RuntimeError):
                bridge.handler(
                    {
                        "id": "evt-1",
                        "time": "2026-01-01T00:00:00Z",
                        "detail-type": "CommentCreated",
                        "detail": _detail(),
                    },
                    MagicMock(),
                )

    def test_a_record_without_an_envelope_id_is_refused_not_retried(self):
        with capture_deliveries() as client:
            result = bridge.handler(
                {"detail-type": "CommentCreated", "detail": _detail()}, MagicMock()
            )
        assert result["refused"] == 1
        assert result["published"] == 0
        client.put_events.assert_not_called()
