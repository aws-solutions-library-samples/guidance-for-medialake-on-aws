"""The ``models-runtime`` table adapter.

The only writer of the runtime table, which lives in home only. Every write that
changes who owns an installation, a Deployment slot or a preview is **conditional** and,
where several items must move together, one ``TransactWriteItems``:

* **install** — ``REQUEST#`` token, ``SOURCE#`` uniqueness, Model, Version, ArtifactSets,
  Rollout, Deployments with their ``DEPLOYKEY#`` items, the preview's consumption and a
  check of every record version the preview bound, in one transaction;
* **removal** — the tombstone, and the ``DEPLOYKEY#`` delete only while it still holds
  this ``deploymentId``; ``cleanup_pending``, the rollout-deadline exception and
  ``cleanup_abandoned`` never release it;
* **delete-version** — refused with ``VERSION_IN_USE`` and guarded, in its transaction, by
  condition checks on every live Deployment and the Model's version token;
* **uninstall** — finalizes only when every Deployment is a ``removed`` tombstone, and
  deletes ``SOURCE#`` only while it points to this installation.

The runtime table is deployment-wide platform state, not tenant data, so its
partition keys are ``MODEL#``/``SOURCE#``/``LOCATION#``… rather than ``TENANT#``. No
method scans the table: every listing is a ``Query`` on the base table or an index.
"""

from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from decimal import Decimal
from enum import StrEnum
from typing import Any

from aws_lambda_powertools import Logger
from boto3.dynamodb.types import TypeDeserializer, TypeSerializer
from botocore.exceptions import ClientError
from pydantic import BaseModel

from shared_utilities.dynamo_utils import floats_to_decimal

from ..drivers.base import DeleteResult
from ..errors import (
    ErrorCode,
    PlanStaleError,
    PreflightError,
    PreviewError,
    SourceConflictError,
    StateError,
)
from ..state.clock import epoch_seconds, format_instant
from ..state.entities import (
    HOME_LOCATION_ID,
    ArtifactBundle,
    ArtifactReplica,
    ArtifactSet,
    Deployment,
    DeploymentUniqueness,
    IdempotencyRecord,
    ImageBuild,
    Location,
    Model,
    ModelLock,
    PlacementPreview,
    Plan,
    Rollout,
    RolloutWave,
    SourceUniqueness,
    StreamSequence,
    Version,
)
from ..state.enums import (
    ArtifactReplicaStatus,
    ArtifactSetStatus,
    DeploymentStatus,
    HubTokenStatus,
    ImageBuildStatus,
    ItemKind,
    LocationStatus,
    ModelStatus,
    PlanStatus,
    PreflightStatus,
    PreviewOperation,
    PreviewStatus,
    RolloutStatus,
    SatelliteAttachment,
    VersionStatus,
)
from ..state.identity import deploy_key_hash, new_id, source_key_hash
from ..state.location_rules import check_location_status_change, deployments_using
from ..state.placement import PlacementPolicy
from ..state.preflight import (
    HubPackage,
    HubTokenRecord,
    Preflight,
    PreflightBinding,
    PreflightUse,
    check_preflight_use,
)
from ..state.preview import EvaluationSnapshot, PreviewUse, check_preview_use
from ..state.status import catalog_rows, derive_model_status
from .table_schema import (
    ATTACHMENT_INDEX,
    ENDPOINT_INDEX,
    LOCATION_INDEX,
    STATUS_INDEX,
)

logger = Logger(child=True)

__all__ = [
    "CLEANUP_RETRY_EVERY",
    "CLEANUP_RETRY_FIRST",
    "DEFAULT_REQUEST_TTL",
    "InstallRequest",
    "InstallResult",
    "ModelPartition",
    "RemovalOutcome",
    "RemovalResult",
    "RuntimeTable",
    "UpgradeRequest",
    "removal_outcome",
]

#: A ``cleanup_pending`` item is retried after 1 h, then every 6 h.
CLEANUP_RETRY_FIRST = timedelta(hours=1)
#: Every later ``cleanup_pending`` retry.
CLEANUP_RETRY_EVERY = timedelta(hours=6)
#: The client retry window after which a ``REQUEST#`` token expires.
DEFAULT_REQUEST_TTL = timedelta(days=1)
#: DynamoDB's TransactWriteItems limit.
_TX_MAX = 100

_SER = TypeSerializer()
_DESER = TypeDeserializer()


# ---------------------------------------------------------------------------
# Keys
# ---------------------------------------------------------------------------


def model_pk(installation_id: str) -> str:
    return f"MODEL#{installation_id}"


def source_pk(source_key: str) -> str:
    return f"SOURCE#{source_key_hash(source_key)}"


def deploykey_pk(installation_id: str, location_id: str, profile: str, driver_id: str) -> str:
    return f"DEPLOYKEY#{deploy_key_hash(installation_id, location_id, profile, driver_id)}"


def preview_pk(preview_id: str) -> str:
    return f"PREVIEW#{preview_id}"


def preflight_pk(preflight_id: str) -> str:
    return f"PREFLIGHT#{preflight_id}"


def hub_package_pk(source_key: str) -> str:
    return f"HUBPKG#{source_key_hash(source_key)}"


#: The one Hub import token record of this deployment.
HUB_TOKEN_PK = "PLATFORM#HUBTOKEN"  # lambda-security: not-a-secret (a table partition key)


def location_pk(location_id: str) -> str:
    return f"LOCATION#{location_id}"


def request_pk(idempotency_key: str) -> str:
    return f"REQUEST#{idempotency_key}"


_SK_MODEL = "MODEL"
_SK_LOCK = "LOCK"
_SK_DEPLOYKEY = "DEPLOYMENT"
_SK_SOURCE = "INSTALLATION"
_SK_PREVIEW = "PREVIEW"
_SK_PREFLIGHT = "PREFLIGHT"
_SK_HUB_TOKEN = "HUBTOKEN"  # lambda-security: not-a-secret (a table sort key)
_SK_LOCATION = "LOCATION"
#: The location listing partition (one item per satellite location, written at attach).
LOCATIONS_PK = "LOCATIONS"
#: ``LOCATION#<id>`` / ``PIN#<fingerprint>``: a pinned status signing key.
PIN_SK_PREFIX = "PIN#"


def _keys(entity: BaseModel) -> tuple[str, str, ItemKind | None]:
    """``(PK, SK, item_kind)`` for every entity the table stores."""
    match entity:
        case Model():
            return model_pk(entity.installation_id), _SK_MODEL, ItemKind.MODEL
        case Version():
            return (
                model_pk(entity.installation_id),
                f"VERSION#{entity.version}",
                ItemKind.VERSION,
            )
        case ArtifactSet():
            return (
                model_pk(entity.installation_id),
                f"ARTSET#{entity.version}#{entity.profile}",
                ItemKind.ARTIFACT_SET,
            )
        case ArtifactReplica():
            return (
                model_pk(entity.installation_id),
                f"REPLICA#{entity.version}#{entity.profile}#{entity.location_id}",
                ItemKind.ARTIFACT_REPLICA,
            )
        case Deployment():
            return (
                model_pk(entity.installation_id),
                f"DEPLOYMENT#{entity.deployment_id}",
                ItemKind.DEPLOYMENT,
            )
        case DeploymentUniqueness():
            return f"DEPLOYKEY#{entity.deploy_key}", _SK_DEPLOYKEY, ItemKind.DEPLOYMENT_UNIQUENESS
        case SourceUniqueness():
            return source_pk(entity.source_key), _SK_SOURCE, ItemKind.SOURCE_UNIQUENESS
        case Plan():
            return model_pk(entity.installation_id), f"PLAN#{entity.plan_id}", ItemKind.PLAN
        case PlacementPreview():
            return preview_pk(entity.preview_id), _SK_PREVIEW, ItemKind.PREVIEW
        case Preflight():
            return preflight_pk(entity.preflight_id), _SK_PREFLIGHT, ItemKind.PREFLIGHT
        case HubTokenRecord():
            return HUB_TOKEN_PK, _SK_HUB_TOKEN, ItemKind.HUB_TOKEN
        case HubPackage():
            return (
                hub_package_pk(entity.source_key),
                f"VERSION#{entity.version}",
                ItemKind.HUB_PACKAGE,
            )
        case Rollout():
            return (
                model_pk(entity.installation_id),
                f"ROLLOUT#{entity.rollout_id}",
                ItemKind.ROLLOUT,
            )
        case Location():
            return location_pk(entity.location_id), _SK_LOCATION, ItemKind.LOCATION
        case StreamSequence():
            return (
                location_pk(entity.location_id),
                f"STREAM#{entity.entity_kind}#{entity.entity_id}",
                ItemKind.STREAM,
            )
        case IdempotencyRecord():
            return request_pk(entity.idempotency_key), entity.operation, ItemKind.REQUEST
        case ModelLock():
            return model_pk(entity.installation_id), _SK_LOCK, None
    raise TypeError(f"{type(entity).__name__} is not a runtime-table item")


# ---------------------------------------------------------------------------
# Encoding
# ---------------------------------------------------------------------------


def _native(value: Any) -> Any:
    """Decimal → int/float, recursively, for values read back from DynamoDB."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: _native(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_native(v) for v in value]
    return value


def _status_of(entity: BaseModel) -> str | None:
    if isinstance(entity, Model):
        return entity.aggregate_status.value
    status = getattr(entity, "status", None)
    return str(status) if status is not None else None


def to_item(entity: BaseModel) -> dict[str, Any]:
    """The stored item (python types): business fields plus keys and GSI attributes.

    Top-level ``None`` values are dropped, so the sparse indexes (``deadline_at``,
    ``endpoint_name``, ``attached_satellite_ref``) only hold items that carry them.
    """
    pk, sk, kind = _keys(entity)
    body = {k: v for k, v in entity.model_dump(mode="json").items() if v is not None}
    item: dict[str, Any] = {"PK": pk, "SK": sk, **body}
    if kind is not None:
        item["item_kind"] = kind.value
        status = _status_of(entity)
        if status is not None:
            item["status"] = status
            item["status_key"] = f"{kind.value}#{status}"
    if isinstance(entity, Deployment) and entity.endpoint_name:
        item["endpoint_name"] = entity.endpoint_name
    return item


def _marshal(item: Mapping[str, Any]) -> dict[str, Any]:
    return {k: _SER.serialize(v) for k, v in floats_to_decimal(dict(item)).items()}


def _unmarshal(raw: Mapping[str, Any]) -> dict[str, Any]:
    return _native({k: _DESER.deserialize(v) for k, v in raw.items()})


def _values(values: Mapping[str, Any]) -> dict[str, Any]:
    return {k: _SER.serialize(floats_to_decimal(v)) for k, v in values.items()}


def _hydrate(item: Mapping[str, Any]) -> BaseModel | None:
    sk = item["SK"]
    kinds: dict[str, type[BaseModel]] = {
        ItemKind.MODEL.value: Model,
        ItemKind.VERSION.value: Version,
        ItemKind.ARTIFACT_SET.value: ArtifactSet,
        ItemKind.ARTIFACT_REPLICA.value: ArtifactReplica,
        ItemKind.DEPLOYMENT.value: Deployment,
        ItemKind.PLAN.value: Plan,
        ItemKind.ROLLOUT.value: Rollout,
    }
    if sk == _SK_LOCK:
        return ModelLock.model_validate(item)
    cls = kinds.get(item.get("item_kind", ""))
    return cls.model_validate(item) if cls else None


# ---------------------------------------------------------------------------
# Results
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class InstallRequest:
    """Everything the confirmed install writes."""

    idempotency_key: str
    payload_digest: str
    model: Model
    version: Version
    artifact_sets: Sequence[ArtifactSet]
    deployments: Sequence[Deployment]
    rollout: Rollout | None
    now: datetime
    preview_id: str | None = None
    #: The versions the preview bound, re-checked inside the transaction.
    preview_snapshot: EvaluationSnapshot | None = None
    #: A Hub install: the passing preflight it consumes and the package generated
    #: from it, both in the same transaction as the installation.
    preflight_id: str | None = None
    hub_package: HubPackage | None = None


@dataclass(frozen=True)
class UpgradeRequest:
    """Everything a confirmed upgrade writes in one transaction.

    ``version`` and ``artifact_sets`` are only the items that do not exist yet (an upgrade
    back to a version a rolled-back Rollout abandoned reuses its Version). The Model's
    ``versionToken`` is checked against the one the preview bound and rotated, which
    serializes the upgrade against every other token-checked write.
    """

    idempotency_key: str
    payload_digest: str
    installation_id: str
    expected_version_token: str
    rollout: Rollout
    result: Mapping[str, Any]
    now: datetime
    preview_id: str
    preview_snapshot: EvaluationSnapshot
    version: Version | None = None
    artifact_sets: Sequence[ArtifactSet] = ()
    #: A Hub upgrade: its new preflight, consumed here, and the generated package.
    preflight_id: str | None = None
    hub_package: HubPackage | None = None


@dataclass(frozen=True)
class PolicyChangeRequest:
    """A confirmed placement change in one transaction.

    The Model's placement becomes the preview's frozen policy (``policyVersion`` + 1) under the
    version token the preview bound, which is rotated. ``roles`` sets Deployment roles and
    priorities (failover); ``deployments`` and ``rollout`` are created (add-deployment). The
    removal itself runs in the deploy worker after this commits.
    """

    idempotency_key: str
    payload_digest: str
    installation_id: str
    expected_version_token: str
    placement: PlacementPolicy
    roles: Mapping[str, tuple[str, int]]  # deployment_id → (role, priority)
    result: Mapping[str, Any]
    now: datetime
    preview_id: str
    preview_snapshot: EvaluationSnapshot
    operation: PreviewOperation = PreviewOperation.FAILOVER
    deployments: Sequence[Deployment] = ()
    rollout: Rollout | None = None
    #: The catalog's location list for the new members, when the Model has one.
    catalog_locations: Sequence[str] | None = None
    #: A plan confirm consumes the pending plan instead of a preview.
    plan_id: str | None = None
    #: The ``REQUEST#`` operation when it differs from the preview's (``confirm-plan``).
    request_operation: str | None = None


#: The name the failover call was written against.
FailoverRequest = PolicyChangeRequest


@dataclass(frozen=True)
class InstallResult:
    installation_id: str
    deployment_ids: tuple[str, ...]
    rollout_id: str | None
    replayed: bool = False

    def as_record(self) -> dict[str, Any]:
        return {
            "installation_id": self.installation_id,
            "deployment_ids": list(self.deployment_ids),
            "rollout_id": self.rollout_id,
        }


class RemovalOutcome(StrEnum):
    """How the removal's final transaction ends a Deployment."""

    #: Every resource deleted and the existence probes found nothing: ``removed``.
    VERIFIED = "verified"
    #: A deletion failed or a probe still found the resource: ``cleanup_pending``.
    UNVERIFIED = "unverified"
    #: Rollout deadline path after verified cleanup: ``failed ROLLOUT_DEADLINE_EXCEEDED``.
    DEADLINE_CLEANUP = "deadline_cleanup"


