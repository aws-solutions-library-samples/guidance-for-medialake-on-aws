"""Tests for the tenant-stamping SQS send helper.

The helper exists for one downstream reason: when a message exhausts its retries and
lands in a dead-letter queue, the escalator must be able to file it under a tenant.
So the tests concentrate on the ways a message could end up unattributable, plus the
batch-partial-failure case SQS reports with an HTTP 200.
"""

from __future__ import annotations

import json
from typing import Any, ClassVar

import pytest
from shared_utilities.sqs_send import (
    PLATFORM_TENANT,
    TENANT_ATTRIBUTE,
    build_message_attributes,
    send_message,
    send_message_batch,
)


class FakeSqs:
    def __init__(self, batch_response: dict[str, Any] | None = None) -> None:
        self.sends: list[dict[str, Any]] = []
        self.batches: list[dict[str, Any]] = []
        self.batch_response = batch_response or {"Successful": [], "Failed": []}

    def send_message(self, **kwargs: Any) -> dict[str, Any]:
        self.sends.append(kwargs)
        return {"MessageId": f"m-{len(self.sends)}"}

    def send_message_batch(self, **kwargs: Any) -> dict[str, Any]:
        self.batches.append(kwargs)
        return self.batch_response


QUEUE = "https://sqs.us-east-1.amazonaws.com/1234/ml2-dev-index-assets-queue"


# ---------------------------------------------------------------------------
# Attributes
# ---------------------------------------------------------------------------


class TestBuildMessageAttributes:
    def test_stamps_the_tenant(self):
        attributes = build_message_attributes("t-1")
        assert attributes[TENANT_ATTRIBUTE] == {"StringValue": "t-1", "DataType": "String"}

    @pytest.mark.parametrize("tenant", ["", "   ", None])
    def test_missing_tenant_raises(self, tenant):
        """An unattributable message is what this helper exists to prevent."""
        with pytest.raises(ValueError, match="tenant_id is required"):
            build_message_attributes(tenant)  # type: ignore[arg-type]

    def test_error_points_at_the_platform_escape_hatch(self):
        with pytest.raises(ValueError, match="PLATFORM_TENANT"):
            build_message_attributes("")

    def test_platform_tenant_is_accepted(self):
        """Genuinely untenanted work is a recorded decision, not an omission."""
        attributes = build_message_attributes(PLATFORM_TENANT)
        assert attributes[TENANT_ATTRIBUTE]["StringValue"] == PLATFORM_TENANT

    def test_tenant_is_trimmed(self):
        assert build_message_attributes("  t-1  ")[TENANT_ATTRIBUTE]["StringValue"] == "t-1"

    def test_extra_attributes_are_carried(self):
        attributes = build_message_attributes("t-1", {"origin": "realtime"})
        assert attributes["origin"] == {"StringValue": "realtime", "DataType": "String"}

    def test_extra_cannot_overwrite_the_tenant_stamp(self):
        """A caller-supplied tenant_id must not displace the validated argument."""
        attributes = build_message_attributes("t-1", {TENANT_ATTRIBUTE: "t-999"})
        assert attributes[TENANT_ATTRIBUTE]["StringValue"] == "t-1"

    def test_non_string_extras_are_coerced(self):
        attributes = build_message_attributes("t-1", {"count": 5})  # type: ignore[dict-item]
        assert attributes["count"]["StringValue"] == "5"


# ---------------------------------------------------------------------------
# send_message
# ---------------------------------------------------------------------------


class TestSendMessage:
    def test_stamps_every_message(self):
        fake = FakeSqs()
        send_message(QUEUE, {"a": 1}, tenant_id="t-1", client=fake)
        sent = fake.sends[0]
        assert sent["MessageAttributes"][TENANT_ATTRIBUTE]["StringValue"] == "t-1"

    def test_dict_bodies_are_json_encoded(self):
        fake = FakeSqs()
        send_message(QUEUE, {"a": 1}, tenant_id="t-1", client=fake)
        assert json.loads(fake.sends[0]["MessageBody"]) == {"a": 1}

    def test_string_bodies_pass_through_unchanged(self):
        """A pre-encoded body must not be double-encoded."""
        fake = FakeSqs()
        send_message(QUEUE, '{"already":"json"}', tenant_id="t-1", client=fake)
        assert fake.sends[0]["MessageBody"] == '{"already":"json"}'

    def test_unserialisable_values_do_not_explode(self):
        from datetime import UTC, datetime

        fake = FakeSqs()
        send_message(
            QUEUE, {"when": datetime(2026, 7, 28, tzinfo=UTC)}, tenant_id="t-1", client=fake
        )
        assert "2026-07-28" in fake.sends[0]["MessageBody"]

    def test_missing_tenant_raises_before_any_call(self):
        fake = FakeSqs()
        with pytest.raises(ValueError, match="tenant_id is required"):
            send_message(QUEUE, {"a": 1}, tenant_id="", client=fake)
        assert fake.sends == []

    def test_delay_is_omitted_when_zero(self):
        fake = FakeSqs()
        send_message(QUEUE, {}, tenant_id="t-1", client=fake)
        assert "DelaySeconds" not in fake.sends[0]

    def test_delay_is_passed_when_set(self):
        fake = FakeSqs()
        send_message(QUEUE, {}, tenant_id="t-1", delay_seconds=30, client=fake)
        assert fake.sends[0]["DelaySeconds"] == 30

    @pytest.mark.parametrize("delay", [-1, 901])
    def test_out_of_range_delay_raises(self, delay):
        """SQS caps the delay at 900s; failing here beats an opaque API error."""
        with pytest.raises(ValueError, match="delay_seconds"):
            send_message(QUEUE, {}, tenant_id="t-1", delay_seconds=delay, client=FakeSqs())

    def test_fifo_fields_are_passed_through(self):
        fake = FakeSqs()
        send_message(QUEUE, {}, tenant_id="t-1", group_id="g1", deduplication_id="d1", client=fake)
        assert fake.sends[0]["MessageGroupId"] == "g1"
        assert fake.sends[0]["MessageDeduplicationId"] == "d1"

    def test_fifo_fields_are_omitted_for_standard_queues(self):
        fake = FakeSqs()
        send_message(QUEUE, {}, tenant_id="t-1", client=fake)
        assert "MessageGroupId" not in fake.sends[0]
        assert "MessageDeduplicationId" not in fake.sends[0]


