"""Tests for resolving a dead-letter queue's identity from its tags.

One escalator serves every dead-letter queue, so the queue's tags are the only
thing telling it what it is reading. Two properties matter more than the rest:

- the resolver **never raises**, because a tag lookup failure must not turn into a
  lost failure record;
- URLs are **derived, not looked up**, so there is no ``GetQueueUrl`` call to fail
  and no IAM permission to forget.
"""

from __future__ import annotations

import boto3
import pytest
from infra.queue_metadata import (
    TAG_DLQ_KIND,
    TAG_DOMAIN,
    TAG_REPLAY_TARGET,
    UNKNOWN_DOMAIN,
    QueueMetadataResolver,
    queue_name_from_arn,
    queue_url_from_arn,
)
from moto import mock_aws

ACCOUNT = "123456789012"
REGION = "us-east-1"
DLQ_NAME = "ml2-dev-entities-index-dlq"
MAIN_NAME = "ml2-dev-entities-index"
DLQ_ARN = f"arn:aws:sqs:{REGION}:{ACCOUNT}:{DLQ_NAME}"


class TestArnArithmetic:
    def test_the_queue_name_is_the_last_arn_segment(self):
        assert queue_name_from_arn(DLQ_ARN) == DLQ_NAME

    def test_an_empty_arn_yields_an_empty_name(self):
        assert queue_name_from_arn("") == ""

    def test_a_url_is_derived_from_the_arn(self):
        assert queue_url_from_arn(DLQ_ARN) == (
            f"https://sqs.{REGION}.amazonaws.com/{ACCOUNT}/{DLQ_NAME}"
        )

    def test_a_sibling_queue_url_is_derived_by_substituting_the_name(self):
        """How the replay target's URL is obtained with no API call: same account,
        same region, different queue — because a dead-letter queue's partner is by
        definition in the same place."""
        assert queue_url_from_arn(DLQ_ARN, MAIN_NAME) == (
            f"https://sqs.{REGION}.amazonaws.com/{ACCOUNT}/{MAIN_NAME}"
        )

    @pytest.mark.parametrize(
        "arn", ["", "not-an-arn", "arn:aws:sqs", "arn:aws:sqs:us-east-1:123456789012"]
    )
    def test_a_malformed_arn_degrades_to_empty(self, arn):
        """A malformed ARN must not raise on the escalation path."""
        assert queue_url_from_arn(arn) == ""

    def test_an_arn_with_blank_segments_degrades_to_empty(self):
        assert queue_url_from_arn("arn:aws:sqs:::queue") == ""


@pytest.fixture
def sqs():
    with mock_aws():
        yield boto3.client("sqs", region_name=REGION)


def _create_dlq(sqs, tags: dict[str, str] | None = None) -> str:
    created = sqs.create_queue(QueueName=DLQ_NAME)
    if tags:
        sqs.tag_queue(QueueUrl=created["QueueUrl"], Tags=tags)
    return created["QueueUrl"]


class TestTagResolution:
    def test_a_fully_tagged_queue_resolves_completely(self, sqs):
        _create_dlq(
            sqs,
            {
                TAG_DOMAIN: "entities",
                TAG_DLQ_KIND: "redrive",
                TAG_REPLAY_TARGET: MAIN_NAME,
            },
        )
        metadata = QueueMetadataResolver(sqs_client=sqs).resolve(DLQ_ARN)

        assert metadata.queue_name == DLQ_NAME
        assert metadata.domain == "entities"
        assert metadata.dlq_kind == "redrive"
        assert metadata.replay_target_name == MAIN_NAME
        assert metadata.replay_target_url.endswith(f"/{MAIN_NAME}")

    def test_an_untagged_queue_still_resolves_as_unknown(self, sqs):
        """Escalation continues. An item filed under ``unknown`` is visible and
        obviously wrong; a dropped message is neither."""
        _create_dlq(sqs)
        metadata = QueueMetadataResolver(sqs_client=sqs).resolve(DLQ_ARN)
        assert metadata.domain == UNKNOWN_DOMAIN
        assert metadata.queue_name == DLQ_NAME

    def test_a_lambda_failure_destination_has_no_replay_target(self, sqs):
        """Absence of the tag is the signal: there is no partner queue to send
        anything back to, so the inbox offers inspect and discard instead."""
        _create_dlq(sqs, {TAG_DOMAIN: "users", TAG_DLQ_KIND: "lambda-failure"})
        metadata = QueueMetadataResolver(sqs_client=sqs).resolve(DLQ_ARN)
        assert metadata.replay_target_name == ""
        assert metadata.replay_target_url == ""

    def test_a_blank_domain_tag_is_treated_as_absent(self, sqs):
        _create_dlq(sqs, {TAG_DOMAIN: "   "})
        assert QueueMetadataResolver(sqs_client=sqs).resolve(DLQ_ARN).domain == UNKNOWN_DOMAIN

    def test_a_nonexistent_queue_degrades_rather_than_raising(self, sqs):
        """The queue was deleted between the message arriving and this lookup, or the
        function is missing sqs:ListQueueTags. Either way, still escalate."""
        metadata = QueueMetadataResolver(sqs_client=sqs).resolve(DLQ_ARN)
        assert metadata.domain == UNKNOWN_DOMAIN
        assert metadata.replay_target_url == ""

    def test_a_malformed_arn_degrades_rather_than_raising(self, sqs):
        metadata = QueueMetadataResolver(sqs_client=sqs).resolve("garbage")
        assert metadata.domain == UNKNOWN_DOMAIN
        assert metadata.queue_name == "garbage"


class TestCaching:
    def test_tags_are_read_once_per_queue(self, sqs):
        """Tags do not change without a deployment, and a deployment replaces the
        container — so there is no staleness window worth an extra API call on every
        single dead-lettered message."""
        _create_dlq(sqs, {TAG_DOMAIN: "entities"})
        calls: list[str] = []
        original = sqs.list_queue_tags

        def counting(**kwargs):
            calls.append(kwargs["QueueUrl"])
            return original(**kwargs)

        sqs.list_queue_tags = counting
        resolver = QueueMetadataResolver(sqs_client=sqs)
        for _ in range(5):
            resolver.resolve(DLQ_ARN)

        assert len(calls) == 1

    def test_different_queues_are_cached_separately(self, sqs):
        _create_dlq(sqs, {TAG_DOMAIN: "entities"})
        other = sqs.create_queue(QueueName="ml2-dev-assets-index-dlq")
        sqs.tag_queue(QueueUrl=other["QueueUrl"], Tags={TAG_DOMAIN: "assets"})

        resolver = QueueMetadataResolver(sqs_client=sqs)
        assert resolver.resolve(DLQ_ARN).domain == "entities"
        assert (
            resolver.resolve(f"arn:aws:sqs:{REGION}:{ACCOUNT}:ml2-dev-assets-index-dlq").domain
            == "assets"
        )

    def test_a_failed_lookup_is_also_cached(self, sqs):
        """Otherwise a permanently missing queue costs an API call per message, which
        during an incident is exactly when the extra calls hurt."""
        calls: list[str] = []
        original = sqs.list_queue_tags

        def counting(**kwargs):
            calls.append(kwargs["QueueUrl"])
            return original(**kwargs)

        sqs.list_queue_tags = counting
        resolver = QueueMetadataResolver(sqs_client=sqs)
        for _ in range(3):
            resolver.resolve(DLQ_ARN)

        assert len(calls) == 1