def removal_outcome(result: DeleteResult) -> RemovalOutcome:
    """The removal outcome a driver ``delete`` supports.

    Any registry row the driver could not delete and deregister keeps the Deployment
    ``cleanup_pending`` — and so keeps its ``DEPLOYKEY`` — until a retry removes it.
    """
    return RemovalOutcome.UNVERIFIED if result.remaining_registry_rows else RemovalOutcome.VERIFIED


@dataclass(frozen=True)
class RemovalResult:
    deployment: Deployment
    released_deploy_key: bool


@dataclass
class ModelPartition:
    """Every item under ``MODEL#<installationId>``, by kind."""

    model: Model | None = None
    versions: list[Version] = field(default_factory=list)
    artifact_sets: list[ArtifactSet] = field(default_factory=list)
    replicas: list[ArtifactReplica] = field(default_factory=list)
    deployments: list[Deployment] = field(default_factory=list)
    rollouts: list[Rollout] = field(default_factory=list)
    plans: list[Plan] = field(default_factory=list)
    lock: ModelLock | None = None

    def add(self, entity: BaseModel) -> None:
        match entity:
            case Model():
                self.model = entity
            case Version():
                self.versions.append(entity)
            case ArtifactSet():
                self.artifact_sets.append(entity)
            case ArtifactReplica():
                self.replicas.append(entity)
            case Deployment():
                self.deployments.append(entity)
            case Rollout():
                self.rollouts.append(entity)
            case Plan():
                self.plans.append(entity)
            case ModelLock():
                self.lock = entity


#: Statuses from which the removal's final transaction may end a Deployment.
_REMOVABLE = (
    DeploymentStatus.DRAINING,
    DeploymentStatus.CLEANUP_PENDING,
    DeploymentStatus.FAILED,
)
#: Not-ready statuses a rollout-deadline cleanup may delete. ``updating`` is an
#: upgrade in flight, which finishes or rolls back instead.
_DEADLINE_CLEANABLE = (
    DeploymentStatus.QUEUED,
    DeploymentStatus.WAITING_FOR_ARTIFACTS,
    DeploymentStatus.PROVISIONING,
    DeploymentStatus.WAITING_FOR_CAPACITY,
    DeploymentStatus.FAILED,
    DeploymentStatus.CLEANUP_PENDING,
)
_SETTABLE_DEPLOYMENT_FIELDS = frozenset(
    {
        "current_version",
        "desired_version",
        # An applied upgrade moves the target version's config onto the Deployment.
        "driver_config",
        "physical_names",
        "target_descriptor",
        "registry_refs",
        "wave",
        "scaling",
        "alarms",
        "created_by_rollout_id",
        "capacity_attempts",
        "deferred_cleanup",
        "deferred_cleanup_after",
    }
)


def _cancel_codes(exc: ClientError) -> list[str]:
    return [r.get("Code", "None") for r in exc.response.get("CancellationReasons", [])]


def _is(exc: ClientError, code: str) -> bool:
    return exc.response.get("Error", {}).get("Code") == code


# ---------------------------------------------------------------------------
# The adapter
# ---------------------------------------------------------------------------


