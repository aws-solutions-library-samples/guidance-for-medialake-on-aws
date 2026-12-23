"""The inline policy a connector worker's role carries, built from small statement rules.

A connector role's policy is a list of statements, and most of them are conditional: a
grant exists only when the connector has the feature it serves (uploads, first-part
intake, webhook mode, publishing its own events). Each rule below answers the
statements for one concern from the worker's grant inputs, and a shape's policy is its
rules applied in order. A new feature adds a rule; it does not add a parameter and a
branch to one long builder.

Two shapes exist: the queue shape (an S3 connector's worker, fed by its ingestion
queue) and the poll shape (a worker Scheduler ticks). Both are built here so the create
and the refresh paths write exactly the same document. A third, the landing shape (a
connector that copies into a bucket Media Lake makes), is the two combined in one role,
with every S3 statement limited to the landing bucket.

Pure: no AWS, no I/O. ``connector_role_boundary.json`` caps every statement these rules
can emit; ``tests/connectors/test_connector_provisioner.py`` checks that.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field
from typing import Any

from domain.published_events import CONNECTOR_EVENT_SOURCE
from domain.s3_grants import BUCKET_READ_ACTIONS, OBJECT_READ_ACTIONS, OBJECT_RETRIEVE_ACTIONS

__all__ = [
    "INLINE_POLICY_LIMIT",
    "LANDING_WORKER_RULES",
    "POLL_WORKER_RULES",
    "QUEUE_WORKER_RULES",
    "LandingWorkerGrants",
    "PolicyScope",
    "PollWorkerGrants",
    "QueueWorkerGrants",
    "landing_policy_document",
    "policy_document",
]

Statement = dict[str, Any]


@dataclass(frozen=True)
class PolicyScope:
    """Where the role lives: what every statement's resource names are built from."""

    region: str
    account: str
    #: ``{resource_prefix}-{environment}``.
    deployment: str
    #: The worker's log groups (``ConnectorResourceNames.ingest_log_group_wildcard``).
    log_group_wildcard: str


@dataclass(frozen=True)
class QueueWorkerGrants:
    """What a queue-shape (S3) worker's role grants."""

    bucket_name: str
    queue_arn: str
    dlq_t1_arn: str
    event_bus_name: str
    asset_api_execute_arn: str = ""
    human_review_table_arn: str = ""
    checksum_compute_queue_arn: str = ""
    upload_permission: str = "read_only"
    prefix: str | None = None
    part_ingest: bool = False
    #: The only top-level roots the role may touch, when the bucket is shared with the
    #: platform (the managed intake bucket: ``user`` and ``shared``). Empty: the whole
    #: bucket, or the prefix jail.
    object_roots: Sequence[str] = ()

    @property
    def object_resources(self) -> list[str]:
        """The objects under the connector's prefix jail (the whole bucket without one)."""
        if self.object_roots:
            return self.all_objects
        jail = (self.prefix or "").strip("/")
        if jail:
            return [f"arn:aws:s3:::{self.bucket_name}/{jail}/*"]
        return [f"arn:aws:s3:::{self.bucket_name}/*"]

    @property
    def all_objects(self) -> list[str]:
        """Every object the role may read, whatever the jail: the bucket, or its roots."""
        if self.object_roots:
            return [f"arn:aws:s3:::{self.bucket_name}/{root}/*" for root in self.object_roots]
        return [f"arn:aws:s3:::{self.bucket_name}/*"]


@dataclass(frozen=True)
class PollWorkerGrants:
    """What a poll-shape worker's role grants."""

    tenant_id: str
    state_pk: str
    connectors_table: str
    function_name: str
    integration_ids: Sequence[str] = ()
    execute_api_arns: Sequence[str] = ()
    integrations_cmk_arn: str = ""
    #: A worker that keeps rows it must later drop also deletes in its own partition.
    delete_rows: bool = False
    #: A worker that keeps its own state rows (a declared ``cleanup``) updates, deletes and
    #: batch-deletes them in its own partition: its delete sweeps them.
    owns_state: bool = False
    hooks_queue_arn: str = ""
    webhook_key_secret_name: str = ""
    event_bus_name: str = ""
    published_detail_types: Sequence[str] = field(default_factory=tuple)
    #: The queues of the type's declared worker functions: the main worker sends to
    #: them, and each function's event source mapping reads its own.
    function_queue_arns: Sequence[str] = ()

    @property
    def publishes(self) -> bool:
        return bool(self.event_bus_name and self.published_detail_types)


