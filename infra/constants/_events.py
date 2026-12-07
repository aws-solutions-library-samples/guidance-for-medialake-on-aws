"""EventsV2 (Custom Event Bus) constants — names, SSM paths, ARN shapes, defaults.


The platform publishes to ONE EventsV2 bus per environment where the Region offers
it (``Regions.FEATURES["events.v2"]``). The classic ``{prefix}-{env}-events`` bus
stays: a V2 → classic *bridge* subscriber forwards every V2 event to it, so every
classic rule keeps receiving what it always did while consumers move one at a time.
In a Region without EventsV2 nothing here is created and producers stay on the
classic bus.

The V2 bus ARN ends in an identifier EventBridge generates
(``event-busv2/<name>/<25 chars>``), so it cannot be computed. It travels as an SSM
parameter (``SSMPaths.bus_arn``) and, for IAM, as a name-scoped wildcard
(:meth:`EventsV2.bus_arn_pattern`) that needs no deploy-time value.

This module is dependency-free (no ``aws_cdk`` import), like the rest of
``constants``.
"""

from __future__ import annotations

from constants._regions import Regions


class EventsV2:
    """EventsV2 fabric constants."""

    #: ``Regions.FEATURES`` key.
    FEATURE: str = "events.v2"

    #: Env var carrying the V2 bus ARN to every Lambda. Its presence is what selects
    #: the V2 transport in every publisher; absent → classic ``EVENT_BUS_NAME``.
    ENV_BUS_ARN: str = "EVENT_BUS_ARN"

    #: Bus retention. Covers a weekend outage plus a redrive; storage beyond the
    #: first day is billed, so this is deliberately not 365.
    RETENTION_DAYS: int = 7

    #: Subscriber retry. The V2 default is 5 attempts / 300 s, which dead-letters
    #: during a six-minute SQS or KMS incident; classic was 185 / 24 h.
    MAX_RETRY_ATTEMPTS: int = 185
    MAX_EVENT_AGE_SECONDS: int = 86_400
    RETRY_STRATEGY: str = "ALL"

    #: Subscriber delivery logs: failures only, payload only on failure.
    LOG_LEVEL: str = "ERROR"
    LOG_INCLUDE_PAYLOAD: str = "ON_ERROR_ONLY"

    #: ``Type`` values.
    FIFO: str = "FIFO"
    UNORDERED: str = "UNORDERED"

    #: JSONata for an SQS FIFO target's ``MessageGroupId``: the event group the
    #: publisher set. Every first-party publisher sets one (shared_utilities.events).
    SQS_GROUP_FROM_EVENT: str = "{% $events.SystemMetadata.EventGroupId %}"

    #: JSONata for an SQS FIFO target's ``MessageDeduplicationId``: the id the bus
    #: assigned the stored event. It is the same on every delivery attempt of one
    #: event, so SQS drops a retried send, and unique across events, so it never
    #: drops a real one. The field name has a colon, hence the backtick path.
    SQS_DEDUP_FROM_EVENT: str = "{% $events.SystemMetadata.`aws:EventId` %}"

    #: AWS services whose events reach the V2 bus through an ``AWS::EventsV2::EventSource``,
    #: and the detail types each admits. Only what a consumer uses
    #: crosses onto the bus; a consumer of anything else keeps its default-bus rule.
    AWS_EVENT_SOURCES: dict[str, tuple[str, ...]] = {
        "aws.bedrock": ("Batch Inference Job State Change",),
        "aws.mediaconvert": ("MediaConvert Job State Change",),
        "aws.rekognition": ("Rekognition Video Analysis Complete",),
        # Connector buckets (same-account connectors; ConnectorProvisioner). Mirrors
        # shared_utilities.event_constants.S3_CONNECTOR_DETAIL_TYPES; a guardrail pins it.
        "aws.s3": (
            "Object Created",
            "Object Deleted",
            "Object Restore Initiated",
            "Object Restore Completed",
            "Object Restore Expired",
            "Object Tags Added",
            "Object Tags Deleted",
            "Object Storage Class Changed",
            "Object Access Tier Changed",
            "Object ACL Updated",
            "Object Annotation Created",
            "Object Annotation Removed",
        ),
        "aws.states": ("Step Functions Execution Status Change",),
        "aws.transcribe": ("Transcribe Job State Change",),
    }

    #: DATA filter of the V2 -> classic bridge: everything but AWS service events.
    #: Those reach the classic app bus only from satellites; primary-Region ones
    #: arrive on V2 through the event sources, and bridging them would hand a classic
    #: consumer of satellite aws.* traffic the primary's events as well.
    BRIDGE_FILTER: str = '{"source": [{"anything-but": {"prefix": "aws."}}]}'

    #: JSONata ``Transformer`` that delivers the classic EventBridge envelope. The
    #: payload (``Data``) of a ``PutEvents`` or event-source event carries ``source``,
    #: ``detail-type``, ``time`` and ``detail``, but the AWS event-source docs list no
    #: ``id``, and handlers read ``id`` (idempotency keys, correlation fallbacks). So
    #: the bus's event id and ingestion time fill ``id`` / ``time`` where ``Data``
    #: lacks them; anything ``Data`` has wins. Checked with jsonata 2.0.6.
    ENVELOPE_JSONATA: str = (
        '{% $merge([{"version": "0", "id": $events.SystemMetadata.`aws:EventId`, '
        '"time": $events.SystemMetadata.`aws:IngestionTime`, "resources": []}, '
        "$events.Data]) %}"
    )

    #: Detail types that never reach the V2 bus. They are published straight to a
    #: classic bus (Step Functions' ``events:putEvents`` integration has no EventsV2
    #: counterpart; AWS service events land on the default bus), so a V2 subscriber
    #: for any of them would never fire. Mirrors
    #: ``shared_utilities.event_constants.CLASSIC_ONLY_DETAIL_TYPES``; a test pins
    #: the two together.
    CLASSIC_ONLY_DETAIL_TYPES: frozenset[str] = frozenset(
        {
            "StepFailureHandled",
            "Step Functions Execution Status Change",
            "MediaConvert Job State Change",
            "Transcribe Job State Change",
            "Rekognition Video Analysis Complete",
            "Batch Inference Job State Change",
        }
    )

    #: Subscriber-count ceiling per bus (Service Quotas default, adjustable).
    SUBSCRIBERS_PER_BUS_QUOTA: int = 10_000

    #: Interface endpoint service suffix (``com.amazonaws.<region>.eventsv2``).
    VPC_ENDPOINT_SERVICE: str = "eventsv2"

    @staticmethod
    def supported(region: str) -> bool:
        """Whether ``region`` offers the Custom Event Bus.

        An unresolved token (environment-agnostic synth) reads as unsupported, so a
        synth that cannot know its Region never emits V2 resources it might not be
        able to create.
        """
        return region in Regions.FEATURES[EventsV2.FEATURE]

    @staticmethod
    def bus_name(resource_prefix: str, environment: str) -> str:
        """The V2 bus name. Same as the classic bus: the two namespaces are separate."""
        return f"{resource_prefix}-{environment}-events"

    @staticmethod
    def bus_arn_pattern(*, partition: str, region: str, account: str, bus_name: str) -> str:
        """IAM resource matching the named V2 bus whatever its generated suffix."""
        return f"arn:{partition}:events:{region}:{account}:event-busv2/{bus_name}/*"

    @staticmethod
    def subscriber_arn_pattern(
        *, partition: str, region: str, account: str, name_prefix: str
    ) -> str:
        """IAM resource matching subscribers whose name starts with ``name_prefix``."""
        return f"arn:{partition}:events:{region}:{account}:subscriber/{name_prefix}*"

    class SSMPaths:
        """SSM parameters DataPlaneStack writes for the V2 bus."""

        @staticmethod
        def bus_arn(resource_prefix: str, environment: str) -> str:
            return f"/{resource_prefix}/{environment}/events/v2-bus-arn"