class RuntimeTable:
    """Reads and conditional writes on the ``models-runtime`` table."""

    def __init__(
        self,
        table_name: str,
        client: Any = None,
        *,
        request_ttl: timedelta = DEFAULT_REQUEST_TTL,
    ) -> None:
        self._table_name = table_name
        self._client = client
        self._request_ttl = request_ttl

    @property
    def table_name(self) -> str:
        return self._table_name

    @property
    def client(self) -> Any:
        if self._client is None:
            import boto3  # noqa: PLC0415 — lazily, so importing this module opens no client

            self._client = boto3.client("dynamodb")
        return self._client

    # -- low-level helpers ------------------------------------------------

    def _get(self, pk: str, sk: str) -> dict[str, Any] | None:
        raw = self.client.get_item(
            TableName=self._table_name, Key=_marshal({"PK": pk, "SK": sk}), ConsistentRead=True
        ).get("Item")
        return _unmarshal(raw) if raw else None

    def _put(self, entity: BaseModel, **condition: Any) -> dict[str, Any]:
        return {
            "Put": {"TableName": self._table_name, "Item": _marshal(to_item(entity)), **condition}
        }

    def _key(self, pk: str, sk: str) -> dict[str, Any]:
        return _marshal({"PK": pk, "SK": sk})

    def _query(self, **kwargs: Any) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        kwargs = {"TableName": self._table_name, **kwargs}
        while True:
            page = self.client.query(**kwargs)
            out.extend(_unmarshal(i) for i in page.get("Items", []))
            if not page.get("LastEvaluatedKey"):
                return out
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def _transact(self, items: list[dict[str, Any]]) -> None:
        if len(items) > _TX_MAX:
            raise StateError(
                ErrorCode.TRANSACTION_TOO_LARGE,
                f"{len(items)} items exceed the {_TX_MAX}-item transaction limit",
            )
        self.client.transact_write_items(TransactItems=items)

    # -- reads -------------------------------------------------------------

    def read_model(self, installation_id: str) -> ModelPartition:
        part = ModelPartition()
        for item in self._query(
            KeyConditionExpression="PK = :pk",
            ExpressionAttributeValues=_values({":pk": model_pk(installation_id)}),
            ConsistentRead=True,
        ):
            entity = _hydrate(item)
            if entity is not None:
                part.add(entity)
        return part

    def get_model(self, installation_id: str) -> Model | None:
        item = self._get(model_pk(installation_id), _SK_MODEL)
        return Model.model_validate(item) if item else None

    def get_deployment(self, installation_id: str, deployment_id: str) -> Deployment | None:
        item = self._get(model_pk(installation_id), f"DEPLOYMENT#{deployment_id}")
        return Deployment.model_validate(item) if item else None

    def get_artifact_set(
        self, installation_id: str, version: str, profile: str
    ) -> ArtifactSet | None:
        item = self._get(model_pk(installation_id), f"ARTSET#{version}#{profile}")
        return ArtifactSet.model_validate(item) if item else None

    # -- ArtifactReplica ----------------------------------------
    #
    # Only the home location worker writes replicas. A replica's write is conditional on the
    # status it read, so two workers never both start a replicator run for it.

    def get_replica(
        self, installation_id: str, version: str, profile: str, location_id: str
    ) -> ArtifactReplica | None:
        item = self._get(model_pk(installation_id), f"REPLICA#{version}#{profile}#{location_id}")
        return ArtifactReplica.model_validate(item) if item else None

    def put_replica(
        self, replica: ArtifactReplica, *, expected_status: ArtifactReplicaStatus | None
    ) -> ArtifactReplica:
        """Write ``replica`` if the stored one is in ``expected_status`` (``None``: absent)."""
        if expected_status is None:
            cond = {"ConditionExpression": "attribute_not_exists(PK)"}
        else:
            cond = {
                "ConditionExpression": "#s = :s",
                "ExpressionAttributeNames": {"#s": "status"},
                "ExpressionAttributeValues": _values({":s": expected_status.value}),
            }
        try:
            self.client.put_item(
                TableName=self._table_name, Item=_marshal(to_item(replica)), **cond
            )
        except ClientError as exc:
            if not _is(exc, "ConditionalCheckFailedException"):
                raise
            raise StateError(
                ErrorCode.STATE_CONFLICT,
                f"replica {replica.location_id} moved from {expected_status}",
            ) from exc
        return replica

    def replicas_at(self, location_id: str) -> list[ArtifactReplica]:
        # The location index projects only some attributes: read each item in full.
        out = []
        for row in self.at_location(location_id, ItemKind.ARTIFACT_REPLICA):
            item = self._get(row["PK"], row["SK"])
            if item is not None:
                out.append(ArtifactReplica.model_validate(item))
        return out

    # -- ArtifactSet build receipts -----------------------
    #
    # Only the trusted build workflow (resolver and finalizer) calls these. Every write is
    # conditional: a receipt never replaces a different one (a digest moved under a
    # content-addressed name is a mismatch, not an update), and a ``removing``/``removed``
    # ArtifactSet is never resurrected by a late build.

    _BUILDABLE = (ArtifactSetStatus.QUEUED, ArtifactSetStatus.BUILDING, ArtifactSetStatus.STAGING)

    def _artset_key(self, installation_id: str, version: str, profile: str) -> dict[str, Any]:
        return self._key(model_pk(installation_id), f"ARTSET#{version}#{profile}")

    def _artset_update(
        self,
        installation_id: str,
        version: str,
        profile: str,
        *,
        sets: list[str],
        removes: list[str] | None = None,
        names: Mapping[str, str],
        values: Mapping[str, Any],
        condition: str,
    ) -> ArtifactSet:
        expression = "SET " + ", ".join(sets)
        if removes:
            expression += " REMOVE " + ", ".join(removes)
        out = self.client.update_item(
            TableName=self._table_name,
            Key=self._artset_key(installation_id, version, profile),
            UpdateExpression=expression,
            ConditionExpression=condition,
            ExpressionAttributeNames={"#s": "status", **names},
            ExpressionAttributeValues=_values(values),
            ReturnValues="ALL_NEW",
        )
        return ArtifactSet.model_validate(_unmarshal(out["Attributes"]))

    @staticmethod
    def _status_values(prefix: str, statuses: Collection[ArtifactSetStatus]) -> dict[str, str]:
        return {f":{prefix}{i}": s.value for i, s in enumerate(statuses)}

    def set_artifact_set_status(
        self,
        installation_id: str,
        version: str,
        profile: str,
        *,
        expected: Collection[ArtifactSetStatus],
        to: ArtifactSetStatus,
        now: datetime,
        deadline_at: datetime | None = None,
        error_code: str | None = None,
        status_reason: str | None = None,
        image_statuses: Mapping[str, ImageBuildStatus] | None = None,
        require_ready_images: Collection[str] = (),
        require_bundle: bool = False,
    ) -> ArtifactSet:
        """A conditional ArtifactSet transition; ``deadline_at`` is set or cleared.

        ``require_ready_images`` and ``require_bundle`` make ``ready`` conditional on the
        stored receipts themselves, not on what the caller believes it wrote.
        """
        if to == ArtifactSetStatus.FAILED and not error_code:
            raise ValueError("failed needs an error_code")
        values: dict[str, Any] = {
            ":to": to.value,
            ":sk": f"{ItemKind.ARTIFACT_SET.value}#{to.value}",
            ":now": format_instant(now),
            **self._status_values("e", expected),
        }
        names: dict[str, str] = {}
        sets = ["#s = :to", "status_key = :sk", "updated_at = :now"]
        removes: list[str] = []
        for attr, value, placeholder in (
            ("deadline_at", format_instant(deadline_at) if deadline_at else None, ":dl"),
            ("error_code", error_code, ":ec"),
            ("status_reason", status_reason, ":sr"),
        ):
            if value is None:
                removes.append(attr)
            else:
                sets.append(f"{attr} = {placeholder}")
                values[placeholder] = value
        for i, (key, status) in enumerate(sorted((image_statuses or {}).items())):
            names[f"#i{i}"] = key
            names["#st"] = "status"
            sets.append(f"images.#i{i}.#st = :is{i}")
            values[f":is{i}"] = status.value
        conditions = [
            "attribute_exists(PK)",
            f"#s IN ({', '.join(f':e{i}' for i in range(len(expected)))})",
        ]
        for i, key in enumerate(sorted(require_ready_images)):
            names[f"#r{i}"] = key
            names["#st"] = "status"
            conditions.append(f"images.#r{i}.#st = :ready")
            values[":ready"] = ImageBuildStatus.READY.value
        if require_bundle:
            conditions.append("bundle.bundle_digest <> :empty")
            values[":empty"] = ""
        try:
            return self._artset_update(
                installation_id,
                version,
                profile,
                sets=sets,
                removes=removes,
                names=names,
                values=values,
                condition=" AND ".join(conditions),
            )
        except ClientError as exc:
            if _is(exc, "ConditionalCheckFailedException"):
                current = self.get_artifact_set(installation_id, version, profile)
                raise StateError(
                    ErrorCode.NOT_FOUND if current is None else ErrorCode.STATE_CONFLICT,
                    f"ArtifactSet {version}/{profile} is "
                    + (current.status.value if current else "missing")
                    + f"; cannot become {to.value}",
                ) from exc
            raise

    def record_image_receipt(
        self,
        installation_id: str,
        version: str,
        profile: str,
        image_key: str,
        image: ImageBuild,
        *,
        now: datetime,
    ) -> ArtifactSet:
        """Write ``images[image_key]``; refuse to replace a ready receipt's digest."""
        if image.status != ImageBuildStatus.READY or not image.image_digest:
            raise ValueError("only a ready image with a digest is recorded as a receipt")
        values = {
            ":img": image.model_dump(mode="json"),
            ":d": image.image_digest,
            ":ready": ImageBuildStatus.READY.value,
            ":now": format_instant(now),
            **self._status_values("e", self._BUILDABLE),
        }
        condition = (
            "attribute_exists(PK) AND #s IN (:e0, :e1, :e2) AND "
            "(attribute_not_exists(images.#k) OR images.#k.#st <> :ready "
            "OR images.#k.image_digest = :d)"
        )
        try:
            return self._artset_update(
                installation_id,
                version,
                profile,
                sets=["images.#k = :img", "updated_at = :now"],
                names={"#k": image_key, "#st": "status"},
                values=values,
                condition=condition,
            )
        except ClientError as exc:
            if not _is(exc, "ConditionalCheckFailedException"):
                raise
            current = self.get_artifact_set(installation_id, version, profile)
            held = current.images.get(image_key) if current else None
            if held is not None and held.image_digest and held.image_digest != image.image_digest:
                raise StateError(
                    ErrorCode.IMAGE_DIGEST_MISMATCH,
                    f"{image_key} already has receipt {held.image_digest}, "
                    f"not {image.image_digest}",
                ) from exc
            raise StateError(
                ErrorCode.NOT_FOUND if current is None else ErrorCode.STATE_CONFLICT,
                f"ArtifactSet {version}/{profile} is "
                + (current.status.value if current else "missing"),
            ) from exc

    def record_bundle_receipt(
        self,
        installation_id: str,
        version: str,
        profile: str,
        bundle: ArtifactBundle,
        *,
        now: datetime,
    ) -> ArtifactSet:
        """Write the finalized bundle; refuse to replace a different digest."""
        if not bundle.bundle_digest or not bundle.files:
            raise ValueError("a bundle receipt names its digest and every file")
        values = {
            ":b": bundle.model_dump(mode="json"),
            ":d": bundle.bundle_digest,
            ":empty": "",
            ":now": format_instant(now),
            **self._status_values("e", self._BUILDABLE),
        }
        condition = (
            "attribute_exists(PK) AND #s IN (:e0, :e1, :e2) AND "
            "(bundle.bundle_digest = :empty OR bundle.bundle_digest = :d)"
        )
        try:
            return self._artset_update(
                installation_id,
                version,
                profile,
                sets=["bundle = :b", "updated_at = :now"],
                names={},
                values=values,
                condition=condition,
            )
        except ClientError as exc:
            if not _is(exc, "ConditionalCheckFailedException"):
                raise
            current = self.get_artifact_set(installation_id, version, profile)
            held = current.bundle.bundle_digest if current else ""
            if held and held != bundle.bundle_digest:
                raise StateError(
                    ErrorCode.BUNDLE_DIGEST_MISMATCH,
                    f"ArtifactSet {version}/{profile} holds bundle {held}, "
                    f"not {bundle.bundle_digest}",
                ) from exc
            raise StateError(
                ErrorCode.NOT_FOUND if current is None else ErrorCode.STATE_CONFLICT,
                f"ArtifactSet {version}/{profile} is "
                + (current.status.value if current else "missing"),
            ) from exc

    def set_model_desired_version(
        self,
        installation_id: str,
        version: str,
        *,
        now: datetime,
        catalog: Mapping[str, Any] | None = None,
    ) -> Model:
        """``Model.desired_version`` after a successful upgrade.

        ``catalog`` replaces ``descriptor.catalog`` in the same write: the served
        commit, its trust and evidence, and the serving locations.
        """
        sets = "SET desired_version = :v, updated_at = :now, #desc.desired_version = :v"
        values: dict[str, Any] = {":v": version, ":now": format_instant(now)}
        if catalog is not None:
            sets += ", #desc.#cat = :cat"
            values[":cat"] = dict(catalog)
        out = self.client.update_item(
            TableName=self._table_name,
            Key=self._key(model_pk(installation_id), _SK_MODEL),
            # The descriptor mirrors ``desired_version``; keep the two in step so
            # the Models Service never routes to a version the Model no longer wants.
            UpdateExpression=sets,
            ConditionExpression="attribute_exists(PK) AND attribute_exists(#desc)",
            # ``descriptor`` is a DynamoDB reserved word.
            ExpressionAttributeNames={
                "#desc": "descriptor",
                **({"#cat": "catalog"} if catalog else {}),
            },
            ExpressionAttributeValues=_values(values),
            ReturnValues="ALL_NEW",
        )
        return Model.model_validate(_unmarshal(out["Attributes"]))

    def get_source(self, source_key: str) -> SourceUniqueness | None:
        item = self._get(source_pk(source_key), _SK_SOURCE)
        return SourceUniqueness.model_validate(item) if item else None

    def get_deploy_key(
        self, installation_id: str, location_id: str, profile: str, driver_id: str
    ) -> DeploymentUniqueness | None:
        item = self._get(
            deploykey_pk(installation_id, location_id, profile, driver_id), _SK_DEPLOYKEY
        )
        return DeploymentUniqueness.model_validate(item) if item else None

    def get_request(self, idempotency_key: str, operation: str) -> IdempotencyRecord | None:
        item = self._get(request_pk(idempotency_key), operation)
        return IdempotencyRecord.model_validate(item) if item else None

    # -- request idempotency -----------------------------------------------

    def requests_for(self, idempotency_key: str) -> list[IdempotencyRecord]:
        """Every ``REQUEST#<key>`` item, whatever operation recorded it (one Query)."""
        return [
            IdempotencyRecord.model_validate(item)
            for item in self._query(
                KeyConditionExpression="PK = :pk",
                ExpressionAttributeValues=_values({":pk": request_pk(idempotency_key)}),
                ConsistentRead=True,
            )
        ]

    def request_record(
        self,
        idempotency_key: str,
        operation: str,
        payload_digest: str,
        result: Mapping[str, Any],
        now: datetime,
    ) -> IdempotencyRecord:
        """The ``REQUEST#`` item a mutation stores, expiring after the client retry window."""
        return IdempotencyRecord(
            idempotency_key=idempotency_key,
            operation=operation,
            payload_digest=payload_digest,
            result=dict(result),
            created_at=now,
            ttl=epoch_seconds(now + self._request_ttl),
        )

    def record_request(self, record: IdempotencyRecord) -> IdempotencyRecord:
        """Store ``record`` once; the stored one wins a race (``IDEMPOTENCY_KEY_REUSED``
        when it holds another payload). Used by every mutation whose state change is not
        one transaction with its ``REQUEST#`` item (delete-version, uninstall, retry)."""
        try:
            self.client.put_item(
                TableName=self._table_name,
                Item=_marshal(to_item(record)),
                ConditionExpression="attribute_not_exists(PK)",
            )
        except ClientError as exc:
            if not _is(exc, "ConditionalCheckFailedException"):
                raise
            stored = self.get_request(record.idempotency_key, record.operation)
            if stored is None:  # pragma: no cover - the condition saw it
                raise
            if stored.payload_digest != record.payload_digest:
                raise StateError(
                    ErrorCode.IDEMPOTENCY_KEY_REUSED,
                    "the Idempotency-Key was used with another payload",
                ) from exc
            return stored
        return record

    def list_installation_ids(self, location_id: str = HOME_LOCATION_ID) -> list[str]:
        """Every installation with a Deployment item (tombstones included) at ``location_id``.

        An install always writes its home Deployment in the install transaction, so
        this ``location-index`` Query finds every installation without scanning.
        """
        return sorted(
            {row["installation_id"] for row in self.at_location(location_id, ItemKind.DEPLOYMENT)}
        )

    def all_installation_ids(self) -> list[str]:
        """Every installation with a Deployment item in any location (home and satellites).

        A model placed only outside home has no home Deployment, so the home query alone
        misses it (found while adding the home teardown).
        """
        ids: set[str] = set(self.list_installation_ids(HOME_LOCATION_ID))
        for row in self._query(
            KeyConditionExpression="PK = :pk",
            ExpressionAttributeValues=_values({":pk": LOCATIONS_PK}),
        ):
            ids |= set(self.list_installation_ids(str(row["location_id"])))
        return sorted(ids)

    # -- install ----------------------------------------------------

    def install(self, request: InstallRequest) -> InstallResult:
        """First install, in one transaction. Exact replay returns the original IDs."""
        replay = self._replay(request.idempotency_key, request.payload_digest)
        if replay is not None:
            return replay
        model = request.model
        self._check_install_shape(request)
        result = InstallResult(
            installation_id=model.installation_id,
            deployment_ids=tuple(d.deployment_id for d in request.deployments),
            rollout_id=request.rollout.rollout_id if request.rollout else None,
        )
        record = IdempotencyRecord(
            idempotency_key=request.idempotency_key,
            operation=PreviewOperation.INSTALL.value,
            payload_digest=request.payload_digest,
            result=result.as_record(),
            created_at=request.now,
            ttl=epoch_seconds(request.now + self._request_ttl),
        )
        tombstoned = self._replaceable_source(model.source_key)
        items: list[dict[str, Any]] = [
            self._put(record, ConditionExpression="attribute_not_exists(PK)"),
            self._source_put(model, tombstoned),
            self._put(model, ConditionExpression="attribute_not_exists(PK)"),
            self._put(request.version, ConditionExpression="attribute_not_exists(PK)"),
        ]
        items += [
            self._put(a, ConditionExpression="attribute_not_exists(PK)")
            for a in request.artifact_sets
        ]
        if request.rollout is not None:
            items.append(self._put(request.rollout, ConditionExpression="attribute_not_exists(PK)"))
        for d in request.deployments:
            items += self._deployment_puts(d)
        preview_at: int | None = None
        if request.preview_id is not None:
            preview_at = len(items)
            items.append(
                self._consume_item(
                    request.preview_id,
                    PreviewOperation.INSTALL,
                    None,
                    request.idempotency_key,
                    request.now,
                )
            )
        hub_at: int | None = None
        if request.preflight_id is not None and request.hub_package is not None:
            hub_at = len(items)
            items.append(
                self.consume_preflight_item(
                    request.preflight_id, idempotency_key=request.idempotency_key, now=request.now
                )
            )
            # The source item above is conditioned on no live owner (absent, or a removed
            # tombstone), so no installation runs the package a previous one left: replace it.
            items.append(self.hub_package_item(request.hub_package, replace=True))
        snapshot_from = len(items)
        items += self._snapshot_checks(request.preview_snapshot)
        try:
            self._transact(items)
        except ClientError as exc:
            if not _is(exc, "TransactionCanceledException"):
                raise
            if hub_at is not None:
                codes = _cancel_codes(exc)
                if len(codes) > hub_at and codes[hub_at] not in ("None", ""):
                    raise PreflightError(
                        ErrorCode.PREFLIGHT_CONSUMED,
                        f"preflight {request.preflight_id} was used or expired meanwhile",
                    ) from exc
                if len(codes) > hub_at + 1 and codes[hub_at + 1] not in ("None", ""):
                    raise StateError(
                        ErrorCode.STATE_CONFLICT,
                        "another package is already stored for this commit",
                    ) from exc
            return self._install_cancelled(exc, request, items, preview_at, snapshot_from)
        logger.info(
            "runtime model installed",
            extra={"installation_id": model.installation_id, "source_key": model.source_key},
        )
        return result

    def _check_install_shape(self, request: InstallRequest) -> None:
        model = request.model
        if request.version.installation_id != model.installation_id:
            raise ValueError("the Version belongs to another installation")
        images = {(a.version, a.profile): set(a.images) for a in request.artifact_sets}
        for a in request.artifact_sets:
            if a.installation_id != model.installation_id or a.version != request.version.version:
                raise ValueError("every ArtifactSet belongs to this installation and Version")
        for d in request.deployments:
            if d.installation_id != model.installation_id:
                raise ValueError("every Deployment belongs to this installation")
            if d.image_key not in images.get((d.desired_version, d.profile), set()):
                raise StateError(
                    ErrorCode.IMAGE_CONTRACT_MISMATCH,
                    f"ArtifactSet {d.desired_version}/{d.profile} has no image {d.image_key}",
                )

    def _replay(self, idempotency_key: str, payload_digest: str) -> InstallResult | None:
        stored = self.get_request(idempotency_key, PreviewOperation.INSTALL.value)
        if stored is None:
            return None
        if stored.payload_digest != payload_digest:
            raise StateError(
                ErrorCode.IDEMPOTENCY_KEY_REUSED,
                "the Idempotency-Key was used with another payload",
            )
        r = stored.result
        return InstallResult(
            installation_id=r["installation_id"],
            deployment_ids=tuple(r.get("deployment_ids", [])),
            rollout_id=r.get("rollout_id"),
            replayed=True,
        )

    def _replaceable_source(self, source_key: str) -> str | None:
        """The installation a source item points to when it is a fully removed tombstone.

        An active owner is a :class:`SourceConflictError` carrying it: installing an
        existing ``sourceKey`` returns that installation.
        """
        existing = self.get_source(source_key)
        if existing is None:
            return None
        owner = self.get_model(existing.installation_id)
        if owner is not None and owner.aggregate_status == ModelStatus.REMOVED:
            return existing.installation_id
        raise SourceConflictError(source_key, existing.installation_id)

    def _source_put(self, model: Model, tombstoned: str | None) -> dict[str, Any]:
        source = SourceUniqueness(
            source_key=model.source_key, installation_id=model.installation_id
        )
        if tombstoned is None:
            return self._put(source, ConditionExpression="attribute_not_exists(PK)")
        return self._put(
            source,
            ConditionExpression="installation_id = :old",
            ExpressionAttributeValues=_values({":old": tombstoned}),
        )

    def _deployment_puts(self, d: Deployment) -> list[dict[str, Any]]:
        key = deploy_key_hash(d.installation_id, d.location_id, d.profile, d.driver_id)
        uniq = DeploymentUniqueness(
            deploy_key=key,
            installation_id=d.installation_id,
            location_id=d.location_id,
            profile=d.profile,
            driver_id=d.driver_id,
            deployment_id=d.deployment_id,
        )
        return [
            self._put(d, ConditionExpression="attribute_not_exists(PK)"),
            self._put(uniq, ConditionExpression="attribute_not_exists(PK)"),
        ]

    def _snapshot_checks(
        self, snapshot: EvaluationSnapshot | None, installation_id: str | None = None
    ) -> list[dict[str, Any]]:
        """Condition checks on the record versions a preview bound.

        Location records always; the Model's Version records when ``installation_id`` is
        given (an upgrade binds the Version it upgrades from).
        """
        if snapshot is None:
            return []
        checks = []
        for key, version in sorted(snapshot.record_versions.items()):
            if key.startswith("VERSION#") and installation_id is not None:
                checks.append(
                    {
                        "ConditionCheck": {
                            "TableName": self._table_name,
                            "Key": self._key(model_pk(installation_id), key),
                            "ConditionExpression": "record_version = :v",
                            "ExpressionAttributeValues": _values({":v": version}),
                        }
                    }
                )
            if key.startswith("LOCATION#"):
                checks.append(
                    {
                        "ConditionCheck": {
                            "TableName": self._table_name,
                            "Key": self._key(key, _SK_LOCATION),
                            "ConditionExpression": "record_version = :v",
                            "ExpressionAttributeValues": _values({":v": version}),
                        }
                    }
                )
        return checks

    def _install_cancelled(
        self,
        exc: ClientError,
        request: InstallRequest,
        items: list[dict[str, Any]],
        preview_at: int | None,
        snapshot_from: int,
    ) -> InstallResult:
        """Map a cancelled install to its cause; a concurrent identical call is a replay."""
        codes = _cancel_codes(exc)
        failed = [i for i, c in enumerate(codes) if c not in ("None", "")]
        if not failed:
            raise exc
        first = failed[0]
        if first == 0:  # a concurrent call with the same key won
            replay = self._replay(request.idempotency_key, request.payload_digest)
            if replay is not None:
                return replay
        if first == 1:
            existing = self.get_source(request.model.source_key)
            raise SourceConflictError(
                request.model.source_key,
                existing.installation_id if existing else "<unknown>",
            ) from exc
        if preview_at is not None and first == preview_at:
            self._raise_preview_state(
                request.preview_id or "",
                PreviewOperation.INSTALL,
                None,
                request.idempotency_key,
                request.now,
            )
        if first >= snapshot_from:
            raise PreviewError(
                ErrorCode.PREVIEW_STALE, "a location record changed since the preview"
            ) from exc
        put = items[first].get("Put", {}).get("Item", {})
        if put.get("SK", {}).get("S") == _SK_DEPLOYKEY:
            raise StateError(
                ErrorCode.DEPLOYMENT_EXISTS, "a live Deployment already holds that slot"
            ) from exc
        raise StateError(ErrorCode.STATE_CONFLICT, f"install refused: {codes}") from exc

    # -- upgrade ---------------------------------------------

    def begin_upgrade(self, request: UpgradeRequest) -> tuple[IdempotencyRecord, bool]:
        """Start a confirmed upgrade in one transaction; ``(record, replayed)``.

        Writes ``REQUEST#``, rotates the Model's version token under the one the preview
        bound (refused while the Model is ``removing``/``removed``), puts the new Version and
        ArtifactSets that do not exist yet, creates the Rollout ``running``, consumes the
        preview and re-checks every record version it bound. An exact replay returns the
        stored record; the same key with another payload is ``IDEMPOTENCY_KEY_REUSED``.
        """
        operation = PreviewOperation.UPGRADE.value
        stored = self.get_request(request.idempotency_key, operation)
        if stored is not None:
            if stored.payload_digest != request.payload_digest:
                raise StateError(
                    ErrorCode.IDEMPOTENCY_KEY_REUSED,
                    "the Idempotency-Key was used with another payload",
                )
            return stored, True
        iid = request.installation_id
        if request.rollout.installation_id != iid:
            raise ValueError("the Rollout belongs to another installation")
        record = self.request_record(
            request.idempotency_key, operation, request.payload_digest, request.result, request.now
        )
        rotate = self._rotate_token_item(
            iid,
            request.expected_version_token,
            new_id(at=request.now),
            request.now,
            extra_values={
                ":rm": ModelStatus.REMOVING.value,
                ":gone": ModelStatus.REMOVED.value,
            },
            extra_condition=" AND aggregate_status <> :rm AND aggregate_status <> :gone",
        )
        items: list[dict[str, Any]] = [
            self._put(record, ConditionExpression="attribute_not_exists(PK)"),
            rotate,
        ]
        if request.version is not None:
            if request.version.installation_id != iid:
                raise ValueError("the Version belongs to another installation")
            items.append(self._put(request.version, ConditionExpression="attribute_not_exists(PK)"))
        for aset in request.artifact_sets:
            if aset.installation_id != iid:
                raise ValueError("every ArtifactSet belongs to this installation")
            items.append(self._put(aset, ConditionExpression="attribute_not_exists(PK)"))
        items.append(self._put(request.rollout, ConditionExpression="attribute_not_exists(PK)"))
        preview_at = len(items)
        items.append(
            self._consume_item(
                request.preview_id,
                PreviewOperation.UPGRADE,
                iid,
                request.idempotency_key,
                request.now,
            )
        )
        hub_at: int | None = None
        if request.preflight_id is not None and request.hub_package is not None:
            hub_at = len(items)
            items.append(
                self.consume_preflight_item(
                    request.preflight_id, idempotency_key=request.idempotency_key, now=request.now
                )
            )
            items.append(self.hub_package_item(request.hub_package))
        snapshot_from = len(items)
        items += self._snapshot_checks(request.preview_snapshot, iid)
        try:
            self._transact(items)
        except ClientError as exc:
            if not _is(exc, "TransactionCanceledException"):
                raise
            codes = _cancel_codes(exc)
            failed = [i for i, c in enumerate(codes) if c not in ("None", "")]
            if not failed:
                raise
            first = failed[0]
            if first == 0:  # a concurrent call with the same key won
                return self.begin_upgrade(request)
            if hub_at is not None and first == hub_at:
                raise PreflightError(
                    ErrorCode.PREFLIGHT_CONSUMED,
                    f"preflight {request.preflight_id} was used or expired meanwhile",
                ) from exc
            if hub_at is not None and first == hub_at + 1:
                raise StateError(
                    ErrorCode.STATE_CONFLICT, "another package is already stored for this commit"
                ) from exc
            if first == 1:
                raise PreviewError(
                    ErrorCode.PREVIEW_STALE,
                    f"installation {iid} changed since the preview (versionToken)",
                ) from exc
            if first == preview_at:
                self._raise_preview_state(
                    request.preview_id,
                    PreviewOperation.UPGRADE,
                    iid,
                    request.idempotency_key,
                    request.now,
                )
            if first >= snapshot_from:
                raise PreviewError(
                    ErrorCode.PREVIEW_STALE, "a record the preview bound changed"
                ) from exc
            raise StateError(ErrorCode.STATE_CONFLICT, f"upgrade refused: {codes}") from exc
        logger.info(
            "runtime model upgrade started",
            extra={"installation_id": iid, "rollout_id": request.rollout.rollout_id},
        )
        return record, False

    def restore_placement(
        self, installation_id: str, policy: PlacementPolicy, now: datetime
    ) -> None:
        """Set the Model's placement after an aborted ``placement`` Rollout.

        The version token rotates so every preview evaluated against the aborted policy is
        stale; the caller passes the next ``policyVersion``.
        """
        self.client.update_item(
            TableName=self._table_name,
            Key=self._key(model_pk(installation_id), _SK_MODEL),
            UpdateExpression="SET placement = :p, version_token = :t, updated_at = :now",
            ConditionExpression="attribute_exists(PK)",
            ExpressionAttributeValues=_values(
                {
                    ":p": policy.model_dump(mode="json"),
                    ":t": new_id(at=now),
                    ":now": format_instant(now),
                }
            ),
        )

    # -- plans ------------------------------------------

    def _plan_apply_item(
        self, installation_id: str, plan_id: str, request: PolicyChangeRequest
    ) -> dict[str, Any]:
        return {
            "Update": {
                "TableName": self._table_name,
                "Key": self._key(model_pk(installation_id), f"PLAN#{plan_id}"),
                "UpdateExpression": "SET #s = :applied, applied_by = :key, updated_at = :now",
                "ConditionExpression": "#s = :pending AND expires_at > :now",
                "ExpressionAttributeNames": {"#s": "status"},
                "ExpressionAttributeValues": _values(
                    {
                        ":applied": PlanStatus.APPLIED.value,
                        ":pending": PlanStatus.PENDING.value,
                        ":key": request.idempotency_key,
                        ":now": format_instant(request.now),
                    }
                ),
            }
        }

    def get_plan(self, installation_id: str, plan_id: str) -> Plan | None:
        item = self._get(model_pk(installation_id), f"PLAN#{plan_id}")
        return Plan.model_validate(item) if item else None

    def set_plan_status(
        self,
        installation_id: str,
        plan_id: str,
        *,
        expected: PlanStatus,
        to: PlanStatus,
        now: datetime,
    ) -> bool:
        """A conditional plan status change; ``False`` when the plan was not ``expected``."""
        try:
            self.client.update_item(
                TableName=self._table_name,
                Key=self._key(model_pk(installation_id), f"PLAN#{plan_id}"),
                UpdateExpression="SET #s = :to, updated_at = :now",
                ConditionExpression="#s = :from",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues=_values(
                    {":to": to.value, ":from": expected.value, ":now": format_instant(now)}
                ),
            )
        except ClientError as exc:
            if _is(exc, "ConditionalCheckFailedException"):
                return False
            raise
        return True

    # -- manual failover ---------------------------------

    def apply_failover(self, request: PolicyChangeRequest) -> tuple[IdempotencyRecord, bool]:
        """Swap the active member in one transaction (see :meth:`apply_policy_change`)."""
        return self.apply_policy_change(request)

    def apply_policy_change(self, request: PolicyChangeRequest) -> tuple[IdempotencyRecord, bool]:
        """Apply a confirmed placement change in one transaction; ``(record, replayed)``.

        Writes ``REQUEST#``, rotates the version token and sets the placement, sets each
        named Deployment's role and priority, creates the new Deployments (with their
        ``DEPLOYKEY``) and Rollout, consumes the preview and re-checks the records it bound.
        """
        operation = request.request_operation or request.operation.value
        stored = self.get_request(request.idempotency_key, operation)
        if stored is not None:
            if stored.payload_digest != request.payload_digest:
                raise StateError(
                    ErrorCode.IDEMPOTENCY_KEY_REUSED,
                    "the Idempotency-Key was used with another payload",
                )
            return stored, True
        iid = request.installation_id
        record = self.request_record(
            request.idempotency_key, operation, request.payload_digest, request.result, request.now
        )
        rotate = self._rotate_token_item(
            iid,
            request.expected_version_token,
            new_id(at=request.now),
            request.now,
            extra_set=", placement = :p"
            + (", #desc.#cat.#locs = :cl" if request.catalog_locations is not None else ""),
            extra_names={"#desc": "descriptor", "#cat": "catalog", "#locs": "locations"}
            if request.catalog_locations is not None
            else None,
            extra_values={
                ":p": request.placement.model_dump(mode="json"),
                **(
                    {":cl": sorted(set(request.catalog_locations))}
                    if request.catalog_locations is not None
                    else {}
                ),
                ":rm": ModelStatus.REMOVING.value,
                ":gone": ModelStatus.REMOVED.value,
            },
            extra_condition=" AND aggregate_status <> :rm AND aggregate_status <> :gone",
        )
        items: list[dict[str, Any]] = [
            self._put(record, ConditionExpression="attribute_not_exists(PK)"),
            rotate,
        ]
        for deployment_id, (role, priority) in sorted(request.roles.items()):
            items.append(
                {
                    "Update": {
                        "TableName": self._table_name,
                        "Key": self._key(model_pk(iid), f"DEPLOYMENT#{deployment_id}"),
                        "UpdateExpression": "SET #r = :r, priority = :pr, updated_at = :now",
                        "ConditionExpression": "attribute_exists(PK)",
                        "ExpressionAttributeNames": {"#r": "role"},
                        "ExpressionAttributeValues": _values(
                            {":r": role, ":pr": priority, ":now": format_instant(request.now)}
                        ),
                    }
                }
            )
        new_from = len(items)
        for d in request.deployments:
            if d.installation_id != iid:
                raise ValueError("every new Deployment belongs to this installation")
            items += self._deployment_puts(d)
        new_to = len(items)
        if request.rollout is not None:
            items.append(self._put(request.rollout, ConditionExpression="attribute_not_exists(PK)"))
        preview_at = len(items)
        if request.plan_id is not None:
            items.append(self._plan_apply_item(iid, request.plan_id, request))
        else:
            items.append(
                self._consume_item(
                    request.preview_id,
                    request.operation,
                    iid,
                    request.idempotency_key,
                    request.now,
                )
            )
        snapshot_from = len(items)
        items += self._snapshot_checks(request.preview_snapshot, iid)
        try:
            self._transact(items)
        except ClientError as exc:
            if not _is(exc, "TransactionCanceledException"):
                raise
            codes = _cancel_codes(exc)
            failed = [i for i, c in enumerate(codes) if c not in ("None", "")]
            if not failed:
                raise
            first = failed[0]
            if first == 0:
                return self.apply_failover(request)
            if first == 1:
                raise PreviewError(
                    ErrorCode.PREVIEW_STALE,
                    f"installation {iid} changed since the preview (versionToken)",
                ) from exc
            if new_from <= first < new_to:
                raise StateError(
                    ErrorCode.DEPLOYMENT_EXISTS,
                    "a live Deployment already holds this (installation, location, profile, driver)",
                ) from exc
            if request.plan_id is not None and (first == 1 or first >= snapshot_from):
                raise PlanStaleError(
                    ErrorCode.PLAN_STALE, f"plan {request.plan_id}: a record it evaluated changed"
                ) from exc
            if request.plan_id is not None and first == preview_at:
                raise StateError(
                    ErrorCode.STATE_CONFLICT, f"plan {request.plan_id} is no longer pending"
                ) from exc
            if first == preview_at:
                self._raise_preview_state(
                    request.preview_id,
                    request.operation,
                    iid,
                    request.idempotency_key,
                    request.now,
                )
            if first >= snapshot_from:
                raise PreviewError(
                    ErrorCode.PREVIEW_STALE, "a record the preview bound changed"
                ) from exc
            raise StateError(ErrorCode.STATE_CONFLICT, f"{operation} refused: {codes}") from exc
        logger.info(
            "runtime model placement changed",
            extra={"installation_id": iid, "operation": operation},
        )
        return record, False

    # -- add-deployment (data layer; the route arrives in 8.6) --------------

    def add_deployment(
        self,
        deployment: Deployment,
        *,
        expected_version_token: str,
        now: datetime,
        image_build: ImageBuild | None = None,
    ) -> str:
        """Create a Deployment and its ``DEPLOYKEY`` under the Model's version token.

        ``image_build`` adds the Deployment's image key to its ArtifactSet when it is not
        there yet (an image build is added only when a confirmed Deployment needs it).
        Returns the rotated version token.
        """
        new_token = new_id(at=now)
        items: list[dict[str, Any]] = [
            self._rotate_token_item(
                deployment.installation_id, expected_version_token, new_token, now
            ),
            *self._deployment_puts(deployment),
        ]
        if image_build is not None:
            items.append(
                {
                    "Update": {
                        "TableName": self._table_name,
                        "Key": self._key(
                            model_pk(deployment.installation_id),
                            f"ARTSET#{deployment.desired_version}#{deployment.profile}",
                        ),
                        "UpdateExpression": "SET images.#k = if_not_exists(images.#k, :b), updated_at = :now",
                        "ConditionExpression": "attribute_exists(PK)",
                        "ExpressionAttributeNames": {"#k": deployment.image_key},
                        "ExpressionAttributeValues": _values(
                            {
                                ":b": image_build.model_dump(mode="json"),
                                ":now": format_instant(now),
                            }
                        ),
                    }
                }
            )
        try:
            self._transact(items)
        except ClientError as exc:
            if not _is(exc, "TransactionCanceledException"):
                raise
            codes = _cancel_codes(exc)
            if codes and codes[0] == "ConditionalCheckFailed":
                raise StateError(ErrorCode.VERSION_TOKEN_STALE, "the Model changed") from exc
            if len(codes) > 2 and codes[2] == "ConditionalCheckFailed":
                raise StateError(
                    ErrorCode.DEPLOYMENT_EXISTS,
                    "a live Deployment already holds this (installation, location, profile, driver)",
                ) from exc
            raise StateError(ErrorCode.NOT_FOUND, f"add-deployment refused: {codes}") from exc
        return new_token

    def _rotate_token_item(
        self,
        installation_id: str,
        expected: str,
        new: str,
        now: datetime,
        *,
        extra_set: str = "",
        extra_values: Mapping[str, Any] | None = None,
        extra_condition: str = "",
        extra_names: Mapping[str, str] | None = None,
    ) -> dict[str, Any]:
        """Check and rotate the Model's version token in a transaction."""
        values = {":t": expected, ":n": new, ":now": format_instant(now), **(extra_values or {})}
        update: dict[str, Any] = {
            "TableName": self._table_name,
            "Key": self._key(model_pk(installation_id), _SK_MODEL),
            "UpdateExpression": "SET version_token = :n, updated_at = :now" + extra_set,
            "ConditionExpression": "version_token = :t" + extra_condition,
            "ExpressionAttributeValues": _values(values),
        }
        if extra_names:
            update["ExpressionAttributeNames"] = dict(extra_names)
        return {"Update": update}

    # -- Deployment transitions and the removal's final transaction --------------

    def transition_deployment(
        self,
        installation_id: str,
        deployment_id: str,
        *,
        expected: Collection[DeploymentStatus],
        to: DeploymentStatus,
        now: datetime,
        deadline_at: datetime | None = None,
        error_code: str | None = None,
        status_reason: str | None = None,
        set_fields: Mapping[str, Any] | None = None,
    ) -> Deployment:
        """A conditional status change; ``deadline_at`` is set or cleared with it."""
        if to in (DeploymentStatus.REMOVED,):
            raise ValueError("a Deployment becomes removed only through finalize_removal")
        if to == DeploymentStatus.FAILED and not error_code:
            raise ValueError("failed needs an error_code")
        unknown = set(set_fields or {}) - _SETTABLE_DEPLOYMENT_FIELDS
        if unknown:
            raise ValueError(f"cannot set {sorted(unknown)} through a transition")
        return self._update_deployment(
            installation_id,
            deployment_id,
            expected=expected,
            to=to,
            now=now,
            deadline_at=deadline_at,
            error_code=error_code,
            status_reason=status_reason,
            set_fields=set_fields,
        )

    def _deployment_update(
        self,
        installation_id: str,
        deployment_id: str,
        *,
        expected: Collection[DeploymentStatus],
        to: DeploymentStatus,
        now: datetime,
        deadline_at: datetime | None = None,
        error_code: str | None = None,
        status_reason: str | None = None,
        set_fields: Mapping[str, Any] | None = None,
    ) -> dict[str, Any]:
        sets = ["#s = :to", "status_key = :sk", "updated_at = :now"]
        if to not in expected:
            sets.append("status_since = :now")  # a real change, not a same-status write
        removes = []
        names = {"#s": "status"}
        values: dict[str, Any] = {
            ":to": to.value,
            ":sk": f"{ItemKind.DEPLOYMENT.value}#{to.value}",
            ":now": format_instant(now),
        }
        for attr, value, placeholder in (
            ("deadline_at", format_instant(deadline_at) if deadline_at else None, ":dl"),
            ("error_code", error_code, ":ec"),
            ("status_reason", status_reason, ":sr"),
        ):
            if value is None:
                removes.append(attr)
            else:
                sets.append(f"{attr} = {placeholder}")
                values[placeholder] = value
        fields = dict(set_fields or {})
        names_set = fields.get("physical_names")
        serving = (
            (names_set.get("endpointName") or names_set.get("functionName"))
            if isinstance(names_set, Mapping)
            else None
        )
        if serving:
            # endpoint-index keys on the top-level endpoint_name (to_item derives it at
            # create): the SageMaker endpoint or the lambda-container function. Physical
            # names are written later, by an update, so derive it here too: otherwise
            # endpoint state events never find their Deployment (found live in release
            # testing) and the orphan report lists every function.
            fields["endpoint_name"] = serving
        for i, (attr, value) in enumerate(sorted(fields.items())):
            names[f"#f{i}"] = attr
            sets.append(f"#f{i} = :f{i}")
            if isinstance(value, BaseModel):
                value = value.model_dump(mode="json")
            elif isinstance(value, datetime):
                value = format_instant(value)
            values[f":f{i}"] = value
        expected_names = []
        for i, status in enumerate(expected):
            values[f":e{i}"] = status.value
            expected_names.append(f":e{i}")
        expression = "SET " + ", ".join(sets) + (" REMOVE " + ", ".join(removes) if removes else "")
        return {
            "TableName": self._table_name,
            "Key": self._key(model_pk(installation_id), f"DEPLOYMENT#{deployment_id}"),
            "UpdateExpression": expression,
            "ConditionExpression": f"attribute_exists(PK) AND #s IN ({', '.join(expected_names)})",
            "ExpressionAttributeNames": names,
            "ExpressionAttributeValues": _values(values),
        }

    def _update_deployment(self, installation_id: str, deployment_id: str, **kw: Any) -> Deployment:
        update = self._deployment_update(installation_id, deployment_id, **kw)
        try:
            out = self.client.update_item(**update, ReturnValues="ALL_NEW")
        except ClientError as exc:
            if _is(exc, "ConditionalCheckFailedException"):
                current = self.get_deployment(installation_id, deployment_id)
                raise StateError(
                    ErrorCode.NOT_FOUND if current is None else ErrorCode.STATE_CONFLICT,
                    f"Deployment {deployment_id} is "
                    + (current.status.value if current else "missing"),
                ) from exc
            raise
        return Deployment.model_validate(_unmarshal(out["Attributes"]))

    def finalize_removal(
        self,
        installation_id: str,
        deployment_id: str,
        *,
        outcome: RemovalOutcome,
        now: datetime,
        removed_by: str | None = None,
        retry_after: timedelta = CLEANUP_RETRY_FIRST,
    ) -> RemovalResult:
        """The removal's final transaction for one Deployment.

        * ``verified``: the ``removed`` tombstone (keeping ``physical_names`` and
          ``registry_refs``) and the ``DEPLOYKEY`` delete, conditional on it still
          holding this ``deploymentId``. A key held by another Deployment is never
          touched (a condition check proves it is not ours).
        * ``unverified``: ``cleanup_pending`` with ``CLEANUP_UNVERIFIED``, retried after
          ``retry_after`` (1 h first, then every 6 h); ``DEPLOYKEY`` kept so nothing
          is created on top of a partial deletion.
        * ``deadline_cleanup``: ``failed`` with ``ROLLOUT_DEADLINE_EXCEEDED``; keeps
          ``DEPLOYKEY`` and the ``deploymentId`` for retry or a later removal.
        """
        current = self.get_deployment(installation_id, deployment_id)
        if current is None:
            raise StateError(ErrorCode.NOT_FOUND, f"no Deployment {deployment_id}")
        if outcome == RemovalOutcome.UNVERIFIED:
            d = self._update_deployment(
                installation_id,
                deployment_id,
                expected=(*_REMOVABLE, *_DEADLINE_CLEANABLE),
                to=DeploymentStatus.CLEANUP_PENDING,
                now=now,
                deadline_at=now + retry_after,
                error_code=ErrorCode.CLEANUP_UNVERIFIED.value,
                status_reason="resource deletion failed or could not be verified",
            )
            return RemovalResult(d, released_deploy_key=False)
        if outcome == RemovalOutcome.DEADLINE_CLEANUP:
            d = self._update_deployment(
                installation_id,
                deployment_id,
                expected=_DEADLINE_CLEANABLE,
                to=DeploymentStatus.FAILED,
                now=now,
                error_code=ErrorCode.ROLLOUT_DEADLINE_EXCEEDED.value,
                status_reason="cleaned up after the rollout deadline; kept for retry",
            )
            return RemovalResult(d, released_deploy_key=False)
        return self._tombstone(current, now=now, removed_by=removed_by)

    def _tombstone(
        self,
        current: Deployment,
        *,
        now: datetime,
        removed_by: str | None,
        expected: Collection[DeploymentStatus] = _REMOVABLE,
    ) -> RemovalResult:
        key_pk = deploykey_pk(
            current.installation_id, current.location_id, current.profile, current.driver_id
        )
        for _attempt in range(2):
            held = self._get(key_pk, _SK_DEPLOYKEY)
            ours = held is not None and held.get("deployment_id") == current.deployment_id
            tombstone: dict[str, Any] = {"removed_at": format_instant(now)}
            if removed_by:
                tombstone["removed_by"] = removed_by
            update = self._deployment_update(
                current.installation_id,
                current.deployment_id,
                expected=expected,
                to=DeploymentStatus.REMOVED,
                now=now,
                set_fields=tombstone,
            )
            uniq: dict[str, Any] = {
                "TableName": self._table_name,
                "Key": self._key(key_pk, _SK_DEPLOYKEY),
                "ExpressionAttributeValues": _values({":id": current.deployment_id}),
            }
            if ours:
                uniq["ConditionExpression"] = "deployment_id = :id"
                second = {"Delete": uniq}
            else:
                uniq["ConditionExpression"] = "attribute_not_exists(PK) OR deployment_id <> :id"
                second = {"ConditionCheck": uniq}
            try:
                self._transact([{"Update": update}, second])
            except ClientError as exc:
                if not _is(exc, "TransactionCanceledException"):
                    raise
                codes = _cancel_codes(exc)
                if codes and codes[0] == "ConditionalCheckFailed":
                    now_d = self.get_deployment(current.installation_id, current.deployment_id)
                    raise StateError(
                        ErrorCode.STATE_CONFLICT,
                        f"Deployment {current.deployment_id} is "
                        + (now_d.status.value if now_d else "missing"),
                    ) from exc
                continue  # the DEPLOYKEY moved under us: re-read and decide again
            stored = self.get_deployment(current.installation_id, current.deployment_id)
            if stored is None:  # pragma: no cover - the update above wrote it
                raise StateError(ErrorCode.NOT_FOUND, current.deployment_id)
            return RemovalResult(stored, released_deploy_key=ours)
        raise StateError(ErrorCode.DEPLOYKEY_NOT_HELD, "the DEPLOYKEY kept changing; retry")

    def reconcile_abandoned(
        self, installation_id: str, deployment_id: str, *, now: datetime, removed_by: str
    ) -> RemovalResult:
        """An audited manual reconciliation: ``cleanup_abandoned`` → ``removed``.

        Only after every existence probe found nothing; it releases ``DEPLOYKEY`` like a
        verified removal, which unblocks a re-add and the location's decommission.
        """
        current = self.get_deployment(installation_id, deployment_id)
        if current is None or current.status != DeploymentStatus.CLEANUP_ABANDONED:
            raise StateError(
                ErrorCode.STATE_CONFLICT,
                f"Deployment {deployment_id} is {current.status.value if current else 'missing'}",
            )
        return self._tombstone(
            current,
            now=now,
            removed_by=removed_by,
            expected=(DeploymentStatus.CLEANUP_ABANDONED,),
        )

    def abandon_cleanup(
        self, installation_id: str, deployment_id: str, *, now: datetime, reason: str
    ) -> Deployment:
        """Break-glass ``cleanup_abandoned``: keeps DEPLOYKEY and the source item."""
        return self._update_deployment(
            installation_id,
            deployment_id,
            expected=(DeploymentStatus.CLEANUP_PENDING,),
            to=DeploymentStatus.CLEANUP_ABANDONED,
            now=now,
            error_code=ErrorCode.CLEANUP_ABANDONED.value,
            status_reason=reason,
        )

    # -- delete-version ------------------------------------------

    def begin_delete_version(self, installation_id: str, version: str, *, now: datetime) -> str:
        """``available`` → ``removing``, refused with ``VERSION_IN_USE``.

        Blocks while any non-removed Deployment has the version as current or desired, or
        an open Rollout can return to it. The transaction re-checks each live Deployment
        and rotates the Model's version token, so a concurrent add or upgrade (which also
        checks and rotates it) cannot slip past. Returns the new version token.
        """
        part = self.read_model(installation_id)
        if part.model is None:
            raise StateError(ErrorCode.NOT_FOUND, f"no installation {installation_id}")
        live = [d for d in part.deployments if d.is_live]
        users = [d.deployment_id for d in live if version in (d.current_version, d.desired_version)]
        rollouts = [
            r.rollout_id
            for r in part.rollouts
            if r.is_open and version in (r.from_version, r.to_version)
        ]
        if users or rollouts:
            raise StateError(
                ErrorCode.VERSION_IN_USE,
                f"version {version} is used by Deployments {users} and open Rollouts {rollouts}",
            )
        new_token = new_id(at=now)
        items: list[dict[str, Any]] = [
            self._rotate_token_item(installation_id, part.model.version_token, new_token, now),
            {
                "Update": {
                    "TableName": self._table_name,
                    "Key": self._key(model_pk(installation_id), f"VERSION#{version}"),
                    "UpdateExpression": "SET #s = :to, status_key = :sk, updated_at = :now "
                    "ADD record_version :one",
                    "ConditionExpression": "#s = :from",
                    "ExpressionAttributeNames": {"#s": "status"},
                    "ExpressionAttributeValues": _values(
                        {
                            ":to": VersionStatus.REMOVING.value,
                            ":from": VersionStatus.AVAILABLE.value,
                            ":sk": f"{ItemKind.VERSION.value}#{VersionStatus.REMOVING.value}",
                            ":now": format_instant(now),
                            ":one": 1,
                        }
                    ),
                }
            },
        ]
        for d in live:
            items.append(
                {
                    "ConditionCheck": {
                        "TableName": self._table_name,
                        "Key": self._key(
                            model_pk(installation_id), f"DEPLOYMENT#{d.deployment_id}"
                        ),
                        "ConditionExpression": "#s = :removed OR "
                        "((attribute_not_exists(current_version) OR current_version <> :v) "
                        "AND desired_version <> :v)",
                        "ExpressionAttributeNames": {"#s": "status"},
                        "ExpressionAttributeValues": _values(
                            {":v": version, ":removed": DeploymentStatus.REMOVED.value}
                        ),
                    }
                }
            )
        try:
            self._transact(items)
        except ClientError as exc:
            if not _is(exc, "TransactionCanceledException"):
                raise
            codes = _cancel_codes(exc)
            if codes and codes[0] == "ConditionalCheckFailed":
                raise StateError(ErrorCode.VERSION_TOKEN_STALE, "the Model changed") from exc
            if len(codes) > 1 and codes[1] == "ConditionalCheckFailed":
                raise StateError(
                    ErrorCode.NOT_FOUND, f"version {version} is not available"
                ) from exc
            raise StateError(ErrorCode.VERSION_IN_USE, f"version {version} is in use") from exc
        return new_token

    def mark_version_removed(self, installation_id: str, version: str, *, now: datetime) -> None:
        """``removing`` → ``removed`` once its replicas and artifact sets are gone."""
        self._set_version_status(
            installation_id, version, VersionStatus.REMOVING, VersionStatus.REMOVED, now
        )

    def _set_version_status(
        self,
        installation_id: str,
        version: str,
        frm: VersionStatus,
        to: VersionStatus,
        now: datetime,
    ) -> None:
        try:
            self.client.update_item(
                TableName=self._table_name,
                Key=self._key(model_pk(installation_id), f"VERSION#{version}"),
                UpdateExpression="SET #s = :to, status_key = :sk, updated_at = :now ADD record_version :one",
                ConditionExpression="#s = :from",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues=_values(
                    {
                        ":to": to.value,
                        ":from": frm.value,
                        ":sk": f"{ItemKind.VERSION.value}#{to.value}",
                        ":now": format_instant(now),
                        ":one": 1,
                    }
                ),
            )
        except ClientError as exc:
            if _is(exc, "ConditionalCheckFailedException"):
                raise StateError(ErrorCode.NOT_FOUND, f"version {version} is not {frm}") from exc
            raise

    # -- uninstall -------------------------------------------------------

    def begin_uninstall(
        self, installation_id: str, *, expected_version_token: str, now: datetime
    ) -> str:
        """Set the Model ``removing`` under its version token; returns the new token."""
        new_token = new_id(at=now)
        item = self._rotate_token_item(
            installation_id,
            expected_version_token,
            new_token,
            now,
            extra_set=", aggregate_status = :rm, #s = :rm, status_key = :sk",
            extra_values={
                ":rm": ModelStatus.REMOVING.value,
                ":sk": f"{ItemKind.MODEL.value}#{ModelStatus.REMOVING.value}",
                ":gone": ModelStatus.REMOVED.value,
            },
            extra_condition=" AND aggregate_status <> :gone",
        )["Update"]
        item["ExpressionAttributeNames"] = {"#s": "status"}
        try:
            self.client.update_item(**item)
        except ClientError as exc:
            if _is(exc, "ConditionalCheckFailedException"):
                raise StateError(ErrorCode.VERSION_TOKEN_STALE, "the Model changed") from exc
            raise
        return new_token

    def finalize_uninstall(self, installation_id: str, *, now: datetime) -> Model:
        """``removing`` → ``removed`` once every Deployment and Version is removed.

        A ``cleanup_pending`` or ``cleanup_abandoned`` Deployment (or any still live) keeps
        the uninstall in ``removing`` (``UNINSTALL_BLOCKED``), and with it the source
        uniqueness item. The final transaction re-checks every Deployment tombstone and
        deletes ``SOURCE#`` only while it points to this installation.
        """
        part = self.read_model(installation_id)
        model = part.model
        if model is None:
            raise StateError(ErrorCode.NOT_FOUND, f"no installation {installation_id}")
        if model.aggregate_status != ModelStatus.REMOVING:
            raise StateError(ErrorCode.UNINSTALL_BLOCKED, "uninstall has not begun")
        pending = sorted(d.deployment_id for d in part.deployments if d.is_live)
        versions = sorted(v.version for v in part.versions if v.status != VersionStatus.REMOVED)
        if pending or versions:
            raise StateError(
                ErrorCode.UNINSTALL_BLOCKED,
                f"waiting for Deployments {pending} and Versions {versions}",
            )
        new_token = new_id(at=now)
        rotate = self._rotate_token_item(
            installation_id,
            model.version_token,
            new_token,
            now,
            extra_set=", aggregate_status = :gone, #s = :gone, status_key = :sk",
            extra_values={
                ":gone": ModelStatus.REMOVED.value,
                ":rm": ModelStatus.REMOVING.value,
                ":sk": f"{ItemKind.MODEL.value}#{ModelStatus.REMOVED.value}",
            },
            extra_condition=" AND aggregate_status = :rm",
        )
        rotate["Update"]["ExpressionAttributeNames"] = {"#s": "status"}
        items: list[dict[str, Any]] = [rotate]
        for d in part.deployments:
            items.append(
                {
                    "ConditionCheck": {
                        "TableName": self._table_name,
                        "Key": self._key(
                            model_pk(installation_id), f"DEPLOYMENT#{d.deployment_id}"
                        ),
                        "ConditionExpression": "#s = :removed",
                        "ExpressionAttributeNames": {"#s": "status"},
                        "ExpressionAttributeValues": _values(
                            {":removed": DeploymentStatus.REMOVED.value}
                        ),
                    }
                }
            )
        source = self.get_source(model.source_key)
        if source is not None and source.installation_id == installation_id:
            items.append(
                {
                    "Delete": {
                        "TableName": self._table_name,
                        "Key": self._key(source_pk(model.source_key), _SK_SOURCE),
                        "ConditionExpression": "installation_id = :id",
                        "ExpressionAttributeValues": _values({":id": installation_id}),
                    }
                }
            )
        try:
            self._transact(items)
        except ClientError as exc:
            if not _is(exc, "TransactionCanceledException"):
                raise
            raise StateError(
                ErrorCode.UNINSTALL_BLOCKED, f"uninstall finalization refused: {_cancel_codes(exc)}"
            ) from exc
        final = self.get_model(installation_id)
        if final is None:  # pragma: no cover - the update above wrote it
            raise StateError(ErrorCode.NOT_FOUND, installation_id)
        return final

    def refresh_aggregate_status(self, installation_id: str, *, now: datetime) -> ModelStatus:
        """Recompute and store the derived ``aggregate_status``."""
        part = self.read_model(installation_id)
        if part.model is None:
            raise StateError(ErrorCode.NOT_FOUND, f"no installation {installation_id}")
        status = derive_model_status(
            model_status=part.model.aggregate_status,
            min_ready=part.model.placement.min_ready,
            deployments=part.deployments,
            rollouts=part.rollouts,
        )
        if status == part.model.aggregate_status:
            return status
        try:
            self.client.update_item(
                TableName=self._table_name,
                Key=self._key(model_pk(installation_id), _SK_MODEL),
                UpdateExpression="SET aggregate_status = :st, #s = :st, status_key = :sk, updated_at = :now",
                ConditionExpression="aggregate_status = :was",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues=_values(
                    {
                        ":st": status.value,
                        ":was": part.model.aggregate_status.value,
                        ":sk": f"{ItemKind.MODEL.value}#{status.value}",
                        ":now": format_instant(now),
                    }
                ),
            )
        except ClientError as exc:
            if _is(exc, "ConditionalCheckFailedException"):
                return self.refresh_aggregate_status(installation_id, now=now)
            raise
        return status

    # -- Hub preflights and the Hub import token ----------

    def put_preflight(self, preflight: Preflight) -> None:
        """Store a new ``running`` preflight; its ID is fresh, so it never overwrites."""
        self.client.put_item(
            TableName=self._table_name,
            Item=_marshal(to_item(preflight)),
            ConditionExpression="attribute_not_exists(PK)",
        )

    def get_preflight(self, preflight_id: str) -> Preflight | None:
        item = self._get(preflight_pk(preflight_id), _SK_PREFLIGHT)
        return Preflight.model_validate(item) if item else None

    def finish_preflight(
        self,
        preflight_id: str,
        *,
        run_id: str,
        status: PreflightStatus,
        result: Mapping[str, Any],
        error_code: str | None,
        message: str | None,
        now: datetime,
    ) -> Preflight:
        """``running`` → ``passed``/``refused``/``failed``, once, for this run only.

        A retried finalizer that finds the item already finished with the same outcome is
        a no-op; any other finished state is a conflict, never an overwrite.
        """
        if status not in (PreflightStatus.PASSED, PreflightStatus.REFUSED, PreflightStatus.FAILED):
            raise ValueError(f"a preflight finishes passed, refused or failed, not {status}")
        values: dict[str, Any] = {
            ":running": PreflightStatus.RUNNING.value,
            ":run": run_id,
            ":s": status.value,
            ":sk": f"{ItemKind.PREFLIGHT.value}#{status.value}",
            ":result": dict(result),
            ":now": format_instant(now),
        }
        update = "SET #s = :s, status_key = :sk, #r = :result, finished_at = :now"
        if error_code:
            update += ", error_code = :code"
            values[":code"] = error_code
        if message:
            update += ", message = :msg"
            values[":msg"] = message[:1000]
        try:
            self.client.update_item(
                TableName=self._table_name,
                Key=self._key(preflight_pk(preflight_id), _SK_PREFLIGHT),
                UpdateExpression=update,
                ConditionExpression="#s = :running AND run_id = :run",
                ExpressionAttributeNames={"#s": "status", "#r": "result"},
                ExpressionAttributeValues=_values(values),
            )
        except ClientError as exc:
            if not _is(exc, "ConditionalCheckFailedException"):
                raise
            current = self.get_preflight(preflight_id)
            if current is not None and current.run_id == run_id and current.status == status:
                return current
            raise StateError(
                ErrorCode.STATE_CONFLICT,
                f"preflight {preflight_id} is not running for run {run_id}",
            ) from exc
        stored = self.get_preflight(preflight_id)
        assert stored is not None
        return stored

    def consume_preflight_item(
        self, preflight_id: str, *, idempotency_key: str, now: datetime
    ) -> dict[str, Any]:
        """The ``TransactWriteItems`` entry that consumes a passing preflight exactly once.

        The install or upgrade transaction includes it, so the preflight is used if and
        only if the installation is created.
        """
        return {
            "Update": {
                "TableName": self._table_name,
                "Key": self._key(preflight_pk(preflight_id), _SK_PREFLIGHT),
                "UpdateExpression": "SET #s = :consumed, status_key = :sk, consumed_by = :key, "
                "consumed_at = :now",
                "ConditionExpression": "#s = :passed AND attribute_not_exists(consumed_by) "
                "AND expires_at > :now",
                "ExpressionAttributeNames": {"#s": "status"},
                "ExpressionAttributeValues": _values(
                    {
                        ":passed": PreflightStatus.PASSED.value,
                        ":consumed": PreflightStatus.CONSUMED.value,
                        ":sk": f"{ItemKind.PREFLIGHT.value}#{PreflightStatus.CONSUMED.value}",
                        ":key": idempotency_key,
                        ":now": format_instant(now),
                    }
                ),
            }
        }

    def consume_preflight(
        self,
        preflight_id: str,
        *,
        current: PreflightBinding,
        idempotency_key: str,
        now: datetime,
    ) -> PreflightUse:
        """Check, then consume a preflight on its own (callers without a transaction)."""
        use = check_preflight_use(
            self.get_preflight(preflight_id),
            preflight_id=preflight_id,
            current=current,
            idempotency_key=idempotency_key,
            now=now,
        )
        if use.replay:
            return use
        try:
            self.client.update_item(
                **self.consume_preflight_item(
                    preflight_id, idempotency_key=idempotency_key, now=now
                )["Update"]
            )
        except ClientError as exc:
            if not _is(exc, "ConditionalCheckFailedException"):
                raise
            again = check_preflight_use(
                self.get_preflight(preflight_id),
                preflight_id=preflight_id,
                current=current,
                idempotency_key=idempotency_key,
                now=now,
            )
            if again.replay:
                return again
            raise PreflightError(
                ErrorCode.PREFLIGHT_CONSUMED, f"preflight {preflight_id} was already used"
            ) from exc
        stored = self.get_preflight(preflight_id)
        return PreflightUse(preflight=stored or use.preflight)

    def get_hub_package(self, source_key: str, version: str) -> HubPackage | None:
        item = self._get(hub_package_pk(source_key), f"VERSION#{version}")
        return HubPackage.model_validate(item) if item else None

    def hub_package_item(self, package: HubPackage, *, replace: bool = False) -> dict[str, Any]:
        """The transaction entry that stores a generated package once.

        A replayed or concurrent install of the same commit generates the same manifest, so
        an existing item with the same digest is accepted and any other one refused.
        ``replace``: an install, whose source item in the same transaction is conditioned on no
        live owner, so the package a removed installation left may be replaced (for example
        after the profile moved to a new image). Upgrades never replace.
        """
        if replace:
            return {"Put": {"TableName": self._table_name, "Item": _marshal(to_item(package))}}
        return {
            "Put": {
                "TableName": self._table_name,
                "Item": _marshal(to_item(package)),
                "ConditionExpression": "attribute_not_exists(PK) OR manifest_digest = :d",
                "ExpressionAttributeValues": _values({":d": package.manifest_digest}),
            }
        }

    def get_hub_token(self) -> HubTokenRecord | None:
        item = self._get(HUB_TOKEN_PK, _SK_HUB_TOKEN)
        return HubTokenRecord.model_validate(item) if item else None

    def put_hub_token_pending(self, *, run_id: str, actor: str, now: datetime) -> HubTokenRecord:
        """A new token value was written: ``pending`` until run ``run_id`` decides it."""
        record = HubTokenRecord(
            status=HubTokenStatus.PENDING, run_id=run_id, updated_by=actor, updated_at=now
        )
        self.client.put_item(TableName=self._table_name, Item=_marshal(to_item(record)))
        return record

    def finish_hub_token(
        self,
        *,
        run_id: str,
        status: HubTokenStatus,
        reason: str | None,
        facts: Mapping[str, Any],
        now: datetime,
    ) -> bool:
        """``pending`` → ``valid``/``invalid`` for the current check only.

        Returns ``False`` when a newer token (a newer ``run_id``) replaced this one: the
        older check's verdict is about a value that is no longer stored.
        """
        if status not in (HubTokenStatus.VALID, HubTokenStatus.INVALID):
            raise ValueError(f"a token check ends valid or invalid, not {status}")
        values: dict[str, Any] = {
            ":run": run_id,
            ":s": status.value,
            ":sk": f"{ItemKind.HUB_TOKEN.value}#{status.value}",
            ":facts": dict(facts),
            ":now": format_instant(now),
        }
        update = "SET #s = :s, status_key = :sk, facts = :facts, checked_at = :now"
        if reason:
            update += ", reason = :reason"
            values[":reason"] = reason[:500]
        else:
            update += " REMOVE reason"
        try:
            self.client.update_item(
                TableName=self._table_name,
                Key=self._key(HUB_TOKEN_PK, _SK_HUB_TOKEN),
                UpdateExpression=update,
                ConditionExpression="run_id = :run",
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues=_values(values),
            )
        except ClientError as exc:
            if _is(exc, "ConditionalCheckFailedException"):
                return False
            raise
        return True

    # -- previews --------------------------------------------------------

    def put_preview(self, preview: PlacementPreview) -> None:
        self.client.put_item(
            TableName=self._table_name,
            Item=_marshal(to_item(preview)),
            ConditionExpression="attribute_not_exists(PK)",
        )

    def get_preview(self, preview_id: str) -> PlacementPreview | None:
        item = self._get(preview_pk(preview_id), _SK_PREVIEW)
        return PlacementPreview.model_validate(item) if item else None

    def _consume_item(
        self,
        preview_id: str,
        operation: PreviewOperation,
        installation_id: str | None,
        idempotency_key: str,
        now: datetime,
    ) -> dict[str, Any]:
        values: dict[str, Any] = {
            ":applicable": PreviewStatus.APPLICABLE.value,
            ":consumed": PreviewStatus.CONSUMED.value,
            ":sk": f"{ItemKind.PREVIEW.value}#{PreviewStatus.CONSUMED.value}",
            ":key": idempotency_key,
            ":now": format_instant(now),
            ":op": operation.value,
        }
        condition = (
            "#s = :applicable AND attribute_not_exists(consumed_by) AND expires_at > :now "
            "AND #op = :op"
        )
        if installation_id is None:
            condition += " AND attribute_not_exists(installation_id)"
        else:
            condition += " AND installation_id = :iid"
            values[":iid"] = installation_id
        return {
            "Update": {
                "TableName": self._table_name,
                "Key": self._key(preview_pk(preview_id), _SK_PREVIEW),
                "UpdateExpression": "SET #s = :consumed, status_key = :sk, consumed_by = :key, "
                "consumed_at = :now",
                "ConditionExpression": condition,
                "ExpressionAttributeNames": {"#s": "status", "#op": "operation"},
                "ExpressionAttributeValues": _values(values),
            }
        }

    def _raise_preview_state(
        self,
        preview_id: str,
        operation: PreviewOperation,
        installation_id: str | None,
        idempotency_key: str,
        now: datetime,
    ) -> None:
        preview = self.get_preview(preview_id)
        use = check_preview_use(
            preview,
            preview_id=preview_id,
            operation=operation,
            installation_id=installation_id,
            idempotency_key=idempotency_key,
            current=preview.snapshot if preview else EvaluationSnapshot(),
            now=now,
        )
        if use.replay:
            raise PreviewError(ErrorCode.PREVIEW_CONSUMED, f"preview {preview_id} was already used")
        raise PreviewError(ErrorCode.PREVIEW_STALE, f"preview {preview_id} changed concurrently")

    def consume_preview(
        self,
        preview_id: str,
        *,
        operation: PreviewOperation,
        installation_id: str | None,
        idempotency_key: str,
        current: EvaluationSnapshot,
        now: datetime,
    ) -> PreviewUse:
        """Consume a preview once. The consuming key's retry is a replay."""
        use = check_preview_use(
            self.get_preview(preview_id),
            preview_id=preview_id,
            operation=operation,
            installation_id=installation_id,
            idempotency_key=idempotency_key,
            current=current,
            now=now,
        )
        if use.replay:
            return use
        try:
            self.client.update_item(
                **self._consume_item(preview_id, operation, installation_id, idempotency_key, now)[
                    "Update"
                ]
            )
        except ClientError as exc:
            if not _is(exc, "ConditionalCheckFailedException"):
                raise
            again = check_preview_use(
                self.get_preview(preview_id),
                preview_id=preview_id,
                operation=operation,
                installation_id=installation_id,
                idempotency_key=idempotency_key,
                current=current,
                now=now,
            )
            if again.replay:
                return again
            raise PreviewError(
                ErrorCode.PREVIEW_CONSUMED, f"preview {preview_id} was already used"
            ) from exc
        stored = self.get_preview(preview_id)
        return PreviewUse(stored or use.preview)

    # -- model lock -----------------------------------------------------

    def acquire_lock(
        self, installation_id: str, owner: str, *, now: datetime, ttl: timedelta
    ) -> ModelLock:
        """Take the Model's lock; free, expired or already ours (re-entrant renewal)."""
        lock = ModelLock(
            installation_id=installation_id, owner=owner, acquired_at=now, expires_at=now + ttl
        )
        try:
            self.client.put_item(
                TableName=self._table_name,
                Item=_marshal(to_item(lock)),
                ConditionExpression="attribute_not_exists(PK) OR expires_at <= :now OR #o = :owner",
                ExpressionAttributeNames={"#o": "owner"},
                ExpressionAttributeValues=_values({":now": format_instant(now), ":owner": owner}),
            )
        except ClientError as exc:
            if _is(exc, "ConditionalCheckFailedException"):
                raise StateError(
                    ErrorCode.MODEL_LOCKED, f"installation {installation_id} is locked"
                ) from exc
            raise
        return lock

    def release_lock(self, installation_id: str, owner: str) -> None:
        try:
            self.client.delete_item(
                TableName=self._table_name,
                Key=self._key(model_pk(installation_id), _SK_LOCK),
                ConditionExpression="attribute_not_exists(PK) OR #o = :owner",
                ExpressionAttributeNames={"#o": "owner"},
                ExpressionAttributeValues=_values({":owner": owner}),
            )
        except ClientError as exc:
            if _is(exc, "ConditionalCheckFailedException"):
                raise StateError(
                    ErrorCode.MODEL_LOCKED, f"the lock on {installation_id} has another owner"
                ) from exc
            raise

    # -- index queries -----------------------------------------------------------

    def due(self, item_kind: ItemKind, status: str, *, now: datetime) -> list[dict[str, Any]]:
        """``status-index`` rows of one kind and status whose ``deadline_at`` has passed."""
        return self._query(
            IndexName=STATUS_INDEX,
            KeyConditionExpression="status_key = :sk AND deadline_at <= :now",
            ExpressionAttributeValues=_values(
                {":sk": f"{item_kind.value}#{status}", ":now": format_instant(now)}
            ),
        )

    def with_status(self, item_kind: ItemKind, status: str) -> list[dict[str, Any]]:
        """Every ``status-index`` row of one kind and status, by deadline."""
        return self._query(
            IndexName=STATUS_INDEX,
            KeyConditionExpression="status_key = :sk",
            ExpressionAttributeValues=_values({":sk": f"{item_kind.value}#{status}"}),
        )

    def deployment_for_endpoint(self, endpoint_name: str) -> dict[str, Any] | None:
        rows = self._query(
            IndexName=ENDPOINT_INDEX,
            KeyConditionExpression="endpoint_name = :e",
            ExpressionAttributeValues=_values({":e": endpoint_name}),
        )
        if len(rows) > 1:
            raise StateError(ErrorCode.NAME_INVALID, f"{endpoint_name} maps to {len(rows)} items")
        return rows[0] if rows else None

    def at_location(self, location_id: str, item_kind: ItemKind) -> list[dict[str, Any]]:
        return self._query(
            IndexName=LOCATION_INDEX,
            KeyConditionExpression="location_id = :l AND item_kind = :k",
            ExpressionAttributeValues=_values({":l": location_id, ":k": item_kind.value}),
        )

    def attached_satellites(self, satellite_ref: str) -> list[dict[str, Any]]:
        return self._query(
            IndexName=ATTACHMENT_INDEX,
            KeyConditionExpression="attached_satellite_ref = :r",
            ExpressionAttributeValues=_values({":r": satellite_ref}),
        )

    def catalog_at(self, location_id: str) -> list[dict[str, Any]]:
        """One catalog row per Model with a live Deployment at ``location_id``."""
        installation_ids = sorted(
            {
                row["installation_id"]
                for row in self.at_location(location_id, ItemKind.DEPLOYMENT)
                if row.get("status") != DeploymentStatus.REMOVED.value
            }
        )
        models: list[Model] = []
        deployments: list[Deployment] = []
        for iid in installation_ids:
            part = self.read_model(iid)
            if part.model is not None:
                models.append(part.model)
                deployments += [d for d in part.deployments if d.location_id == location_id]
        return catalog_rows(models, deployments)

    # -- locations -------------------------------------------------------

    def get_location(self, location_id: str) -> Location | None:
        item = self._get(location_pk(location_id), _SK_LOCATION)
        return Location.model_validate(item) if item else None

    def list_locations(self) -> list[Location]:
        """Every location the table holds, for ``GET /models/runtime/locations``.

        There is exactly one location here, ``home``: one ``GetItem``.
        Satellite locations are created by the location API, which adds the
        listing query they need; until then nothing else can exist, and this method
        never scans the table to find out.
        """
        home = self.get_location(HOME_LOCATION_ID)
        out = [home] if home is not None else []
        for row in self._query(
            KeyConditionExpression="PK = :pk",
            ExpressionAttributeValues=_values({":pk": LOCATIONS_PK}),
        ):
            location = self.get_location(str(row["location_id"]))
            if location is not None:
                out.append(location)
        return out

    # -- signing-key pins ---------------------------------------------------

    def pin_signing_key(
        self, location_id: str, *, fingerprint: str, public_key_der: bytes, now: datetime
    ) -> None:
        """Pin a location's status signing key: the verifier accepts only pinned keys."""
        import base64  # noqa: PLC0415

        self.client.put_item(
            TableName=self._table_name,
            Item=_marshal(
                {
                    "PK": location_pk(location_id),
                    "SK": f"{PIN_SK_PREFIX}{fingerprint}",
                    "item_kind": "signing_pin",
                    "fingerprint": fingerprint,
                    "public_key_der": base64.b64encode(public_key_der).decode("ascii"),
                    "pinned_at": format_instant(now),
                }
            ),
        )

    def signing_pins(self, location_id: str) -> dict[str, bytes]:
        """``{fingerprint: public key DER}`` pinned for the location."""
        import base64  # noqa: PLC0415

        rows = self._query(
            KeyConditionExpression="PK = :pk AND begins_with(SK, :sk)",
            ExpressionAttributeValues=_values(
                {":pk": location_pk(location_id), ":sk": PIN_SK_PREFIX}
            ),
            ConsistentRead=True,
        )
        return {str(r["fingerprint"]): base64.b64decode(str(r["public_key_der"])) for r in rows}

    def unpin_signing_keys(self, location_id: str) -> int:
        pins = self.signing_pins(location_id)
        for fp in pins:
            self.client.delete_item(
                TableName=self._table_name,
                Key=self._key(location_pk(location_id), f"{PIN_SK_PREFIX}{fp}"),
            )
        return len(pins)

    def release_location(
        self,
        location: Location,
        *,
        satellite_table: str,
        satellite_key: Mapping[str, str],
        now: datetime,
    ) -> Location:
        """The decommission's last write: one transaction across both home tables.

        Clears the satellite's ``model_runtime`` extension (only if it still names this
        location) and stores the ``LOCATION#`` tombstone ``decommissioned`` with its
        attachment ``released``, under the location's ``recordVersion``.
        """
        tombstone = location.model_copy(
            update={
                "status": LocationStatus.DECOMMISSIONED,
                "satellite_attachment": SatelliteAttachment.RELEASED,
                "attached_satellite_ref": None,
                "record_version": location.record_version + 1,
                "updated_at": now,
            }
        )
        items = [
            {
                "Update": {
                    "TableName": satellite_table,
                    "Key": _marshal(dict(satellite_key)),
                    "UpdateExpression": "REMOVE model_runtime SET updated_at = :now",
                    "ConditionExpression": "model_runtime.location_id = :id",
                    "ExpressionAttributeValues": _values(
                        {":id": location.location_id, ":now": format_instant(now)}
                    ),
                }
            },
            self._put(
                tombstone,
                ConditionExpression="record_version = :v",
                ExpressionAttributeValues=_values({":v": location.record_version}),
            ),
        ]
        try:
            self._transact(items)
        except ClientError as exc:
            if not _is(exc, "TransactionCanceledException"):
                raise
            raise StateError(
                ErrorCode.RECORD_VERSION_CONFLICT,
                f"location {location.location_id} or its satellite changed during release",
            ) from exc
        return tombstone

    def set_location_status(
        self, location_id: str, to: LocationStatus, *, expected_record_version: int
    ) -> Location:
        """Change a location's status under the location rules.

        ``home`` is never decommissioned and is not disabled while any Deployment uses
        it (counted on ``location-index``; tombstones do not count). The write is the
        optimistic ``recordVersion`` update of :meth:`put_location`.

        No route calls this yet. The count and the write are two requests, so
        a ``PATCH …/{locationId}`` route must close that window before it ships
        (for example by condition-checking the location status in the install and
        add-deployment transactions).
        """
        current = self.get_location(location_id)
        if current is None:
            raise StateError(ErrorCode.NOT_FOUND, f"no location {location_id}")
        live = deployments_using(self.at_location(location_id, ItemKind.DEPLOYMENT))
        check_location_status_change(current, to, live_deployments=live)
        return self.put_location(
            current.model_copy(update={"status": to}),
            expected_record_version=expected_record_version,
        )

    def apply_stream_snapshot(self, envelope: Any, *, key_fingerprint: str, now: datetime) -> bool:
        """Store a verified status envelope if its ``seq`` is newer; whether it was.

        One ``STREAM#`` item per entity stream holds the latest snapshot. A greater ``seq``
        replaces it; an equal or smaller one is skipped (``False``) without error, because
        EventBridge may deliver late, twice or out of order.
        """
        from ..state.status_envelope import stream_key  # noqa: PLC0415

        item = {
            "PK": stream_key(envelope),
            "SK": "STREAM",
            "item_kind": "stream",
            "location_id": envelope.location_id,
            "entity_kind": envelope.entity_kind,
            "entity_id": envelope.entity_id,
            "detail_type": envelope.detail_type,
            "seq": envelope.seq,
            "desired_state_version": envelope.desired_state_version,
            "observed_at": envelope.observed_at,
            "snapshot": envelope.snapshot,
            "key_fingerprint": key_fingerprint,
            "updated_at": format_instant(now),
        }
        try:
            self.client.put_item(
                TableName=self._table_name,
                Item=_marshal(item),
                ConditionExpression="attribute_not_exists(PK) OR seq < :seq",
                ExpressionAttributeValues=_values({":seq": envelope.seq}),
            )
        except ClientError as exc:
            if _is(exc, "ConditionalCheckFailedException"):
                return False
            raise
        return True

    def get_stream(self, key: str) -> dict[str, Any] | None:
        out = self.client.get_item(TableName=self._table_name, Key=self._key(key, "STREAM"))
        return _unmarshal(out["Item"]) if "Item" in out else None

    def attach_location(self, attachment: Any, *, satellite_table: str) -> Location:
        """Write a satellite location in one transaction across both home tables.

        * The ``SatelliteRecord`` gains ``model_runtime``, conditional on the record existing,
          being ``PLATFORM``-owned, ``active``, in the ``aws`` partition and carrying no
          extension. A failure there is ``SATELLITE_NOT_ACTIVE`` (the status or extension
          changed since it was read).
        * The ``LOCATION#`` item is created, conditional on the id being free
          (``LOCATION_EXISTS``).
        """
        from ..state.location_attach import LocationAttachment  # noqa: PLC0415

        if not isinstance(attachment, LocationAttachment):
            raise TypeError("attach_location takes a LocationAttachment")
        extension = attachment.extension.model_dump(mode="json", exclude_none=True)
        items = [
            {
                "Update": {
                    "TableName": satellite_table,
                    "Key": _marshal(dict(attachment.satellite_key)),
                    "UpdateExpression": "SET model_runtime = :ext, updated_at = :now",
                    "ConditionExpression": (
                        "attribute_exists(PK) AND tenant_id = :platform AND #s = :active"
                        " AND (attribute_not_exists(#p) OR #p = :aws)"
                        " AND (attribute_not_exists(model_runtime) OR model_runtime = :null)"
                    ),
                    "ExpressionAttributeNames": {"#s": "status", "#p": "partition"},
                    "ExpressionAttributeValues": _values(
                        {
                            ":ext": extension,
                            ":now": extension["attached_at"],
                            ":platform": "PLATFORM",
                            ":active": "active",
                            ":aws": "aws",
                            ":null": None,
                        }
                    ),
                }
            },
            self._put(attachment.location, ConditionExpression="attribute_not_exists(PK)"),
            # The listing entry: list_locations queries this partition, never scans.
            {
                "Put": {
                    "TableName": self._table_name,
                    "Item": _marshal(
                        {
                            "PK": LOCATIONS_PK,
                            "SK": attachment.location.location_id,
                            "location_id": attachment.location.location_id,
                        }
                    ),
                }
            },
        ]
        try:
            self._transact(items)
        except ClientError as exc:
            if not _is(exc, "TransactionCanceledException"):
                raise
            codes = _cancel_codes(exc)
            if codes and codes[0] not in ("None", ""):
                raise StateError(
                    ErrorCode.SATELLITE_NOT_ACTIVE,
                    "the satellite is no longer active and unattached",
                ) from exc
            if len(codes) > 1 and codes[1] not in ("None", ""):
                raise StateError(
                    ErrorCode.LOCATION_EXISTS,
                    f"location {attachment.location.location_id} exists",
                ) from exc
            raise
        return attachment.location

    def put_location(self, location: Location, *, expected_record_version: int | None) -> Location:
        """Create (``expected_record_version=None``) or update under ``recordVersion``.

        An update stores ``expected + 1``; a mismatch is ``RECORD_VERSION_CONFLICT``, so a
        preview or plan that bound the old version goes stale.
        """
        if expected_record_version is None:
            stored = location.model_copy(update={"record_version": 1})
            condition: dict[str, Any] = {"ConditionExpression": "attribute_not_exists(PK)"}
        else:
            stored = location.model_copy(update={"record_version": expected_record_version + 1})
            condition = {
                "ConditionExpression": "record_version = :v",
                "ExpressionAttributeValues": _values({":v": expected_record_version}),
            }
        stored = Location.model_validate(stored.model_dump())
        try:
            self.client.put_item(
                TableName=self._table_name, Item=_marshal(to_item(stored)), **condition
            )
        except ClientError as exc:
            if _is(exc, "ConditionalCheckFailedException"):
                raise StateError(
                    ErrorCode.RECORD_VERSION_CONFLICT,
                    f"location {location.location_id} changed (expected {expected_record_version})",
                ) from exc
            raise
        return stored

    def record_probe(
        self,
        location: Location,
        *,
        health: dict[str, Any],
        foundation_progress: dict[str, Any],
    ) -> Location:
        """Store a probe's ``health`` and progress without a new ``recordVersion``.

        A preview or plan binds a location's record version, and a probe runs every
        five minutes: bumping it for a result that changes no status would make every preview
        that read the location stale within minutes (found live in release testing). The
        write is still conditioned on the version, so it never lands on a status change made
        since the location was read; that is ``RECORD_VERSION_CONFLICT`` as usual. It is a
        ``PutItem`` like :meth:`put_location`, the only write the locations worker may make.
        """
        stored = Location.model_validate(
            location.model_copy(
                update={"health": health, "foundation_progress": foundation_progress}
            ).model_dump()
        )
        try:
            self.client.put_item(
                TableName=self._table_name,
                Item=_marshal(to_item(stored)),
                ConditionExpression="record_version = :v",
                ExpressionAttributeValues=_values({":v": location.record_version}),
            )
        except ClientError as exc:
            if _is(exc, "ConditionalCheckFailedException"):
                raise StateError(
                    ErrorCode.RECORD_VERSION_CONFLICT,
                    f"location {location.location_id} changed (expected {location.record_version})",
                ) from exc
            raise
        return stored

    # -- generic puts for schema-only kinds ----------------------------------------

    def put_new(self, entity: BaseModel) -> None:
        """Create one item that must not exist (Plan, Rollout, Replica, Stream…)."""
        if isinstance(entity, Deployment | Model | Location | PlacementPreview):
            raise TypeError(f"{type(entity).__name__} has its own guarded write")
        self.client.put_item(
            TableName=self._table_name,
            Item=_marshal(to_item(entity)),
            ConditionExpression="attribute_not_exists(PK)",
        )

    def rollouts_open(self, installation_id: str) -> list[Rollout]:
        return [r for r in self.read_model(installation_id).rollouts if r.is_open]

    def get_rollout(self, installation_id: str, rollout_id: str) -> Rollout | None:
        item = self._get(model_pk(installation_id), f"ROLLOUT#{rollout_id}")
        return Rollout.model_validate(item) if item else None

    def transition_rollout(
        self,
        installation_id: str,
        rollout_id: str,
        *,
        expected: Collection[RolloutStatus],
        to: RolloutStatus,
        now: datetime,
        deadline_at: datetime | None = None,
        error_code: str | None = None,
        status_reason: str | None = None,
        waves: Sequence[RolloutWave] | None = None,
        current_wave: int | None = None,
        expected_wave: int | None = None,
    ) -> Rollout:
        """A conditional Rollout status change; ``deadline_at`` follows the Rollout deadline rule.

        ``waves`` and ``current_wave`` replace the wave progress in the same write (a wave
        starting, baking or finishing); ``expected_wave`` makes the change conditional on the
        wave the caller read, so two workers never advance the same wave twice.

        ``running``/``baking`` carry a deadline, ``aborting``/``rolling_back`` carry the
        bound set on entry, and ``rollback_failed`` and the closed states carry none, so
        the reconcile job finds exactly the Rollouts it must act on.
        """
        needs_deadline = to in (
            RolloutStatus.RUNNING,
            RolloutStatus.BAKING,
            RolloutStatus.ABORTING,
            RolloutStatus.ROLLING_BACK,
        )
        if needs_deadline != (deadline_at is not None):
            raise ValueError(
                f"a {to} Rollout {'needs' if needs_deadline else 'carries no'} deadline_at"
            )
        sets = ["#s = :to", "status_key = :sk", "updated_at = :now"]
        removes: list[str] = []
        values: dict[str, Any] = {
            ":to": to.value,
            ":sk": f"{ItemKind.ROLLOUT.value}#{to.value}",
            ":now": format_instant(now),
        }
        for attr, value, placeholder in (
            ("deadline_at", format_instant(deadline_at) if deadline_at else None, ":dl"),
            ("error_code", error_code, ":ec"),
            ("status_reason", status_reason, ":sr"),
        ):
            if value is None:
                removes.append(attr)
            else:
                sets.append(f"{attr} = {placeholder}")
                values[placeholder] = value
        if waves is not None:
            sets.append("waves = :wv")
            values[":wv"] = [w.model_dump(mode="json") for w in waves]
        if current_wave is not None:
            sets.append("current_wave = :cw")
            values[":cw"] = current_wave
        expected_names = []
        for i, status in enumerate(expected):
            values[f":e{i}"] = status.value
            expected_names.append(f":e{i}")
        wave_condition = ""
        if expected_wave is not None:
            wave_condition = " AND current_wave = :ew"
            values[":ew"] = expected_wave
        expression = "SET " + ", ".join(sets) + (" REMOVE " + ", ".join(removes) if removes else "")
        try:
            out = self.client.update_item(
                TableName=self._table_name,
                Key=self._key(model_pk(installation_id), f"ROLLOUT#{rollout_id}"),
                UpdateExpression=expression,
                ConditionExpression=f"attribute_exists(PK) AND #s IN ({', '.join(expected_names)})"
                + wave_condition,
                ExpressionAttributeNames={"#s": "status"},
                ExpressionAttributeValues=_values(values),
                ReturnValues="ALL_NEW",
            )
        except ClientError as exc:
            if _is(exc, "ConditionalCheckFailedException"):
                current = self.get_rollout(installation_id, rollout_id)
                raise StateError(
                    ErrorCode.NOT_FOUND if current is None else ErrorCode.STATE_CONFLICT,
                    f"Rollout {rollout_id} is " + (current.status.value if current else "missing"),
                ) from exc
            raise
        return Rollout.model_validate(_unmarshal(out["Attributes"]))
