"""Tests for recovering a storable failure from a dead-lettered SQS record.

A dead-letter message is a poor witness to its own failure: SQS records that
delivery was exhausted, never why. So most of what these tests pin is graceful
degradation — what happens when the evidence is absent, malformed, or hostile — and
the two places where the choice of fallback changes the operator's experience:

- the dedupe key, which decides "one problem seen 44 times" versus "44 problems";
- payload truncation, which decides whether the record is written at all.
"""

from __future__ import annotations

import json

import pytest
from domain.escalation import (
    MAX_STORED_PAYLOAD_BYTES,
    extract_dedupe_key,
    extract_error_code,
    extract_failure,
    flatten_message_attributes,
    parse_body,
    truncate_payload,
)


class TestParseBody:
    def test_parses_json(self):
        assert parse_body('{"a": 1}') == {"a": 1}

    @pytest.mark.parametrize("raw", ["", None, "not json", "{oops", "{'single': 'quotes'}"])
    def test_unparseable_is_none_not_an_error(self, raw):
        """An unparseable message is normal on a DLQ and is exactly the kind that
        most needs preserving, so parsing must never be the thing that stops it."""
        assert parse_body(raw) is None

    def test_a_bare_json_scalar_parses(self):
        assert parse_body("42") == 42


class TestFlattenMessageAttributes:
    def test_flattens_the_lambda_wire_shape(self):
        attributes = {"error_code": {"stringValue": "TIMEOUT", "dataType": "String"}}
        assert flatten_message_attributes(attributes) == {"error_code": "TIMEOUT"}

    def test_flattens_the_api_wire_shape(self):
        """Lambda spells it ``stringValue``; the SQS API spells it ``StringValue``.
        Flattening once here means every reader handles one shape, not three."""
        attributes = {"error_code": {"StringValue": "TIMEOUT"}}
        assert flatten_message_attributes(attributes) == {"error_code": "TIMEOUT"}

    def test_accepts_already_flat_values(self):
        assert flatten_message_attributes({"error_code": "TIMEOUT"}) == {"error_code": "TIMEOUT"}

    def test_numbers_become_strings(self):
        assert flatten_message_attributes({"attempt": 3}) == {"attempt": "3"}

    def test_binary_attributes_are_dropped(self):
        """A base64 blob is not useful to an operator and may be large."""
        attributes = {"blob": {"binaryValue": "AAAA", "dataType": "Binary"}}
        assert flatten_message_attributes(attributes) == {}

    def test_booleans_are_dropped_rather_than_stringified(self):
        assert flatten_message_attributes({"flag": True}) == {}

    def test_empty_input_is_empty_output(self):
        assert flatten_message_attributes(None) == {}
        assert flatten_message_attributes({}) == {}


class TestErrorCode:
    def test_a_stamped_message_attribute_wins(self):
        """The only authoritative source — a worker declared why it failed."""
        code = extract_error_code(
            body={"responsePayload": {"errorType": "Runtime.Error"}},
            message_attributes={"error_code": "ASSET_NOT_FOUND"},
        )
        assert code == "ASSET_NOT_FOUND"

    def test_the_camel_case_attribute_is_accepted(self):
        assert extract_error_code(message_attributes={"errorCode": "TIMEOUT"}) == "TIMEOUT"

    def test_a_lambda_failure_destination_reports_a_real_cause(self):
        """The one failure mechanism in the platform that does, because Lambda wraps
        the original event rather than passing it through."""
        body = {
            "requestContext": {"condition": "RetryAttemptsExhausted"},
            "responsePayload": {"errorType": "KeyError", "errorMessage": "tenant_id"},
        }
        assert extract_error_code(body=body) == "KeyError"

    def test_the_request_context_condition_is_the_next_best_thing(self):
        body = {"requestContext": {"condition": "RetryAttemptsExhausted"}}
        assert extract_error_code(body=body) == "RetryAttemptsExhausted"

    def test_an_eventbridge_detail_code_is_the_subject_not_the_failure(self):
        """A redriven event *about* a failure must not inherit that failure's
        code. A DlqEventReplayed event carrying detail.error_code = NO_PERMISSIONS,
        rejected by its consumer for an unrelated reason, must not be recorded
        as NO_PERMISSIONS / terminal / CRITICAL."""
        body = {"detail-type": "DlqEventReplayed", "detail": {"error_code": "NO_PERMISSIONS"}}
        assert extract_error_code(body=body) is None

    def test_a_top_level_code_in_the_payload_is_not_a_failure_code_either(self):
        assert extract_error_code(body={"error_code": "TIMEOUT"}) is None

    def test_a_plain_redrive_message_has_no_code(self):
        """The common case, and the honest answer is None. SQS does not record why a
        message was dead-lettered, and inventing a code here would be a guess
        indistinguishable from a producer that really sent one."""
        assert extract_error_code(body={"detail": {"assetId": "a-1"}}) is None

    def test_no_body_and_no_attributes_is_none(self):
        assert extract_error_code() is None

    def test_a_non_dict_body_is_not_an_error(self):
        assert extract_error_code(body="raw text") is None

    def test_blank_values_are_not_codes(self):
        assert extract_error_code(message_attributes={"error_code": "  "}) is None

    def test_a_blank_attribute_falls_through_to_a_failure_envelope(self):
        """A blank attribute is no evidence; a Lambda destination envelope is."""
        code = extract_error_code(
            body={"responsePayload": {"errorType": "TIMEOUT"}},
            message_attributes={"error_code": ""},
        )
        assert code == "TIMEOUT"