type Rule[G] = Callable[[PolicyScope, G], list[Statement]]


def policy_document[G](scope: PolicyScope, grants: G, rules: Sequence[Rule[G]]) -> str:
    """The policy document the rules give for these grants, as JSON."""
    statements = [s for rule in rules for s in rule(scope, grants)]
    return json.dumps({"Version": "2012-10-17", "Statement": statements})


def _logs_and_tracing(scope: PolicyScope, _grants: Any) -> list[Statement]:
    return [
        {
            "Sid": "CloudWatchLogs",
            "Effect": "Allow",
            "Action": ["logs:CreateLogGroup", "logs:CreateLogStream", "logs:PutLogEvents"],
            "Resource": [
                f"arn:aws:logs:{scope.region}:{scope.account}:log-group:"
                f"{scope.log_group_wildcard}:*"
            ],
        },
        {
            "Sid": "XRayTracing",
            "Effect": "Allow",
            "Action": ["xray:PutTraceSegments", "xray:PutTelemetryRecords"],
            "Resource": ["*"],
        },
    ]


def _bus_resources(scope: PolicyScope, event_bus_name: str) -> list[str]:
    return [
        f"arn:aws:events:{scope.region}:{scope.account}:event-bus/{event_bus_name}",
        # The EventsV2 bus of the same name (any generated id): the worker publishes
        # there when EVENT_BUS_ARN is set.
        f"arn:aws:events:{scope.region}:{scope.account}:event-busv2/{event_bus_name}/*",
    ]


# --- Queue shape (S3) ---------------------------------------------------------------


def _s3_read(scope: PolicyScope, g: QueueWorkerGrants) -> list[Statement]:
    return [
        # A retrieval writes no bytes: RestoreObject makes a temporary readable copy S3
        # owns, so every connector's worker may issue it on its own prefix, read_only
        # ones included.
        {
            "Sid": "S3Retrieve",
            "Effect": "Allow",
            "Action": list(OBJECT_RETRIEVE_ACTIONS),
            "Resource": g.object_resources,
        },
        {
            "Sid": "S3ReadAccess",
            "Effect": "Allow",
            # GetObjectAttributes is the checksum-acquisition call: without it the
            # worker degrades to hashless ingest on every object.
            "Action": list(OBJECT_READ_ACTIONS),
            "Resource": g.all_objects,
        },
        {
            "Sid": "S3BucketRead",
            "Effect": "Allow",
            # ListBucket makes HeadObject answer an honest 404 rather than 403, which the
            # delete-marker reconciliation depends on.
            "Action": list(BUCKET_READ_ACTIONS),
            "Resource": [f"arn:aws:s3:::{g.bucket_name}"],
        },
        # Reading an SSE-KMS object and its native checksum needs kms:Decrypt on its
        # key. Decrypt only, and only through S3. A customer CMK in another account
        # still needs its own key policy.
        {
            "Sid": "KmsDecryptViaS3",
            "Effect": "Allow",
            "Action": ["kms:Decrypt"],
            "Resource": [f"arn:aws:kms:{scope.region}:{scope.account}:key/*"],
            "Condition": {"StringEquals": {"kms:ViaService": f"s3.{scope.region}.amazonaws.com"}},
        },
    ]


def _queue_access(_scope: PolicyScope, g: QueueWorkerGrants) -> list[Statement]:
    return [
        {
            "Sid": "SQSAccess",
            "Effect": "Allow",
            # ChangeMessageVisibility: the worker holds back an object its storage root
            # does not accept yet, with a backoff, before the redrive limit.
            "Action": [
                "sqs:ReceiveMessage",
                "sqs:DeleteMessage",
                "sqs:GetQueueAttributes",
                "sqs:SendMessage",
                "sqs:ChangeMessageVisibility",
            ],
            "Resource": [g.queue_arn, g.dlq_t1_arn],
        }
    ]


