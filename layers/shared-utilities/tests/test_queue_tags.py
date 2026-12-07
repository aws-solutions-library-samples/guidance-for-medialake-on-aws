"""Tests for the runtime managed-queue discovery tags.

The value of this module is entirely in what a *reader* can do with the result, so
the tests are written from the reader's side: given only the tags on a queue, can
the observability read path tell what the queue is, who owns it, whether it is a
dead-letter queue, and where a replayed message goes?

Parity with the CDK constants is checked separately, in
``infra/tests/test_queue_tag_parity.py``, because only that environment can import
both copies.
"""

from __future__ import annotations

from shared_utilities.queue_tags import (
    DLQ_KIND_LAMBDA_FAILURE,
    DLQ_KIND_REDRIVE,
    TAG_DLQ_KIND,
    TAG_DOMAIN,
    TAG_MANAGED,
    TAG_REPLAY_TARGET,
    TAG_ROLE,
    TAG_ROLE_DLQ,
    TAG_ROLE_MAIN,
    dlq_tags,
    main_queue_tags,
)


class TestDiscoverability:
    """The managed marker is the discovery filter — nothing else finds the queue."""

    def test_a_main_queue_is_discoverable(self):
        assert main_queue_tags(domain="connectors")[TAG_MANAGED] == "true"

    def test_a_dlq_is_discoverable(self):
        assert dlq_tags(domain="connectors")[TAG_MANAGED] == "true"

    def test_the_marker_is_the_literal_string_true(self):
        """SQS tag values are strings; a Python bool would serialise wrong and the
        equality filter on the reader side would silently match nothing."""
        for tags in (main_queue_tags(domain="x"), dlq_tags(domain="x")):
            assert isinstance(tags[TAG_MANAGED], str)


class TestRole:
    def test_main_and_dlq_are_distinguishable(self):
        assert main_queue_tags(domain="x")[TAG_ROLE] == TAG_ROLE_MAIN
        assert dlq_tags(domain="x")[TAG_ROLE] == TAG_ROLE_DLQ

    def test_a_main_queue_carries_no_dlq_kind(self):
        """Kind is only meaningful for a dead-letter queue; putting it on a main
        queue would make the reader's role check ambiguous."""
        assert TAG_DLQ_KIND not in main_queue_tags(domain="x")

    def test_a_main_queue_carries_no_replay_target(self):
        assert TAG_REPLAY_TARGET not in main_queue_tags(domain="x")


class TestOwnership:
    def test_domain_is_recorded(self):
        assert main_queue_tags(domain="connectors")[TAG_DOMAIN] == "connectors"
        assert dlq_tags(domain="pipelines")[TAG_DOMAIN] == "pipelines"


class TestReplayTarget:
    def test_a_redrive_dlq_records_where_a_message_goes_back_to(self):
        tags = dlq_tags(domain="connectors", replay_target="ml2-dev-connector-abc-ingestion")
        assert tags[TAG_REPLAY_TARGET] == "ml2-dev-connector-abc-ingestion"
        assert tags[TAG_DLQ_KIND] == DLQ_KIND_REDRIVE

    def test_omitting_the_target_is_how_a_partnerless_dlq_is_expressed(self):
        """Absence of the tag is the signal, not an empty value: the inbox uses it to
        decide between offering replay and offering inspect/discard."""
        tags = dlq_tags(domain="users", kind=DLQ_KIND_LAMBDA_FAILURE)
        assert TAG_REPLAY_TARGET not in tags
        assert tags[TAG_DLQ_KIND] == DLQ_KIND_LAMBDA_FAILURE

    def test_an_empty_target_is_treated_as_no_target(self):
        """A caller that resolves the name and gets "" must not produce a queue
        claiming a replay target of the empty string — a replay would then send to
        nowhere and report success."""
        assert TAG_REPLAY_TARGET not in dlq_tags(domain="x", replay_target="")


class TestExtraTags:
    def test_callers_existing_tags_are_preserved(self):
        tags = main_queue_tags(domain="connectors", extra={"ConnectorId": "abc"})
        assert tags["ConnectorId"] == "abc"
        assert tags[TAG_MANAGED] == "true"

    def test_a_caller_tag_wins_a_collision(self):
        """Merged last on purpose. A caller who deliberately overrides a discovery
        tag should get what they asked for rather than a silently ignored argument."""
        tags = main_queue_tags(domain="connectors", extra={TAG_DOMAIN: "override"})
        assert tags[TAG_DOMAIN] == "override"

    def test_the_helpers_do_not_mutate_the_caller_dict(self):
        extra = {"ConnectorId": "abc"}
        main_queue_tags(domain="x", extra=extra)
        dlq_tags(domain="x", extra=extra)
        assert extra == {"ConnectorId": "abc"}

    def test_repeated_calls_are_independent(self):
        first = main_queue_tags(domain="a")
        first["mutated"] = "yes"
        assert "mutated" not in main_queue_tags(domain="a")


class TestValues:
    def test_every_tag_key_is_namespaced(self):
        """An un-namespaced key risks colliding with a customer's own tags, and
        customer tags are merged into the same dict."""
        produced = {
            **main_queue_tags(domain="x"),
            **dlq_tags(domain="x", replay_target="q"),
        }
        for key in produced:
            assert key.startswith("medialake:"), key

    def test_every_value_is_a_non_empty_string(self):
        produced = {
            **main_queue_tags(domain="x"),
            **dlq_tags(domain="x", replay_target="q"),
        }
        for key, value in produced.items():
            assert isinstance(value, str) and value, key
