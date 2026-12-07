"""Tests for the platform failed-message (DLQ event) store semantics.

The three properties worth protecting, because losing any of them turns the
failed-message inbox from useful into dangerous:

* **Determinism** — the same failed thing always produces the same key, so two
  writers converge on one item instead of inflating the backlog.
* **State machine** — replay cannot race discard, and terminal states are final.
* **Reversible ids** — an id carried through the API resolves back to the exact
  stored item, and a malformed id is distinguishable from a missing one.
"""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from shared_utilities.dlq_events import (
    DEFAULT_TTL_DAYS,
    PLATFORM_SCOPE,
    DlqEventState,
    allowed_transitions,
    build_dlq_event_item,
    can_transition,
    canonical_dedupe_key,
    dedupe_hash,
    dlq_event_key,
    dlq_event_pk,
    dlq_event_sk,
    event_id,
    event_key_from_id,
    group_id,
    group_key,
    parse_group_id,
    status_index_pk,
)

NOW = datetime(2026, 7, 28, 12, 0, 0, tzinfo=UTC)


# ---------------------------------------------------------------------------
# Keys
# ---------------------------------------------------------------------------


class TestPartitionKey:
    def test_tenant_scoped(self):
        assert dlq_event_pk("t-123") == "TENANT#t-123"

    @pytest.mark.parametrize("tenant", [None, "", "   "])
    def test_missing_tenant_falls_back_to_platform_scope(self, tenant):
        """Unattributable messages are visible to platform admins only, never dropped."""
        assert dlq_event_pk(tenant) == PLATFORM_SCOPE

    def test_platform_scope_is_not_a_tenant_prefix(self):
        """A tenant query must never accidentally match the platform partition."""
        assert not PLATFORM_SCOPE.startswith("TENANT#")


class TestSortKey:
    def test_is_deterministic(self):
        first = dlq_event_sk("entities", "processing", "s3://bucket/clip.mov")
        second = dlq_event_sk("entities", "processing", "s3://bucket/clip.mov")
        assert first == second

    def test_differs_by_domain(self):
        assert dlq_event_sk("entities", "processing", "x") != dlq_event_sk(
            "assets", "processing", "x"
        )

    def test_differs_by_failure_class(self):
        assert dlq_event_sk("entities", "processing", "x") != dlq_event_sk(
            "entities", "delivery", "x"
        )

    def test_differs_by_dedupe_key(self):
        assert dlq_event_sk("entities", "processing", "a") != dlq_event_sk(
            "entities", "processing", "b"
        )

    def test_contains_no_unsafe_characters_from_the_dedupe_key(self):
        """A raw S3 URI carries slashes and colons; the hash keeps the key bounded."""
        sk = dlq_event_sk("entities", "processing", "s3://bucket/a path/with#hash.mov")
        assert sk.count("#") == 3, sk
        assert " " not in sk

    def test_hash_is_stable_and_hex(self):
        digest = dedupe_hash("s3://bucket/clip.mov")
        assert len(digest) == 64
        assert digest == dedupe_hash("s3://bucket/clip.mov")

    def test_full_key_combines_both(self):
        key = dlq_event_key("t-1", "entities", "processing", "x")
        assert key["PK"] == "TENANT#t-1"
        assert key["SK"].startswith("DLQEVENT#entities#processing#")


class TestGroupKey:
    def test_groups_by_domain_and_error_code(self):
        assert group_key("entities", "ASSET_NOT_FOUND") == "GROUP#entities#ASSET_NOT_FOUND"

    def test_same_signature_groups_together(self):
        assert group_key("entities", "ASSET_NOT_FOUND") == group_key("entities", "ASSET_NOT_FOUND")

    def test_different_domains_do_not_group(self):
        assert group_key("entities", "X") != group_key("assets", "X")

    def test_group_id_is_reversible(self):
        gid = group_id("entities", "ASSET_NOT_FOUND")
        assert parse_group_id(gid) == ("entities", "ASSET_NOT_FOUND")

    @pytest.mark.parametrize(
        "bad",
        ["!!!!", "", group_id("entities", "X")[:-2] + "!!"],
    )
    def test_malformed_group_id_raises(self, bad):
        with pytest.raises(ValueError, match="invalid group id"):
            parse_group_id(bad)

    def test_an_event_id_is_not_a_group_id(self):
        key = dlq_event_key("t-1", "entities", "processing", "x")
        with pytest.raises(ValueError, match="invalid group id"):
            parse_group_id(event_id(key["PK"], key["SK"]))

    def test_group_id_is_url_safe(self):
        gid = group_id("entities", "ASSET_NOT_FOUND")
        assert "/" not in gid
        assert "+" not in gid
        assert "=" not in gid


