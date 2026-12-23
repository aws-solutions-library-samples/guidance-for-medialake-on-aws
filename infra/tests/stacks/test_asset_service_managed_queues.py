"""Asset Service managed-queue retrofit assertions.

The asset worker queues were declared inline with CDK-generated physical names, no
discovery tags and no dead-letter alarm — five of the 27 dead-letter queues that
could fill up and expire unnoticed. This pins the retrofit: every one of them is now
a ManagedQueue, so every one has a deterministic name, discovery tags and an alarm.

The list below is the enforcement, not documentation. It has already earned its keep
once: a merge brought in a sixth queue declared in the old inline shape, and the
count assertion is what surfaced it.

"""

from __future__ import annotations

import pytest
from aws_cdk.assertions import Template

from constants import PlatformObservability
from tests._consumer_routes import VIEW_SUFFIX
from tests.stacks.test_asset_service_stack import _create_stack

EXPECTED_QUEUES = [
    "assets-connector-deleted",
    # A failed restore copy marks the representation's restore request.
    "assets-version-restore-failed",
    # Connector lifecycle events → assets-owned storage roots.
    "assets-project-storage-roots",
    "assets-apply-embedded-metadata",
    # An approved review publishes the lane versions it reviewed.
    "assets-review-decision",
    "assets-index",
    # Collections item events -> the asset's local collection membership copy.
    "assets-collection-ids",
    # Writes that found the tenant's content index missing, retried for 24 h (one per
    # indexer, so a parked message only returns to the code that parked it).
    "assets-index-parked",
    "assets-segments-index-parked",
    # Entity-link freshness for the segment projection.
    "assets-segments-entity-links",
    # The segment lane's delayed backstops: the split-commit finisher and the purge's
    # second sweep.
    "assets-lane-maintenance",
    # RepresentationRemoved -> the trash purge worker deletes the removed files.
    "assets-removed-representation-files",
    # The segment-lane eligibility projection queue. Once added inline as a raw
    # ``sqs.Queue`` pair, which is the exact shape this retrofit exists to prevent — the
    # invariant test caught it, so it is a ManagedQueue like the rest.
    "assets-project-namespace-eligibility",
    # Every download job step (restore, plan, crc, assemble, parts, cleanup).
    "assets-downloads",
    # Download cutter steps: stills, crops and page ranges of segments.
    "assets-downloads-cut",
    # Bulk storage placement fan-out.
    "assets-tier-bulk",
    # TenantDeletionRequested → the tenant erasure worker.
    "assets-tenant-erasure",
]

#: STANDALONE dead-letter queues — ``ManagedDeadLetterQueue``, not a
#: ``ManagedQueue`` pair. Their producer is a DynamoDB-stream event-source mapping's
#: ``on_failure`` destination, so there is no source SQS queue: creating one would
#: leave an unused queue per consumer, and there is nothing to "replay into".
#:
#: They still need the depth alarm, which is the whole point of the construct — a
#: Lambda/stream failure destination is the hardest kind of queue to notice filling
#: up.
EXPECTED_STANDALONE_DLQS = [
    "assets-segments-indexer",
    "assets-trash-purge",
    # EventsV2 subscriber delivery failures (records, not events): no source queue.
    "assets-v2-delivery",
]


@pytest.fixture(scope="module")
def template() -> Template:
    return _create_stack()


def _queues_by_name(template: Template) -> dict[str, dict]:
    return {
        resource["Properties"]["QueueName"]: resource["Properties"]
        for resource in template.find_resources("AWS::SQS::Queue").values()
        if "QueueName" in resource["Properties"]
    }


def _tags(properties: dict) -> dict[str, str]:
    return {tag["Key"]: tag["Value"] for tag in properties.get("Tags", [])}


def test_every_worker_queue_has_a_deterministic_name(template):
    """CDK-generated names are undiscoverable by prefix and unreadable in an alarm."""
    names = set(_queues_by_name(template))
    for logical in EXPECTED_QUEUES:
        assert any(name.endswith(logical) for name in names), f"{logical} missing from {names}"


def test_every_worker_queue_has_a_dead_letter_queue(template):
    names = set(_queues_by_name(template))
    for logical in EXPECTED_QUEUES:
        assert any(name.endswith(f"{logical}-dlq") for name in names), logical


def test_every_dead_letter_queue_is_alarmed(template):
    """The whole point of the retrofit: an alarm per DLQ, created by construction."""
    dlq_count = sum(1 for name in _queues_by_name(template) if name.endswith("-dlq"))
    alarms = template.find_resources("AWS::CloudWatch::Alarm")
    depth_alarms = [
        alarm
        for alarm in alarms.values()
        if alarm["Properties"].get("MetricName") == "ApproximateAgeOfOldestMessage"
    ]
    assert dlq_count == len(EXPECTED_QUEUES) + len(EXPECTED_STANDALONE_DLQS)
    assert len(depth_alarms) == dlq_count


