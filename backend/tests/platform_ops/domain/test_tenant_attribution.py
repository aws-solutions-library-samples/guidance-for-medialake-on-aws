"""Tests for tenant attribution of dead-lettered messages.

Attribution decides who can see a failure. Get it wrong in one direction and the
tenant whose work was lost never finds out; wrong in the other and one tenant sees
another's failed payload. So these tests are mostly about the boundaries: what
counts as an id, what does not, and what the precedence is when two sources
disagree.
"""

from __future__ import annotations

import pytest
from domain.tenant_attribution import (
    extract_tenant_id,
    tenant_from_body,
    tenant_from_message_attributes,
)


class TestMessageAttributes:
    """The envelope is the most trustworthy source, because it works for payload
    shapes nobody controls — an S3 notification, a partner webhook, an SFN status
    change."""

    def test_reads_the_raw_sqs_wire_shape(self):
        attributes = {"tenant_id": {"StringValue": "t-123", "DataType": "String"}}
        assert tenant_from_message_attributes(attributes) == "t-123"

    def test_reads_an_already_flattened_mapping(self):
        """A Lambda SQS event delivers the wire shape, but a replayed or hand-built
        message may carry a plain mapping."""
        assert tenant_from_message_attributes({"tenant_id": "t-123"}) == "t-123"

    def test_accepts_the_camel_case_spelling(self):
        assert tenant_from_message_attributes({"tenantId": "t-123"}) == "t-123"

    def test_accepts_the_lower_camel_wire_key(self):
        assert tenant_from_message_attributes({"tenant_id": {"stringValue": "t-9"}}) == "t-9"

    def test_snake_case_wins_over_camel_case(self):
        """Deterministic rather than dict-order dependent. The platform writes
        snake_case internally, so it is the more authoritative spelling."""
        attributes = {"tenantId": "camel", "tenant_id": "snake"}
        assert tenant_from_message_attributes(attributes) == "snake"

    def test_no_attributes_is_not_an_error(self):
        assert tenant_from_message_attributes(None) is None
        assert tenant_from_message_attributes({}) is None

    def test_an_unrelated_attribute_is_ignored(self):
        assert tenant_from_message_attributes({"correlation_id": "c-1"}) is None


class TestRejectedValues:
    """Anything that would produce a nonsense tenant partition."""

    @pytest.mark.parametrize("value", ["", "   ", "\t\n"])
    def test_blank_is_not_a_tenant(self, value):
        assert tenant_from_message_attributes({"tenant_id": value}) is None

    @pytest.mark.parametrize("value", ["none", "None", "NONE", "null", "Null"])
    def test_the_string_none_is_not_a_tenant(self, value):
        """Producers that format an absent value with ``str()`` emit these. Taking
        them literally files the failure under a tenant called "None", which looks
        like a real tenant in the inbox and is unreachable by the actual owner."""
        assert tenant_from_message_attributes({"tenant_id": value}) is None

    def test_a_boolean_is_not_a_tenant(self):
        """``True`` is an int in Python, so a naive numeric coercion would turn it
        into the tenant "1"."""
        assert tenant_from_message_attributes({"tenant_id": True}) is None

    def test_a_structural_value_is_not_a_tenant(self):
        assert tenant_from_message_attributes({"tenant_id": {"nested": "x"}}) is None
        assert tenant_from_body({"tenant_id": ["t-1"]}) is None

    def test_whitespace_is_stripped_from_a_real_id(self):
        assert tenant_from_message_attributes({"tenant_id": "  t-123 "}) == "t-123"

    def test_a_numeric_tenant_id_is_accepted(self):
        """Some producers pass an integer tenant key."""
        assert tenant_from_message_attributes({"tenant_id": 42}) == "42"