def _queue_event_publish(scope: PolicyScope, g: QueueWorkerGrants) -> list[Statement]:
    return [
        {
            "Sid": "EventBridgePublish",
            "Effect": "Allow",
            "Action": ["events:PutEvents"],
            "Resource": _bus_resources(scope, g.event_bus_name),
        }
    ]


def _asset_service(_scope: PolicyScope, g: QueueWorkerGrants) -> list[Statement]:
    # The worker calls the Assets API with SigV4-signed execute-api requests.
    if not g.asset_api_execute_arn:
        return []
    return [
        {
            "Sid": "AssetServiceInvoke",
            "Effect": "Allow",
            "Action": ["execute-api:Invoke"],
            "Resource": [g.asset_api_execute_arn],
        }
    ]


def _human_review(_scope: PolicyScope, g: QueueWorkerGrants) -> list[Statement]:
    # Same-account only; a cross-account worker falls back to its Tier-1 DLQ.
    if not g.human_review_table_arn:
        return []
    return [
        {
            "Sid": "HumanReviewWrite",
            "Effect": "Allow",
            "Action": ["dynamodb:PutItem", "dynamodb:UpdateItem"],
            "Resource": [g.human_review_table_arn],
        }
    ]


def _checksum_enqueue(_scope: PolicyScope, g: QueueWorkerGrants) -> list[Statement]:
    # SendMessage only: the shared compute worker consumes it.
    if not g.checksum_compute_queue_arn:
        return []
    return [
        {
            "Sid": "ChecksumComputeEnqueue",
            "Effect": "Allow",
            "Action": ["sqs:SendMessage"],
            "Resource": [g.checksum_compute_queue_arn],
        }
    ]


def _upload_write(_scope: PolicyScope, g: QueueWorkerGrants) -> list[Statement]:
    # Connector-targeted uploads (opt-in at onboarding), scoped to the prefix jail.
    if g.upload_permission != "read_write":
        return []
    return [
        {
            "Sid": "S3UploadWrite",
            "Effect": "Allow",
            "Action": [
                "s3:PutObject",
                "s3:PutObjectTagging",
                # Tagging the current version of a versioned object for a colder
                # placement (set_tier) is authorised as a version tagging write.
                "s3:PutObjectVersionTagging",
                "s3:AbortMultipartUpload",
                "s3:ListMultipartUploadParts",
            ],
            "Resource": g.object_resources,
        },
        {
            "Sid": "S3UploadBucketMultipart",
            "Effect": "Allow",
            "Action": ["s3:ListBucketMultipartUploads"],
            "Resource": [f"arn:aws:s3:::{g.bucket_name}"],
        },
    ]


def _part_ingest(_scope: PolicyScope, g: QueueWorkerGrants) -> list[Statement]:
    # First-part intake: GetPart authorizes s3:GetObject and s3:GetIncompleteUpload.
    if not g.part_ingest:
        return []
    return [
        {
            "Sid": "S3PartIngestObjects",
            "Effect": "Allow",
            "Action": ["s3:GetIncompleteUpload"],
            "Resource": g.all_objects,
        }
    ]


#: The queue-shape worker's policy, in statement order.
QUEUE_WORKER_RULES: tuple[Rule[QueueWorkerGrants], ...] = (
    _s3_read,
    _queue_access,
    _queue_event_publish,
    _logs_and_tracing,
    _asset_service,
    _human_review,
    _checksum_enqueue,
    _upload_write,
    _part_ingest,
)


# --- Poll shape ---------------------------------------------------------------------