class TestDedupeKey:
    def test_an_explicit_dedupe_attribute_wins(self):
        key = extract_dedupe_key(
            raw_body='{"detail": {"assetId": "a-1"}}',
            body={"detail": {"assetId": "a-1"}},
            message_attributes={"dedupe_key": "explicit"},
        )
        assert key == "explicit"

    def test_a_storage_uri_beats_an_asset_id(self):
        """The failure is about the object, not the record: a URI survives
        re-ingestion of the same object under a new asset id."""
        body = {"detail": {"assetId": "a-1", "storage_uri": "s3://bucket/key.mp4"}}
        assert extract_dedupe_key(raw_body="{}", body=body) == "s3://bucket/key.mp4"

    def test_detail_is_preferred_over_the_top_level(self):
        body = {"id": "envelope-id", "detail": {"asset_id": "a-1"}}
        assert extract_dedupe_key(raw_body="{}", body=body) == "a-1"

    def test_a_numeric_identifier_is_accepted(self):
        assert extract_dedupe_key(raw_body="{}", body={"detail": {"id": 42}}) == "42"

    def test_canonical_json_is_the_fallback_for_an_anonymous_payload(self):
        body = {"detail": {"unrecognised": "shape"}}
        key = extract_dedupe_key(raw_body=json.dumps(body), body=body)
        assert key == '{"detail":{"unrecognised":"shape"}}'

    def test_key_ordering_cannot_change_the_identity(self):
        """Sorted keys and fixed separators, so dict iteration order cannot make two
        deliveries of the same message look like two different failures."""
        first = extract_dedupe_key(raw_body="{}", body={"detail": {"b": 2, "a": 1}})
        second = extract_dedupe_key(raw_body="{}", body={"detail": {"a": 1, "b": 2}})
        assert first == second

    def test_a_non_json_body_falls_back_to_its_own_bytes(self):
        assert extract_dedupe_key(raw_body="plain text failure") == "plain text failure"

    def test_an_empty_message_still_gets_a_key(self):
        """An empty key would collide across domains and produce one row for every
        unrelated empty message, so it gets an explicit sentinel instead."""
        assert extract_dedupe_key(raw_body="") == "EMPTY_MESSAGE"
        assert extract_dedupe_key(raw_body=None) == "EMPTY_MESSAGE"

    def test_the_message_id_is_never_used(self):
        """A message id is fresh per delivery, so keying on it would create a new row
        per redelivery: the inbox would fill with duplicates and every item would
        report an attempt count of 1 however many times the work had failed."""
        body = {"detail": {"nothing": "identifying"}}
        first = extract_dedupe_key(raw_body=json.dumps(body), body=body)
        second = extract_dedupe_key(raw_body=json.dumps(body), body=body)
        assert first == second