# ---------------------------------------------------------------------------
# send_message_batch
# ---------------------------------------------------------------------------


class TestSendMessageBatch:
    MESSAGES: ClassVar[list[dict[str, Any]]] = [{"body": {"i": i}} for i in range(23)]

    def test_no_messages_makes_no_calls(self):
        fake = FakeSqs()
        assert send_message_batch(QUEUE, [], tenant_id="t-1", client=fake) == []
        assert fake.batches == []

    def test_chunks_at_the_sqs_limit_of_ten(self):
        fake = FakeSqs()
        send_message_batch(QUEUE, self.MESSAGES, tenant_id="t-1", client=fake)
        assert [len(call["Entries"]) for call in fake.batches] == [10, 10, 3]

    def test_every_entry_is_stamped(self):
        fake = FakeSqs()
        send_message_batch(QUEUE, self.MESSAGES, tenant_id="t-1", client=fake)
        for call in fake.batches:
            for entry in call["Entries"]:
                assert entry["MessageAttributes"][TENANT_ATTRIBUTE]["StringValue"] == "t-1"

    def test_entry_ids_are_unique_across_the_whole_send(self):
        """Reusing ids across chunks would make partial-failure reports ambiguous."""
        fake = FakeSqs()
        send_message_batch(QUEUE, self.MESSAGES, tenant_id="t-1", client=fake)
        ids = [entry["Id"] for call in fake.batches for entry in call["Entries"]]
        assert len(ids) == len(set(ids)) == len(self.MESSAGES)

    def test_per_entry_attributes_are_merged_with_the_stamp(self):
        fake = FakeSqs()
        send_message_batch(
            QUEUE,
            [{"body": {}, "attributes": {"origin": "sync"}}],
            tenant_id="t-1",
            client=fake,
        )
        attributes = fake.batches[0]["Entries"][0]["MessageAttributes"]
        assert attributes["origin"]["StringValue"] == "sync"
        assert attributes[TENANT_ATTRIBUTE]["StringValue"] == "t-1"

    def test_per_entry_options_are_passed_through(self):
        fake = FakeSqs()
        send_message_batch(
            QUEUE,
            [{"body": {}, "delay_seconds": 5, "group_id": "g", "deduplication_id": "d"}],
            tenant_id="t-1",
            client=fake,
        )
        entry = fake.batches[0]["Entries"][0]
        assert entry["DelaySeconds"] == 5
        assert entry["MessageGroupId"] == "g"
        assert entry["MessageDeduplicationId"] == "d"

    def test_missing_tenant_raises_before_any_call(self):
        fake = FakeSqs()
        with pytest.raises(ValueError, match="tenant_id is required"):
            send_message_batch(QUEUE, self.MESSAGES, tenant_id="", client=fake)
        assert fake.batches == []

    def test_partial_failures_are_returned_to_the_caller(self):
        """SQS returns HTTP 200 for a batch with failed entries; silence drops messages."""
        fake = FakeSqs(batch_response={"Successful": [{"Id": "0"}], "Failed": [{"Id": "1"}]})
        responses = send_message_batch(
            QUEUE, [{"body": {}}, {"body": {}}], tenant_id="t-1", client=fake
        )
        assert responses[0]["Failed"] == [{"Id": "1"}]

    def test_one_response_per_chunk(self):
        fake = FakeSqs()
        responses = send_message_batch(QUEUE, self.MESSAGES, tenant_id="t-1", client=fake)
        assert len(responses) == 3

    def test_entry_attribute_maps_are_not_shared_between_entries(self):
        """A shared dict would let one entry's mutation leak into its siblings."""
        fake = FakeSqs()
        send_message_batch(QUEUE, [{"body": {}}, {"body": {}}], tenant_id="t-1", client=fake)
        first, second = fake.batches[0]["Entries"]
        assert first["MessageAttributes"] is not second["MessageAttributes"]
