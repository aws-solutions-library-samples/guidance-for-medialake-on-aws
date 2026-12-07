"""Human Review store semantics."""

from __future__ import annotations

from datetime import UTC, datetime

from connectors.domain.human_review import (
    DEFAULT_TTL_DAYS,
    Origin,
    ReviewState,
    allowed_transitions,
    build_review_item,
    can_transition,
    review_key,
    review_sk,
)

_NOW = datetime(2026, 7, 9, 12, 0, 0, tzinfo=UTC)


class TestDeterministicKey:
    def test_same_inputs_same_key(self):
        a = review_key("t1", "c1", "s3://b/k", "processing")
        b = review_key("t1", "c1", "s3://b/k", "processing")
        assert a == b
        assert a["PK"] == "TENANT#t1#CONNECTOR#c1"
        assert a["SK"].startswith("HUMAN_REVIEW#processing#")

    def test_different_storage_uri_differs(self):
        assert review_sk("s3://b/k1", "processing") != review_sk("s3://b/k2", "processing")

    def test_different_failure_class_differs(self):
        assert review_sk("s3://b/k", "processing") != review_sk("s3://b/k", "delivery")

    def test_sk_has_no_unsafe_chars(self):
        # SK is failure_class + a hex hash — no slashes/colons from the raw URI.
        sk = review_sk("s3://bucket/nested/key with spaces.mp4", "classification")
        assert sk.count("#") == 2
        assert "s3://" not in sk


class TestStateMachine:
    def test_pending_can_go_anywhere_forward(self):
        assert can_transition("pending", "replaying")
        assert can_transition("pending", "resolved")
        assert can_transition("pending", "discarded")

    def test_replaying_transitions(self):
        assert can_transition("replaying", "resolved")
        assert can_transition("replaying", "discarded")
        assert can_transition("replaying", "pending")  # re-failed replay

    def test_terminal_states_are_final(self):
        for target in ("pending", "replaying", "resolved", "discarded"):
            assert can_transition("resolved", target) is False
            assert can_transition("discarded", target) is False

    def test_unknown_states_rejected(self):
        assert can_transition("bogus", "resolved") is False
        assert can_transition("pending", "bogus") is False

    def test_allowed_transitions_helper(self):
        assert allowed_transitions("pending") == {"replaying", "resolved", "discarded"}
        assert allowed_transitions("resolved") == set()


class TestBuildReviewItem:
    def _item(self, **overrides):
        base = {
            "tenant_id": "t1",
            "connector_id": "c1",
            "storage_uri": "s3://b/k",
            "failure_class": "processing",
            "failure_type": "processing",
            "error_code": "ASSET_SERVICE_ERROR",
            "retryability": "retryable",
            "severity": "HIGH",
            "now": _NOW,
        }
        base.update(overrides)
        return build_review_item(**base)

    def test_shape_and_defaults(self):
        item = self._item()
        assert item["PK"] == "TENANT#t1#CONNECTOR#c1"
        assert item["SK"] == review_sk("s3://b/k", "processing")
        assert item["status"] == ReviewState.PENDING.value
        assert item["origin"] == Origin.REALTIME.value
        assert item["attempt_count"] == 1
        assert item["first_seen_at"] == item["last_seen_at"]
        assert len(item["retry_history"]) == 1
        assert item["GSI1PK"] == "TENANT#t1"

    def test_ttl_is_90_days_out(self):
        item = self._item()
        assert item["ttl"] == int(_NOW.timestamp()) + DEFAULT_TTL_DAYS * 86400

    def test_sync_origin(self):
        item = self._item(origin=Origin.SYNC.value)
        assert item["origin"] == "sync"


class TestEventIdCodec:
    """Stable, URL-safe, reversible event id derived from the sort key."""

    def test_round_trips_the_sort_key(self):
        from connectors.domain.human_review import event_id_from_sk, sk_from_event_id

        sk = review_sk("s3://bucket/path/to/file.mp4", "processing")
        event_id = event_id_from_sk(sk)
        # URL-safe: no '#', '/', or '+' that would break a path segment.
        assert "#" not in event_id and "/" not in event_id and "+" not in event_id
        assert sk_from_event_id(event_id) == sk

    def test_distinct_items_get_distinct_ids(self):
        from connectors.domain.human_review import event_id_from_sk

        a = event_id_from_sk(review_sk("s3://b/a", "processing"))
        b = event_id_from_sk(review_sk("s3://b/a", "delivery"))  # same uri, different class
        c = event_id_from_sk(review_sk("s3://b/z", "processing"))
        assert len({a, b, c}) == 3

    def test_malformed_event_id_raises(self):
        import pytest

        from connectors.domain.human_review import sk_from_event_id

        with pytest.raises(ValueError):
            sk_from_event_id("!!!not-base64!!!")