def _partition(scope: PolicyScope, g: PollWorkerGrants) -> list[Statement]:
    actions = ["dynamodb:Query", "dynamodb:GetItem", "dynamodb:PutItem"]
    if g.publishes:
        actions.append("dynamodb:UpdateItem")
    if g.delete_rows:
        actions.append("dynamodb:DeleteItem")
    if g.owns_state:
        actions.extend(
            a
            # No BatchWriteItem: the permissions boundary does not allow it, so a sweep
            # deletes row by row (a grant outside the boundary is silently not effective).
            for a in ("dynamodb:UpdateItem", "dynamodb:DeleteItem")
            if a not in actions
        )
    return [
        {
            "Sid": "ConnectorPartition",
            "Effect": "Allow",
            "Action": actions,
            "Resource": [
                f"arn:aws:dynamodb:{scope.region}:{scope.account}:table/{g.connectors_table}"
            ],
            "Condition": {"ForAllValues:StringEquals": {"dynamodb:LeadingKeys": [g.state_pk]}},
        },
        {
            "Sid": "SelfInvoke",
            "Effect": "Allow",
            "Action": ["lambda:InvokeFunction"],
            "Resource": [
                f"arn:aws:lambda:{scope.region}:{scope.account}:function:{g.function_name}"
            ],
        },
    ]


def _platform_api(_scope: PolicyScope, g: PollWorkerGrants) -> list[Statement]:
    arns = [arn for arn in g.execute_api_arns if arn]
    if not arns:
        return []
    return [
        {
            "Sid": "PlatformApiInvoke",
            "Effect": "Allow",
            "Action": ["execute-api:Invoke"],
            "Resource": arns,
        }
    ]


def _integration_secrets(scope: PolicyScope, g: PollWorkerGrants) -> list[Statement]:
    # The integrations service names a secret ``{deployment}/{tenant}/integration/{id}``;
    # Secrets Manager appends six characters to the ARN. The tags pin tenant and id too.
    return [
        {
            "Sid": f"IntegrationSecret{index}",
            "Effect": "Allow",
            "Action": ["secretsmanager:GetSecretValue"],
            "Resource": [
                f"arn:aws:secretsmanager:{scope.region}:{scope.account}:secret:"
                f"{scope.deployment}/{g.tenant_id}/integration/{integration_id}-??????"
            ],
            "Condition": {
                "StringEquals": {
                    "secretsmanager:ResourceTag/tenant_id": g.tenant_id,
                    "secretsmanager:ResourceTag/integration_id": integration_id,
                }
            },
        }
        for index, integration_id in enumerate(g.integration_ids)
    ]


def _hooks_queue(_scope: PolicyScope, g: PollWorkerGrants) -> list[Statement]:
    if not g.hooks_queue_arn:
        return []
    return [
        {
            "Sid": "HooksQueue",
            "Effect": "Allow",
            "Action": [
                "sqs:ReceiveMessage",
                "sqs:DeleteMessage",
                "sqs:GetQueueAttributes",
                "sqs:ChangeMessageVisibility",
                "sqs:SendMessage",
            ],
            "Resource": [g.hooks_queue_arn],
        }
    ]


def _function_queues(_scope: PolicyScope, g: PollWorkerGrants) -> list[Statement]:
    if not g.function_queue_arns:
        return []
    return [
        {
            "Sid": "WorkerFunctionQueues",
            "Effect": "Allow",
            "Action": [
                "sqs:ReceiveMessage",
                "sqs:DeleteMessage",
                "sqs:GetQueueAttributes",
                "sqs:ChangeMessageVisibility",
                "sqs:SendMessage",
            ],
            "Resource": list(g.function_queue_arns),
        }
    ]


#: What the copy engine (``shared_utilities.remote_copy``) does in a landing bucket:
#: multipart and single uploads with tags, reading back for the check, listing an open
#: upload's parts to complete it, aborting, and deleting the version of a copy that
#: failed its check.
COPY_ENGINE_OBJECT_ACTIONS = (
    "s3:PutObject",
    "s3:PutObjectTagging",
    "s3:GetObject",
    "s3:GetObjectVersion",
    "s3:AbortMultipartUpload",
    "s3:ListMultipartUploadParts",
    "s3:DeleteObjectVersion",
)