# ---------------------------------------------------------------------------
# Reversible event ids
# ---------------------------------------------------------------------------


def _id(tenant_id="t-1", dedupe="s3://bucket/clip.mov") -> tuple[str, dict[str, str]]:
    key = dlq_event_key(tenant_id, "entities", "processing", dedupe)
    return event_id(key["PK"], key["SK"]), key


class TestEventIds:
    def test_round_trips_the_full_key(self):
        """The id carries the tenant partition too, so an item is addressable from
        its id alone — the inbox lists across tenants and has no tenant to pass."""
        value, key = _id()
        assert event_key_from_id(value) == (key["PK"], key["SK"])

    def test_round_trips_the_platform_scope(self):
        value, key = _id(tenant_id=None)
        assert event_key_from_id(value) == (PLATFORM_SCOPE, key["SK"])

    def test_is_url_safe_and_unpadded(self):
        value, _ = _id(dedupe="x")
        assert "/" not in value
        assert "+" not in value
        assert "=" not in value

    def test_same_item_in_two_tenants_gets_two_ids(self):
        assert _id(tenant_id="t-a")[0] != _id(tenant_id="t-b")[0]

    def test_distinct_items_get_distinct_ids(self):
        assert _id(dedupe="a")[0] != _id(dedupe="b")[0]

    @pytest.mark.parametrize("bad", ["!!!!", "not base64 at all!", "\x00\x01", "", "@@@@"])
    def test_malformed_id_raises_value_error(self, bad):
        """A corrupt id must be a 400, not a 404 — different bug, different fix.

        Non-strict base64 decoding silently drops characters outside the alphabet,
        which would turn ``"!!!!"`` into an empty key and a misleading 404.
        """
        with pytest.raises(ValueError, match="invalid event id"):
            event_key_from_id(bad)

    def test_decoding_is_strict_not_lenient(self):
        """Interleaving junk into a valid id must not silently decode."""
        value, _ = _id(dedupe="x")
        with pytest.raises(ValueError, match="invalid event id"):
            event_key_from_id(value + "!!")

    @pytest.mark.parametrize(
        "pk,sk",
        [
            # Only the shapes this module mints may be addressed through an id: a
            # well-encoded id for some other row of the table is still refused.
            ("TENANT#t-1", "PREF#notifications"),
            ("USER#u-1", "DLQEVENT#entities#processing#abc"),
            ("TENANT#", "DLQEVENT#entities#processing#abc"),
            ("TENANT#a#b", "DLQEVENT#entities#processing#abc"),
            ("TENANT#t-1", ""),
        ],
    )
    def test_refuses_a_key_this_module_would_never_mint(self, pk, sk):
        with pytest.raises(ValueError, match="invalid event id"):
            event_key_from_id(event_id(pk, sk))

    def test_refuses_an_id_without_a_partition(self):
        from base64 import urlsafe_b64encode

        sk_only = urlsafe_b64encode(b"DLQEVENT#entities#processing#abc").decode().rstrip("=")
        with pytest.raises(ValueError, match="invalid event id"):
            event_key_from_id(sk_only)


# ---------------------------------------------------------------------------
# State machine
# ---------------------------------------------------------------------------


class TestStateMachine:
    def test_pending_can_start_replaying(self):
        assert can_transition("pending", "replaying")

    def test_pending_can_be_discarded(self):
        assert can_transition("pending", "discarded")

    def test_replaying_can_resolve(self):
        assert can_transition("replaying", "resolved")

    def test_replaying_can_fall_back_to_pending(self):
        """A failed replay must be retryable, not stranded."""
        assert can_transition("replaying", "pending")

    def test_replaying_cannot_replay_again(self):
        """This is the guard against a double replay racing itself."""
        assert not can_transition("replaying", "replaying")

    @pytest.mark.parametrize("terminal", ["resolved", "discarded"])
    @pytest.mark.parametrize("target", ["pending", "replaying", "resolved", "discarded"])
    def test_terminal_states_are_final(self, terminal, target):
        assert not can_transition(terminal, target)

    @pytest.mark.parametrize("terminal", ["resolved", "discarded"])
    def test_terminal_states_allow_nothing(self, terminal):
        assert allowed_transitions(terminal) == set()

    def test_allowed_transitions_from_pending(self):
        assert allowed_transitions("pending") == {"replaying", "resolved", "discarded"}

    @pytest.mark.parametrize("unknown", ["", "wat", "PENDING "])
    def test_unknown_state_is_not_transitionable(self, unknown):
        """A value written by a future schema must not be movable by an older reader."""
        assert not can_transition(unknown, "resolved")
        assert not can_transition("pending", unknown)
        assert allowed_transitions(unknown) == set()

    def test_states_are_lowercase(self):
        for state in DlqEventState:
            assert state.value == state.value.lower()