def test_every_queue_is_tagged_for_discovery(template):
    for name, properties in _queues_by_name(template).items():
        tags = _tags(properties)
        assert tags.get(PlatformObservability.TAG_MANAGED) == "true", name
        assert tags.get(PlatformObservability.TAG_DOMAIN) == "assets", name


def test_dead_letter_queues_record_their_replay_target(template):
    """A paired DLQ names the queue an operator replays back into.

    Standalone DLQs are exempt BY CONSTRUCTION rather than by oversight: their
    producer is a stream event-source mapping, so there is no source queue to
    replay into and a tag pointing at a non-existent queue would be worse than
    none.
    """
    standalone = {f"{logical}-dlq" for logical in EXPECTED_STANDALONE_DLQS}
    for name, properties in _queues_by_name(template).items():
        if not name.endswith("-dlq"):
            continue
        if any(name.endswith(suffix) for suffix in standalone):
            continue
        target = _tags(properties).get(PlatformObservability.TAG_REPLAY_TARGET)
        assert target == name.removesuffix("-dlq"), name


def test_every_standalone_dead_letter_queue_exists(template):
    """The stream consumers' failure destinations, without which a batch that
    exhausts its retries is dropped silently and ages out of the 24h stream."""
    names = set(_queues_by_name(template))
    for logical in EXPECTED_STANDALONE_DLQS:
        assert any(name.endswith(f"{logical}-dlq") for name in names), (
            f"{logical}-dlq missing from {names}"
        )


def test_no_raw_dead_letter_queue_remains(template):
    """Every redrive policy should come from the construct, so every main queue has
    exactly one DLQ and no DLQ has a DLQ of its own."""
    for name, properties in _queues_by_name(template).items():
        if name.endswith("-dlq"):
            assert "RedrivePolicy" not in properties, name
        else:
            assert "RedrivePolicy" in properties, name


def test_entity_event_subscribers_keep_a_bounded_retry_policy(template):
    """The entity-event consumers keep search documents fresh.

    The synth Region runs EventsV2, so they are subscribers: delivery failures land in
    the stack's shared delivery-failure queue, and the retry budget is the bounded one
    the classic targets had, not the 185 / 24 h platform default.
    """
    subscribers = [
        sub["Properties"]
        for sub in template.find_resources("AWS::EventsV2::Subscriber").values()
        if "media-lake.entities" in str(sub["Properties"])
    ]
    assert len(subscribers) == 2
    for sub in subscribers:
        policy = sub["RetryPolicy"]
        assert policy["MaxRetryAttempts"] <= 4
        assert policy["MaxEventAgeInSeconds"] <= 7200
    # No classic rule for them, and no per-target queue that nothing would fill.
    assert not [
        logical
        for logical, r in template.find_resources("AWS::Events::Rule").items()
        if "media-lake.entities" in str(r["Properties"].get("EventPattern"))
        and not logical.endswith(VIEW_SUFFIX)
    ]
    assert not [n for n in _queues_by_name(template) if "entity-link-rule" in n]


def test_every_sqs_event_source_queue_outlasts_its_function_timeout(template):
    """Lambda refuses an SQS mapping whose queue visibility is below the function timeout.

    Synth accepts it; the deploy fails creating the event source mapping. The storage
    root projection queue shipped at 180 s against a 300 s worker and failed exactly so.
    """
    resources = template.to_json()["Resources"]
    by_logical = dict(resources)

    def logical(ref):
        if isinstance(ref, dict):
            if "Ref" in ref:
                return ref["Ref"]
            if "Fn::GetAtt" in ref:
                return ref["Fn::GetAtt"][0]
        return None

    checked = []
    for name, res in resources.items():
        if res["Type"] != "AWS::Lambda::EventSourceMapping":
            continue
        queue = by_logical.get(logical(res["Properties"].get("EventSourceArn")))
        if not queue or queue["Type"] != "AWS::SQS::Queue":
            continue
        fn = by_logical.get(logical(res["Properties"]["FunctionName"]))
        if not fn or fn["Type"] != "AWS::Lambda::Function":
            continue  # a function from another stack (the DLQ escalator, by SSM ARN)
        timeout = fn["Properties"].get("Timeout", 3)
        visibility = queue["Properties"].get("VisibilityTimeout", 30)
        checked.append(name)
        assert visibility >= timeout, f"{name}: visibility {visibility}s < timeout {timeout}s"
    assert checked, "no SQS event source mappings found"


def test_the_storage_root_reconciler_can_reach_the_platform_api(template):
    """Live on a test deployment the reconciler had no API base URL and failed every run."""
    fns = [
        r
        for r in template.find_resources("AWS::Lambda::Function").values()
        if "storage roots from the connectors API" in str(r["Properties"].get("Description", ""))
    ]
    assert len(fns) == 1
    assert "PLATFORM_API_BASE_URL" in fns[0]["Properties"]["Environment"]["Variables"]