def _webhook_key(scope: PolicyScope, g: PollWorkerGrants) -> list[Statement]:
    if not g.webhook_key_secret_name:
        return []
    return [
        {
            "Sid": "WebhookKey",
            "Effect": "Allow",
            "Action": [
                "secretsmanager:GetSecretValue",
                "secretsmanager:PutSecretValue",
                "secretsmanager:DescribeSecret",
            ],
            "Resource": [
                f"arn:aws:secretsmanager:{scope.region}:{scope.account}:secret:"
                f"{g.webhook_key_secret_name}-??????"
            ],
        },
        {
            # GetRandomPassword has no resource; the rotation's new key.
            "Sid": "WebhookKeyGenerate",
            "Effect": "Allow",
            "Action": ["secretsmanager:GetRandomPassword"],
            "Resource": ["*"],
        },
    ]


def _own_events(scope: PolicyScope, g: PollWorkerGrants) -> list[Statement]:
    # Only the type's own detail types, as media-lake.connectors.
    if not g.publishes:
        return []
    return [
        {
            "Sid": "PublishConnectorEvents",
            "Effect": "Allow",
            "Action": ["events:PutEvents"],
            "Resource": _bus_resources(scope, g.event_bus_name),
            "Condition": {
                "StringEquals": {
                    "events:source": [CONNECTOR_EVENT_SOURCE],
                    "events:detail-type": sorted(g.published_detail_types),
                }
            },
        }
    ]


def _integration_key(scope: PolicyScope, g: PollWorkerGrants) -> list[Statement]:
    if not (g.integration_ids and g.integrations_cmk_arn):
        return []
    return [
        {
            "Sid": "IntegrationSecretKey",
            "Effect": "Allow",
            "Action": ["kms:Decrypt"],
            "Resource": [g.integrations_cmk_arn],
            "Condition": {
                "StringEquals": {"kms:ViaService": f"secretsmanager.{scope.region}.amazonaws.com"}
            },
        }
    ]


#: The poll-shape worker's policy, in statement order.
POLL_WORKER_RULES: tuple[Rule[PollWorkerGrants], ...] = (
    _partition,
    _logs_and_tracing,
    _platform_api,
    _integration_secrets,
    _hooks_queue,
    _webhook_key,
    _own_events,
    _integration_key,
    _function_queues,
)


# --- Landing shape: a poll worker that copies into a bucket Media Lake made ----------

#: The inline policy limit of IAM: 10,240 characters, whitespace not counted.
INLINE_POLICY_LIMIT = 10_240


@dataclass(frozen=True)
class LandingWorkerGrants:
    """What the one role of a landing connector grants (design 4.4).

    All of the connector's functions share the role: the ingest function (the pinned S3
    package, fed by the ingestion queue) and the poll worker with its declared functions.
    So the policy is the queue worker's rules and the poll worker's rules, with every S3
    statement limited to the landing bucket: the read the ingest function needs, and the
    write and multipart calls the copy engine makes.
    """

    #: ``bucket_name`` of ``queue`` is the landing bucket.
    queue: QueueWorkerGrants
    poll: PollWorkerGrants
    #: Set for a type that signs in with a web identity token (an Azure type): the
    #: statement allows ``sts:GetWebIdentityToken`` for exactly this audience.
    token_audience: str = ""

    def __post_init__(self) -> None:
        if not self.queue.bucket_name:
            raise ValueError("a landing connector needs its landing bucket")
        if self.queue.upload_permission != "read_only":
            raise ValueError("a landing bucket is never written through Media Lake uploads")
        if self.queue.prefix or self.queue.object_roots:
            raise ValueError("a landing bucket is the whole bucket: no prefix or object roots")
        if "*" in self.token_audience:
            raise ValueError("the token audience must be exact")

    @property
    def bucket_name(self) -> str:
        return self.queue.bucket_name

    @property
    def bucket_arn(self) -> str:
        return f"arn:aws:s3:::{self.bucket_name}"

    @property
    def objects_arn(self) -> str:
        return f"arn:aws:s3:::{self.bucket_name}/*"