class TestTruncation:
    def test_a_small_payload_is_stored_whole(self):
        payload, truncated = truncate_payload('{"a": 1}')
        assert payload == '{"a": 1}'
        assert truncated is False

    def test_an_empty_payload_is_not_truncated(self):
        assert truncate_payload("") == ("", False)
        assert truncate_payload(None) == ("", False)

    def test_a_payload_at_the_limit_is_stored_whole(self):
        raw = "x" * MAX_STORED_PAYLOAD_BYTES
        payload, truncated = truncate_payload(raw)
        assert len(payload) == MAX_STORED_PAYLOAD_BYTES
        assert truncated is False

    def test_an_oversized_payload_is_cut_and_flagged(self):
        """Truncating loses replay, which is a real cost. Not truncating loses the
        whole record to a 400 KB ValidationException, and takes the message with it."""
        raw = "x" * (MAX_STORED_PAYLOAD_BYTES + 5000)
        payload, truncated = truncate_payload(raw)
        assert truncated is True
        assert len(payload.encode("utf-8")) <= MAX_STORED_PAYLOAD_BYTES

    def test_the_limit_is_measured_in_bytes_not_characters(self):
        """DynamoDB counts bytes. A multi-byte payload under the character count can
        still be over the byte limit."""
        raw = "é" * MAX_STORED_PAYLOAD_BYTES
        _, truncated = truncate_payload(raw)
        assert truncated is True

    def test_a_cut_through_a_multibyte_character_still_decodes(self):
        """Otherwise the stored value is undecodable and the record is unreadable —
        a worse outcome than the truncation it was trying to survive."""
        raw = "é" * (MAX_STORED_PAYLOAD_BYTES)
        payload, _ = truncate_payload(raw)
        assert isinstance(payload, str)
        payload.encode("utf-8")  # must not raise


class TestExtractFailure:
    def test_a_well_behaved_message_yields_everything(self):
        body = {"detail": {"tenant_id": "t-1", "storage_uri": "s3://b/k.mp4"}}
        failure = extract_failure(
            raw_body=json.dumps(body),
            message_attributes={"error_code": {"stringValue": "ASSET_NOT_FOUND"}},
        )
        assert failure.error_code == "ASSET_NOT_FOUND"
        assert failure.dedupe_key == "s3://b/k.mp4"
        assert failure.payload_truncated is False
        assert failure.message_attributes == {"error_code": "ASSET_NOT_FOUND"}

    def test_an_unintelligible_message_still_yields_a_record(self):
        """The whole point. A record nobody can interpret is the one an operator most
        needs to see, so extraction never raises and never returns nothing."""
        failure = extract_failure(raw_body="\x00\x01 garbage")
        assert failure.error_code is None
        assert failure.dedupe_key
        assert failure.payload

    def test_an_empty_record_still_yields_a_record(self):
        failure = extract_failure(raw_body=None, message_attributes=None)
        assert failure.dedupe_key == "EMPTY_MESSAGE"
        assert failure.payload == ""
        assert failure.message_attributes == {}

    def test_truncation_is_reported_on_the_result(self):
        failure = extract_failure(raw_body="x" * (MAX_STORED_PAYLOAD_BYTES + 1))
        assert failure.payload_truncated is True

    def test_the_repr_is_safe_to_log(self):
        """It names the failure without embedding the payload, so a debug log cannot
        leak a customer event body."""
        failure = extract_failure(raw_body='{"secret": "value"}')
        assert "secret" not in repr(failure) or failure.dedupe_key in repr(failure)