# ---------------------------------------------------------------------------
# Item construction
# ---------------------------------------------------------------------------


def _item(**overrides):
    base = {
        "tenant_id": "t-1",
        "domain": "entities",
        "dedupe_key": "s3://bucket/clip.mov",
        "failure_class": "processing",
        "error_code": "ASSET_NOT_FOUND",
        "retryability": "terminal",
        "severity": "HIGH",
        "now": NOW,
    }
    base.update(overrides)
    return build_dlq_event_item(**base)


class TestBuildItem:
    def test_carries_the_deterministic_key(self):
        item = _item()
        expected = dlq_event_key("t-1", "entities", "processing", "s3://bucket/clip.mov")
        assert item["PK"] == expected["PK"]
        assert item["SK"] == expected["SK"]

    def test_two_builds_of_the_same_failure_share_a_key(self):
        """Convergence, not duplication — the whole point of a natural key."""
        assert (_item()["PK"], _item()["SK"]) == (_item()["PK"], _item()["SK"])

    def test_starts_pending_with_one_attempt(self):
        item = _item()
        assert item["status"] == DlqEventState.PENDING.value
        assert item["attempt_count"] == 1
        assert len(item["retry_history"]) == 1

    def test_retry_history_records_the_classification(self):
        entry = _item()["retry_history"][0]
        assert entry["error_code"] == "ASSET_NOT_FOUND"
        assert entry["retryability"] == "terminal"
        assert entry["at"] == NOW.isoformat()

    def test_inbox_index_spans_tenants_and_is_status_keyed(self):
        """The inbox lists every tenant's failures; the index must not split them."""
        item = _item()
        assert item["GSI1PK"] == status_index_pk("pending") == "STATUS#pending"
        assert item["GSI1SK"] == NOW.isoformat()

    def test_domain_index_enables_platform_wide_triage(self):
        item = _item()
        assert item["GSI2PK"] == "DOMAIN#entities"

    def test_group_index_collapses_the_signature(self):
        item = _item()
        assert item["GSI3PK"] == "GROUP#entities#ASSET_NOT_FOUND"

    def test_unattributed_message_uses_the_platform_scope_consistently(self):
        item = _item(tenant_id=None)
        assert item["PK"] == PLATFORM_SCOPE
        assert item["GSI1PK"] == "STATUS#pending"
        assert item["tenant_id"] == ""

    def test_replay_target_is_captured_on_the_item(self):
        """Replay needs no per-domain code because the item knows its own target."""
        item = _item(replay_target_url="https://sqs/queue/entities-lineage")
        assert item["replay_target_url"] == "https://sqs/queue/entities-lineage"

    def test_original_message_and_attributes_are_retained(self):
        item = _item(original_message='{"a":1}', message_attributes={"tenant_id": "t-1"})
        assert item["original_message"] == '{"a":1}'
        assert item["message_attributes"] == {"tenant_id": "t-1"}

    def test_message_attributes_default_to_an_empty_map(self):
        assert _item()["message_attributes"] == {}

    def test_ttl_is_ninety_days_out_by_default(self):
        item = _item()
        assert item["ttl"] == int(NOW.timestamp()) + DEFAULT_TTL_DAYS * 86400

    def test_ttl_is_overridable(self):
        item = _item(ttl_days=7)
        assert item["ttl"] == int(NOW.timestamp()) + 7 * 86400

    def test_first_and_last_seen_start_equal(self):
        item = _item()
        assert item["first_seen_at"] == item["last_seen_at"] == NOW.isoformat()

    def test_naive_timestamps_are_coerced_to_utc(self):
        item = build_dlq_event_item(
            tenant_id="t-1",
            domain="entities",
            dedupe_key="x",
            failure_class="processing",
            error_code="X",
            retryability="terminal",
            severity="LOW",
            now=datetime(2026, 7, 28, 12, 0, 0),
        )
        assert item["first_seen_at"].endswith("+00:00")


class TestCanonicalDedupeKey:
    def test_key_order_does_not_change_the_result(self):
        """Dict iteration order must not change the hash between runtimes."""
        assert canonical_dedupe_key({"a": 1, "b": 2}) == canonical_dedupe_key({"b": 2, "a": 1})

    def test_handles_unserialisable_values(self):
        assert canonical_dedupe_key({"when": NOW})

    def test_falls_back_to_str_for_hostile_input(self):
        class Hostile:
            def __repr__(self) -> str:
                return "hostile"

        assert canonical_dedupe_key(Hostile())