def _landing_write(scope: PolicyScope, g: LandingWorkerGrants) -> list[Statement]:
    """What the copy engine does in the landing bucket, and nowhere else.

    The copy engine's object actions (multipart and single uploads with tags, read-back for
    the check, completing and aborting an open upload, deleting the version of a copy that
    failed its check), the bucket-level multipart listing, and the KMS calls S3 makes for
    them in the deployment's own Region.
    """
    return [
        {
            "Sid": "LandingBucketWrites",
            "Effect": "Allow",
            "Action": list(COPY_ENGINE_OBJECT_ACTIONS),
            "Resource": [g.objects_arn],
        },
        {
            "Sid": "LandingBucketMultipart",
            "Effect": "Allow",
            "Action": ["s3:ListBucketMultipartUploads"],
            "Resource": [g.bucket_arn],
        },
        {
            "Sid": "LandingKmsViaS3",
            "Effect": "Allow",
            "Action": ["kms:GenerateDataKey", "kms:Decrypt"],
            "Resource": [f"arn:aws:kms:{scope.region}:{scope.account}:key/*"],
            "Condition": {"StringEquals": {"kms:ViaService": f"s3.{scope.region}.amazonaws.com"}},
        },
    ]


def _web_identity_token(_scope: PolicyScope, g: LandingWorkerGrants) -> list[Statement]:
    """``sts:GetWebIdentityToken`` for the declared audience and no other.

    ``sts:IdentityTokenAudience`` is a multivalued key (a request may name several
    audiences). ``ForAllValues`` requires every requested audience to be the declared one;
    a plain ``StringEquals`` would pass a request that also names another. ``ForAllValues``
    alone passes a request with no audience, so ``Null: false`` requires the key to be
    there. This is the form AWS's page for the key gives for an Allow statement
    (https://docs.aws.amazon.com/IAM/latest/UserGuide/reference_policies_iam-condition-keys.html).
    The role boundary carries the same two conditions.
    """
    if not g.token_audience:
        return []
    return [
        {
            "Sid": "WebIdentityToken",
            "Effect": "Allow",
            "Action": ["sts:GetWebIdentityToken"],
            "Resource": ["*"],
            "Condition": {
                "ForAllValues:StringEquals": {"sts:IdentityTokenAudience": [g.token_audience]},
                "Null": {"sts:IdentityTokenAudience": "false"},
            },
        }
    ]


def _queue_side(rule: Rule[QueueWorkerGrants]) -> Rule[LandingWorkerGrants]:
    return lambda scope, g: rule(scope, g.queue)


def _poll_side(rule: Rule[PollWorkerGrants]) -> Rule[LandingWorkerGrants]:
    return lambda scope, g: rule(scope, g.poll)


#: The landing connector's policy, in statement order. Both sides' logging rule is one
#: statement pair (a policy's ``Sid`` is unique), and uploads through Media Lake are
#: never granted (``upload_permission`` is fixed to ``read_only``).
LANDING_WORKER_RULES: tuple[Rule[LandingWorkerGrants], ...] = (
    _queue_side(_s3_read),
    _landing_write,
    _queue_side(_queue_access),
    _queue_side(_queue_event_publish),
    _queue_side(_logs_and_tracing),
    _queue_side(_asset_service),
    _queue_side(_human_review),
    _queue_side(_checksum_enqueue),
    _queue_side(_part_ingest),
    _poll_side(_partition),
    _poll_side(_platform_api),
    _poll_side(_integration_secrets),
    _poll_side(_hooks_queue),
    _poll_side(_webhook_key),
    _poll_side(_own_events),
    _poll_side(_integration_key),
    _poll_side(_function_queues),
    _web_identity_token,
)


def landing_policy_document(scope: PolicyScope, grants: LandingWorkerGrants) -> str:
    """The one inline policy of a landing connector's role, as JSON.

    Raises:
        ValueError: when the document would not fit IAM's inline policy limit, so the
            create fails before it calls IAM.
    """
    document = policy_document(scope, grants, LANDING_WORKER_RULES)
    size = len(json.dumps(json.loads(document), separators=(",", ":")))
    if size > INLINE_POLICY_LIMIT:
        raise ValueError(
            f"the landing connector policy is {size} characters; IAM allows {INLINE_POLICY_LIMIT}"
        )
    return document