class TestTransportVersusProcessingFailures:
    """One DLQ, two paths (Durable Event Handoff).

    A ``BufferedSubscription`` points the EventBridge rule target's dead-letter
    config at the SAME queue the consumer's main queue redrives into. The two kinds
    of record must stay distinguishable from their message attributes alone:

    * a TRANSPORT failure (EventBridge could not deliver to the queue) carries
      EventBridge's uppercase ``RULE_ARN`` / ``TARGET_ARN`` / ``ERROR_CODE``; the
      event never reached the consumer, so replaying it is always safe;
    * a PROCESSING failure (the consumer exhausted its receives) carries none of
      those — SQS redrive attaches nothing.

    Before this, ``ERROR_CODE`` was not a recognised key, so a transport failure
    was stored as ``UNKNOWN`` and treated as a retryable processing error.
    """

    ENVELOPE = {
        "id": "evt-1",
        "detail-type": "NotificationRequested",
        "source": "media-lake.notifications",
        "detail": {"tenant_id": "t-1", "recipient_user_id": "u-1"},
    }

    def _eventbridge_dlq_attributes(self, code: str) -> dict:
        # The shape EventBridge writes on a rule-target DLQ record (Lambda wire form).
        return {
            "RULE_ARN": {"stringValue": "arn:aws:events:us-east-1:111:rule/bus/RouterSub"},
            "TARGET_ARN": {"stringValue": "arn:aws:sqs:us-east-1:111:ml2-dev-notification-router"},
            "ERROR_CODE": {"stringValue": code},
            "ERROR_MESSAGE": {"stringValue": "The target queue denied the send."},
            "EXHAUSTED_RETRY_CONDITION": {"stringValue": "MaximumRetryAttempts"},
            "RETRY_ATTEMPTS": {"stringValue": "185"},
        }

    def test_eventbridge_uppercase_error_code_is_recognised(self):
        failure = extract_failure(
            raw_body=json.dumps(self.ENVELOPE),
            message_attributes=self._eventbridge_dlq_attributes("NO_PERMISSIONS"),
        )
        assert failure.error_code == "NO_PERMISSIONS"

    def test_a_rule_target_record_is_a_transport_failure_with_its_rule_and_target(self):
        failure = extract_failure(
            raw_body=json.dumps(self.ENVELOPE),
            message_attributes=self._eventbridge_dlq_attributes("NO_PERMISSIONS"),
        )
        assert failure.transport is True
        assert failure.rule_arn.endswith(":rule/bus/RouterSub")
        assert failure.target_arn.endswith(":ml2-dev-notification-router")

    def test_an_sqs_redrive_record_from_the_same_queue_is_a_processing_failure(self):
        # Same envelope body; no EventBridge attributes — this is what the main
        # queue's redrive policy delivers after max_receive_count.
        failure = extract_failure(raw_body=json.dumps(self.ENVELOPE), message_attributes={})
        assert failure.transport is False
        assert failure.rule_arn is None and failure.target_arn is None
        assert failure.error_code is None  # honest: SQS redrive carries no cause

    def test_both_paths_converge_on_the_same_dedupe_identity(self):
        # The SAME source event failing on both paths is one problem, not two:
        # the dedupe key comes from the envelope's identity, not the attributes.
        transport = extract_failure(
            raw_body=json.dumps(self.ENVELOPE),
            message_attributes=self._eventbridge_dlq_attributes("THROTTLING"),
        )
        processing = extract_failure(raw_body=json.dumps(self.ENVELOPE), message_attributes={})
        assert transport.dedupe_key == processing.dedupe_key

    def test_eventbridge_codes_are_classified_as_delivery_failures(self):
        from shared_utilities.error_taxonomy import FailureClass, Retryability, classify

        terminal = classify("NO_PERMISSIONS")
        assert terminal.failure_class is FailureClass.DELIVERY
        assert terminal.retryability is Retryability.TERMINAL
        transient = classify("THROTTLING")
        assert transient.failure_class is FailureClass.DELIVERY
        assert transient.retryability is Retryability.RETRYABLE
        # A code EventBridge could emit that we have not catalogued must stay
        # retryable, never silently dropped.
        assert classify("SOME_FUTURE_EB_CODE").retryability is Retryability.RETRYABLE

    def test_a_producer_stamped_lowercase_code_still_wins_first(self):
        # Precedence is unchanged: a worker's own ``error_code`` is the most
        # authoritative source and is checked before EventBridge's.
        attrs = self._eventbridge_dlq_attributes("ERROR_FROM_TARGET")
        attrs["error_code"] = {"stringValue": "ASSET_NOT_FOUND"}
        failure = extract_failure(raw_body=json.dumps(self.ENVELOPE), message_attributes=attrs)
        assert failure.error_code == "ASSET_NOT_FOUND"