class TestBody:
    def test_detail_wins_over_the_top_level(self):
        """An EventBridge envelope's top level belongs to AWS; the platform's own
        tenant lives in ``detail``. A tenant-looking key at the top level is
        coincidence and must not outrank the real one."""
        body = {"tenant_id": "top-level", "detail": {"tenant_id": "from-detail"}}
        assert tenant_from_body(body) == "from-detail"

    def test_top_level_is_used_when_there_is_no_detail(self):
        assert tenant_from_body({"tenant_id": "t-1"}) == "t-1"

    def test_camel_case_in_detail_is_accepted(self):
        assert tenant_from_body({"detail": {"tenantId": "t-1"}}) == "t-1"

    def test_a_non_dict_body_is_not_an_error(self):
        """A DLQ body can be anything — a bare string, a number, malformed JSON."""
        for body in (None, "raw string", 42, ["a", "b"]):
            assert tenant_from_body(body) is None

    def test_a_nested_tenant_is_still_found(self):
        body = {"Records": [{"eventSource": "aws:s3", "meta": {"tenant_id": "t-deep"}}]}
        assert tenant_from_body(body) == "t-deep"

    def test_the_shallowest_match_wins(self):
        """Breadth-first on purpose: the shallower the id, the more likely it is the
        message's own subject rather than an incidental reference to another tenant
        buried in a payload."""
        body = {
            "detail": {"outer": {"tenant_id": "shallow"}},
            "extra": {"a": {"b": {"tenant_id": "deep"}}},
        }
        assert tenant_from_body(body) == "shallow"

    def test_a_pathologically_deep_payload_does_not_hang(self):
        """The search is depth-bounded so the escalator cannot be made slow on the
        failure path, where being slow means the backlog grows while we look."""
        body: dict = {"tenant_id": None}
        node = body
        for _ in range(50):
            node["child"] = {}
            node = node["child"]
        node["tenant_id"] = "too-deep"
        assert tenant_from_body(body) is None

    def test_a_wide_payload_does_not_hang(self):
        body = {"detail": {f"key{i}": {"noise": i} for i in range(2000)}}
        body["detail"][f"key{1999}"]["tenant_id"] = "too-wide"
        assert tenant_from_body(body) is None


class TestPrecedence:
    def test_the_envelope_outranks_the_body(self):
        """The envelope was stamped by our own send helper; the body may have been
        rewritten by anything in between."""
        resolved = extract_tenant_id(
            message_attributes={"tenant_id": "from-envelope"},
            body={"detail": {"tenant_id": "from-body"}},
        )
        assert resolved == "from-envelope"

    def test_the_body_is_used_when_the_envelope_is_unstamped(self):
        resolved = extract_tenant_id(
            message_attributes={}, body={"detail": {"tenant_id": "from-body"}}
        )
        assert resolved == "from-body"

    def test_a_blank_envelope_value_falls_through_rather_than_winning(self):
        """A present-but-empty attribute must not shadow a real id in the body — that
        would silently move an attributable failure into the platform bucket."""
        resolved = extract_tenant_id(
            message_attributes={"tenant_id": "  "}, body={"detail": {"tenant_id": "t-1"}}
        )
        assert resolved == "t-1"

    def test_nothing_anywhere_returns_none(self):
        """``None`` is the honest answer and the caller records it. Guessing would be
        worse: a fabricated attribution puts one tenant's payload in another's
        inbox."""
        assert extract_tenant_id(message_attributes={}, body={"detail": {}}) is None

    def test_called_with_no_arguments_at_all(self):
        assert extract_tenant_id() is None


class TestNoInferenceFromQueue:
    def test_the_module_exposes_no_queue_based_inference(self):
        """Queues in this platform are not tenant-scoped — one index-assets queue
        carries every tenant's work — so deriving a tenant from a queue name would be
        a fabrication. This pins that no such helper exists to be reached for."""
        import domain.tenant_attribution as module

        exported = set(module.__all__)
        assert not any("queue" in name.lower() for name in exported)
        assert not any("domain" in name.lower() for name in exported)
