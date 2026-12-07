"""The runtime-model location agent.

Runs in the location as ``{prefix}-{env}-modelctl-agent``. Home invokes it, through a session on
the model location role, with ``{"operation": ..., "identity": ...}`` and the operation's fields:

* ``apply`` ``{deploymentId, desiredStateVersion, document}``: stores the Deployment's desired
  state if its version is greater than the one held (an equal version with the same document is an
  idempotent replay; anything else is refused). Nothing is placed outside home yet, so the agent
  records the document and reports it ``accepted`` with ``reconcile: none``; the drivers that act
  on it arrive later.
* ``remove`` ``{deploymentId}``: forgets the desired state, verifies the registry holds no row for
  the Deployment and emits ``ModelCleanupVerified`` with the removed rows. Unknown IDs are a no-op.
* ``probe``: checks the tables, the signing key and the gateway's shape (reserved concurrency, no
  Function URL, home-only resource policy), and emits ``ModelLocationHealth``.
* ``resync``: re-emits the latest signed snapshot of every stream (same ``seq``; home skips it
  unless it missed it).
* ``cleanupLocation``: reports whether the registry is empty, and emits ``ModelLocationHealth``
  with that verification.
* ``deleteReplica`` ``{bundlePrefix, imageDigests}``: deletes a replica's bundle objects and the
  named images, and reports ``empty`` only when nothing of them is left.
* ``verifyReplica`` ``{images: {key: digest}, bundlePrefix, bundleDigest, files}``: checks a
  replica the home replicator wrote: each digest with ``DescribeImages`` in this
  location's repository, each object's size and stored checksum in its artifact bucket, and
  the bundle digest recomputed from the copied ``_bundle.json``, whose file list must equal the
  expected one. Returns the verified refs and object versions, or ``REPLICA_IMAGE_MISMATCH`` /
  ``REPLICA_CHECKSUM_MISMATCH`` naming what differs.
* ``driver`` ``{request}``: runs one driver method (``plan``, ``provision``, ``observe``, ...)
  with this location's settings, for home's deploy worker (``runtime.drivers.remote``). The
  driver code comes from the runtime layer, so this module stays importable without it.

A scheduled event (every 15 minutes) re-emits every stream, so a missed or reordered event costs
at most one interval. Each emission takes the stream's next ``seq`` with an atomic counter in the
jobs table, signs the RFC 8785 digest with the KMS signing key and puts the event on the local
``modelctl-events`` bus, which forwards it to home. The agent never trusts its input for its own
account, region or location: they come from the function's ARN and environment.
"""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import re
from datetime import UTC, datetime
from typing import Any

import boto3
from botocore.exceptions import ClientError

from .canonical import canonical_json, envelope_digest, fingerprint

LOGGER = logging.getLogger("modelctl_agent")
LOGGER.setLevel(logging.INFO)

STATUS_SOURCE = "media-lake.modelctl"
OPERATIONS = (
    "apply",
    "remove",
    "probe",
    "resync",
    "cleanupLocation",
    "verifyReplica",
    "deleteReplica",
    "driver",
    "quotaCheck",
)
_IDENTITY = re.compile(r"^(user|system)\.[A-Za-z0-9+=,.@_-]{1,56}$")
_INSTANCE_TYPE = re.compile(r"^ml\.[a-z0-9]+\.[a-z0-9]+$")
_DEPLOYMENT_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:-]{0,127}$")

_clients: dict[str, Any] = {}


def _client(name: str) -> Any:
    if name not in _clients:
        _clients[name] = boto3.client(name)
    return _clients[name]


def _now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


class AgentError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code


class Agent:
    """One invocation's view of the location. Clients are injectable for tests."""

    def __init__(self, *, account: str, region: str, env: dict[str, str], clients: Any = None):
        self.account, self.region = account, region
        self.location_id = env["LOCATION_ID"]
        self.jobs, self.desired, self.registry = (
            env["JOBS_TABLE"],
            env["DESIRED_TABLE"],
            env["REGISTRY_TABLE"],
        )
        self.key_id, self.bus = env["SIGNING_KEY_ID"], env["EVENTS_BUS"]
        self.gateway = env.get("GATEWAY_FUNCTION", "")
        self.artifact_bucket = env.get("ARTIFACT_BUCKET", "")
        self.buckets = [b for b in (self.artifact_bucket, env.get("IO_BUCKET")) if b]
        self.repository = env.get("IMAGES_REPOSITORY", "")
        self.home_invoker = env.get("HOME_INVOKER_ROLE_ARN", "")
        get = clients or _client
        self.ddb, self.kms, self.events, self.lam, self.s3, self.ecr = (
            get("dynamodb"),
            get("kms"),
            get("events"),
            get("lambda"),
            get("s3"),
            get("ecr"),
        )
        self._get = get
        self._fingerprint: str | None = None

    # ── signing and emission ─────────────────────────────────────────────

    @property
    def ec2(self) -> Any:
        return self._get("ec2")

    def key_fingerprint(self) -> str:
        if self._fingerprint is None:
            der = self.kms.get_public_key(KeyId=self.key_id)["PublicKey"]
            self._fingerprint = fingerprint(der)
        return self._fingerprint

    def _next_seq(self, stream: str) -> int:
        out = self.ddb.update_item(
            TableName=self.jobs,
            Key={"PK": {"S": f"STREAM#{stream}"}, "SK": {"S": "SEQ"}},
            UpdateExpression="ADD seq :one",
            ExpressionAttributeValues={":one": {"N": "1"}},
            ReturnValues="UPDATED_NEW",
        )
        return int(out["Attributes"]["seq"]["N"])

    def emit(
        self,
        detail_type: str,
        entity_kind: str,
        entity_id: str,
        snapshot: dict[str, Any],
        desired_state_version: int = 0,
    ) -> dict[str, Any]:
        stream = f"{entity_kind}#{entity_id}"
        envelope = {
            "detailType": detail_type,
            "accountId": self.account,
            "region": self.region,
            "locationId": self.location_id,
            "entityKind": entity_kind,
            "entityId": entity_id,
            "seq": self._next_seq(stream),
            "desiredStateVersion": desired_state_version,
            "observedAt": _now(),
            "snapshot": snapshot,
        }
        signature = self.kms.sign(
            KeyId=self.key_id,
            Message=envelope_digest(envelope),
            MessageType="DIGEST",
            SigningAlgorithm="ECDSA_SHA_256",
        )["Signature"]
        detail = {
            "envelope": envelope,
            "signature": base64.b64encode(signature).decode("ascii"),
            "keyFingerprint": self.key_fingerprint(),
        }
        self._put_event(detail_type, detail)
        body = canonical_json(detail).decode("utf-8")
        self.ddb.put_item(
            TableName=self.jobs,
            Item={
                "PK": {"S": "STREAMS"},
                "SK": {"S": stream},
                "detail_type": {"S": detail_type},
                "detail": {"S": body},
                "seq": {"N": str(envelope["seq"])},
            },
        )
        return detail

    def _put_event(self, detail_type: str, detail: dict[str, Any]) -> None:
        out = self.events.put_events(
            Entries=[
                {
                    "Source": STATUS_SOURCE,
                    "DetailType": detail_type,
                    "Detail": json.dumps(detail, separators=(",", ":")),
                    "EventBusName": self.bus,
                }
            ]
        )
        if out.get("FailedEntryCount"):
            raise AgentError("STATUS_NOT_SENT", str(out["Entries"][0].get("ErrorCode")))

    # ── operations ───────────────────────────────────────────────────────

    def apply(self, body: dict[str, Any]) -> dict[str, Any]:
        deployment_id = _deployment_id(body)
        version = body.get("desiredStateVersion")
        document = body.get("document")
        if not isinstance(version, int) or isinstance(version, bool) or version < 1:
            raise AgentError("INVALID_REQUEST", "desiredStateVersion is a positive integer")
        if not isinstance(document, dict):
            raise AgentError("INVALID_REQUEST", "document is an object")
        digest = base64.b64encode(envelope_digest(document)).decode("ascii")
        key = {"PK": {"S": f"DEPLOYMENT#{deployment_id}"}, "SK": {"S": "DESIRED"}}
        try:
            self.ddb.put_item(
                TableName=self.desired,
                Item={
                    **key,
                    "version": {"N": str(version)},
                    "digest": {"S": digest},
                    "document": {"S": canonical_json(document).decode("utf-8")},
                    "accepted_at": {"S": _now()},
                },
                ConditionExpression="attribute_not_exists(PK) OR version < :v",
                ExpressionAttributeValues={":v": {"N": str(version)}},
            )
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ConditionalCheckFailedException":
                raise
            held = self.ddb.get_item(TableName=self.desired, Key=key, ConsistentRead=True)["Item"]
            if int(held["version"]["N"]) == version and held["digest"]["S"] == digest:
                return {
                    "deploymentId": deployment_id,
                    "desiredStateVersion": version,
                    "replay": True,
                }
            raise AgentError(
                "STALE_DESIRED_STATE",
                f"version {version} is not greater than the held {held['version']['N']}",
            ) from None
        snapshot = {"status": "accepted", "reconcile": "none", "documentDigest": digest}
        self.emit("ModelDeploymentObserved", "Deployment", deployment_id, snapshot, version)
        return {"deploymentId": deployment_id, "desiredStateVersion": version, "replay": False}

    def _registry_rows(self, deployment_id: str | None = None) -> list[dict[str, Any]]:
        if deployment_id is None:
            kwargs: dict[str, Any] = {"TableName": self.registry, "Select": "ALL_ATTRIBUTES"}
            op = self.ddb.scan
        else:
            kwargs = {
                "TableName": self.registry,
                "KeyConditionExpression": "PK = :pk",
                "ExpressionAttributeValues": {":pk": {"S": f"DEPLOYMENT#{deployment_id}"}},
            }
            op = self.ddb.query
        rows: list[dict[str, Any]] = []
        while True:
            page = op(**kwargs)
            rows.extend({k: next(iter(v.values())) for k, v in i.items()} for i in page["Items"])
            if not page.get("LastEvaluatedKey"):
                return rows
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def remove(self, body: dict[str, Any]) -> dict[str, Any]:
        deployment_id = _deployment_id(body)
        key = {"PK": {"S": f"DEPLOYMENT#{deployment_id}"}, "SK": {"S": "DESIRED"}}
        held = self.ddb.get_item(TableName=self.desired, Key=key, ConsistentRead=True).get("Item")
        rows = self._registry_rows(deployment_id)
        if rows:
            # The agent creates no runtime resources yet, so a row here is something to clean up first.
            raise AgentError("CLEANUP_PENDING", f"{len(rows)} registry rows remain")
        if held is None:
            return {"deploymentId": deployment_id, "known": False}
        version = int(held["version"]["N"])
        self.ddb.delete_item(TableName=self.desired, Key=key)
        snapshot = {"status": "removed", "removedRegistryRows": []}
        self.emit("ModelCleanupVerified", "Deployment", deployment_id, snapshot, version)
        return {"deploymentId": deployment_id, "known": True}

    def _gateway_checks(self) -> dict[str, Any]:
        if not self.gateway:
            return {"ok": False, "reason": "no gateway configured"}
        checks: dict[str, Any] = {}
        conf = self.lam.get_function_concurrency(FunctionName=self.gateway)
        checks["reservedConcurrency"] = conf.get("ReservedConcurrentExecutions")
        try:
            self.lam.get_function_url_config(FunctionName=self.gateway)
            checks["functionUrl"] = True
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ResourceNotFoundException":
                raise
            checks["functionUrl"] = False
        policy = json.loads(self.lam.get_policy(FunctionName=self.gateway)["Policy"])
        principals = sorted(
            str(s.get("Principal", {}).get("AWS", s.get("Principal")))
            for s in policy.get("Statement", [])
        )
        checks["invokers"] = principals
        checks["ok"] = (
            bool(checks["reservedConcurrency"])
            and not checks["functionUrl"]
            and principals == [self.home_invoker]
        )
        return checks

    def probe(self, body: dict[str, Any] | None = None) -> dict[str, Any]:  # noqa: ARG002
        checks: dict[str, Any] = {}
        for name, table in (
            ("jobs", self.jobs),
            ("desired", self.desired),
            ("registry", self.registry),
        ):
            self.ddb.get_item(TableName=table, Key={"PK": {"S": "PROBE"}, "SK": {"S": "PROBE"}})
            checks[f"{name}Table"] = True
        checks["signingKey"] = self.key_fingerprint()
        checks["gateway"] = self._gateway_checks()
        checks["registryRows"] = len(self._registry_rows())
        healthy = checks["gateway"]["ok"]
        snapshot = {"status": "healthy" if healthy else "degraded", "checks": checks}
        detail = self.emit("ModelLocationHealth", "LocationHealth", self.location_id, snapshot)
        return {"healthy": healthy, "checks": checks, "seq": detail["envelope"]["seq"]}

    def resync(self, body: dict[str, Any] | None = None) -> dict[str, Any]:  # noqa: ARG002
        kwargs: dict[str, Any] = {
            "TableName": self.jobs,
            "KeyConditionExpression": "PK = :pk",
            "ExpressionAttributeValues": {":pk": {"S": "STREAMS"}},
        }
        count = 0
        while True:
            page = self.ddb.query(**kwargs)
            for item in page["Items"]:
                self._put_event(item["detail_type"]["S"], json.loads(item["detail"]["S"]))
                count += 1
            if not page.get("LastEvaluatedKey"):
                return {"reemitted": count}
            kwargs["ExclusiveStartKey"] = page["LastEvaluatedKey"]

    def _empty_bucket(self, bucket: str) -> int:
        removed = 0
        kwargs: dict[str, Any] = {"Bucket": bucket}
        while True:
            page = self.s3.list_object_versions(**kwargs)
            objects = [
                {"Key": v["Key"], "VersionId": v["VersionId"]}
                for v in [*page.get("Versions", []), *page.get("DeleteMarkers", [])]
            ]
            for start in range(0, len(objects), 1000):
                self.s3.delete_objects(
                    Bucket=bucket, Delete={"Objects": objects[start : start + 1000], "Quiet": True}
                )
            removed += len(objects)
            if not page.get("IsTruncated"):
                return removed
            kwargs = {
                "Bucket": bucket,
                "KeyMarker": page["NextKeyMarker"],
                "VersionIdMarker": page["NextVersionIdMarker"],
            }

    def _empty_repository(self) -> int:
        if not self.repository:
            return 0
        removed = 0
        kwargs: dict[str, Any] = {"repositoryName": self.repository}
        while True:
            page = self.ecr.list_images(**kwargs)
            ids = page.get("imageIds", [])
            for start in range(0, len(ids), 100):
                self.ecr.batch_delete_image(
                    repositoryName=self.repository, imageIds=ids[start : start + 100]
                )
            removed += len(ids)
            if not page.get("nextToken"):
                return removed
            kwargs["nextToken"] = page["nextToken"]

    def _release_endpoint_interfaces(self) -> int:
        """Delete detached SageMaker interfaces of this deployment's runtime endpoints.

        SageMaker can leave an endpoint's managed interface ``available`` after the endpoint is
        deleted; it holds the foundation's subnet and security group, so the stack delete fails
        (found live decommissioning loc-euw1-test). Only ``available`` interfaces in this
        location's own subnets, described as a runtime endpoint's, are deleted.
        """
        subnets = [s for s in os.environ.get("MODEL_SUBNET_IDS", "").split(",") if s]
        prefix = os.environ.get("RESOURCE_PREFIX", "")
        env = os.environ.get("ENVIRONMENT", "")
        if not subnets or not prefix or not env:
            return 0
        marker = f"SageMaker managed ENI for endpoint {prefix}-{env}-model-"
        found = self.ec2.describe_network_interfaces(
            Filters=[
                {"Name": "subnet-id", "Values": subnets},
                {"Name": "status", "Values": ["available"]},
            ]
        )["NetworkInterfaces"]
        deleted = 0
        for eni in found:
            if str(eni.get("Description", "")).startswith(marker):
                self.ec2.delete_network_interface(NetworkInterfaceId=eni["NetworkInterfaceId"])
                deleted += 1
        return deleted

    def cleanup_location(self, body: dict[str, Any] | None = None) -> dict[str, Any]:
        """Verify the location holds nothing; with ``empty``, then empty its storage.

        Emptying never runs unless the registry and the desired state are both empty, so a
        location still serving a Deployment cannot lose its artifacts.
        """
        rows = self._registry_rows()
        desired = self.ddb.scan(TableName=self.desired, Select="COUNT")["Count"]
        empty = not rows and desired == 0
        emptied: dict[str, int] = {}
        if empty and (body or {}).get("empty") is True:
            for bucket in self.buckets:
                emptied[bucket] = self._empty_bucket(bucket)
            emptied["repository"] = self._empty_repository()
            emptied["networkInterfaces"] = self._release_endpoint_interfaces()
        snapshot = {
            "status": "cleanup-verified" if empty else "cleanup-pending",
            "cleanup": {
                "verified": empty,
                "registryRows": len(rows),
                "desiredDeployments": desired,
                "emptied": bool(emptied),
            },
        }
        self.emit("ModelLocationHealth", "LocationHealth", self.location_id, snapshot)
        return {
            "empty": empty,
            "registryRows": len(rows),
            "desiredDeployments": desired,
            "emptied": emptied,
        }


_DIGEST = re.compile(r"^sha256:[0-9a-f]{64}$")
_HEX64 = re.compile(r"^[0-9a-f]{64}$")
_BUNDLE_PREFIX = re.compile(
    r"^models/[A-Za-z0-9._-]+/[A-Za-z0-9._+-]+/bundles/sha256/[0-9a-f]{64}/$"
)
#: A package without weights builds no bundle: its ArtifactSet keeps the profile root
#: ``models/<installationId>/<version>/<profile>/`` and an empty digest. Its replica is images.
_WEIGHTLESS_PREFIX = re.compile(r"^models/[A-Za-z0-9._-]+/[A-Za-z0-9._+-]+/[a-z0-9-]+/$")


def _verify_replica(agent: Agent, body: dict[str, Any]) -> dict[str, Any]:
    images, files = body.get("images") or {}, body.get("files") or []
    prefix, digest = str(body.get("bundlePrefix") or ""), str(body.get("bundleDigest") or "")
    weightless = not digest and not files and bool(_WEIGHTLESS_PREFIX.fullmatch(prefix))
    if not weightless and (not _BUNDLE_PREFIX.fullmatch(prefix) or not _HEX64.fullmatch(digest)):
        raise AgentError("INVALID_REQUEST", "bundlePrefix and bundleDigest are required")
    if not weightless and not prefix.endswith(f"/{digest}/"):
        raise AgentError("INVALID_REQUEST", "bundlePrefix is not the bundle digest's root")
    refs: dict[str, str] = {}
    for key, want in sorted(images.items()):
        if not _DIGEST.fullmatch(str(want)):
            raise AgentError("INVALID_REQUEST", f"{key}: malformed digest")
        try:
            got = agent.ecr.describe_images(
                repositoryName=agent.repository, imageIds=[{"imageDigest": want}]
            )["imageDetails"]
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ImageNotFoundException":
                raise
            got = []
        if not got or got[0].get("imageDigest") != want:
            raise AgentError(
                "REPLICA_IMAGE_MISMATCH", f"{key}: {want} is not in {agent.repository}"
            )
        refs[key] = f"{agent.repository}@{want}"
    if weightless:
        return {
            "images": refs,
            "objects": {},
            "bundleDigest": "",
            "manifestVersionId": "",
            "verifiedAt": _now(),
        }
    versions: dict[str, dict[str, str]] = {}
    for f in files:
        path, key = str(f["path"]), prefix + str(f["path"])
        try:
            attrs = agent.s3.get_object_attributes(
                Bucket=agent.artifact_bucket,
                Key=key,
                ObjectAttributes=["Checksum", "ObjectSize"],
            )
        except ClientError as exc:
            raise AgentError("REPLICA_CHECKSUM_MISMATCH", f"{path}: {exc}") from exc
        stored = str((attrs.get("Checksum") or {}).get("ChecksumSHA256") or "")
        if (
            int(attrs.get("ObjectSize", -1)) != int(f["size"])
            or stored.split("-")[0] != str(f["storedChecksum"]).split("-")[0]
        ):
            raise AgentError(
                "REPLICA_CHECKSUM_MISMATCH",
                f"{path}: size {attrs.get('ObjectSize')} checksum {stored}",
            )
        versions[path] = {"versionId": str(attrs.get("VersionId") or ""), "checksum": stored}
    manifest = agent.s3.get_object(Bucket=agent.artifact_bucket, Key=prefix + "_bundle.json")
    raw = manifest["Body"].read()
    if hashlib.sha256(raw).hexdigest() != digest:
        raise AgentError("REPLICA_CHECKSUM_MISMATCH", "the copied _bundle.json is another bundle")
    listed = {(e["path"], e["sha256"], int(e["size"])) for e in json.loads(raw)["files"]}
    expected = {
        (str(f["path"]), str(f["sha256"]), int(f["size"]))
        for f in files
        if f["path"] != "_bundle.json"
    }
    if listed != expected:
        raise AgentError("REPLICA_CHECKSUM_MISMATCH", "the bundle's file list differs")
    return {
        "images": refs,
        "objects": versions,
        "bundleDigest": digest,
        "manifestVersionId": str(manifest.get("VersionId") or ""),
        "verifiedAt": _now(),
    }


def _quota_check(agent: Agent, body: dict[str, Any]) -> dict[str, Any]:
    """SageMaker endpoint quotas for the named instance types, in this account and region.

    Read-only: Service Quotas and the quota's usage metric.
    """
    types = [str(t) for t in body.get("instanceTypes") or []]
    if not types or len(types) > 8 or not all(_INSTANCE_TYPE.fullmatch(t) for t in types):
        raise AgentError("INVALID_REQUEST", "instanceTypes: 1 to 8 ml.<family>.<size> names")
    try:  # the runtime layer in the location; the package path in tests
        from runtime.drivers.sagemaker_async.clients import SageMakerClients  # noqa: PLC0415
        from runtime.drivers.sagemaker_async.quota_cost import SageMakerQuotaCost  # noqa: PLC0415
    except ImportError:
        from ...drivers.sagemaker_async.clients import SageMakerClients  # noqa: PLC0415
        from ...drivers.sagemaker_async.quota_cost import SageMakerQuotaCost  # noqa: PLC0415

    clients = SageMakerClients(agent.region, overrides=getattr(agent, "quota_clients", None))
    return {"quotas": SageMakerQuotaCost(clients).endpoint_quota_report(types)}


def _delete_replica(agent: Agent, body: dict[str, Any]) -> dict[str, Any]:
    """Delete one replica's bundle objects (every version) and the given image digests.

    Home names only digests no other replica in this location still uses. ``empty`` is true
    only when a listing of the prefix finds nothing and no named digest is still in the
    repository, so a partial deletion is never reported as done.
    """
    prefix = str(body.get("bundlePrefix") or "")
    if not (_BUNDLE_PREFIX.fullmatch(prefix) or _WEIGHTLESS_PREFIX.fullmatch(prefix)):
        raise AgentError("INVALID_REQUEST", "bundlePrefix is required")
    digests = [str(d) for d in body.get("imageDigests") or []]
    for d in digests:
        if not _DIGEST.fullmatch(d):
            raise AgentError("INVALID_REQUEST", f"malformed digest {d}")
    removed_objects = 0
    kwargs: dict[str, Any] = {"Bucket": agent.artifact_bucket, "Prefix": prefix}
    while True:
        page = agent.s3.list_object_versions(**kwargs)
        objects = [
            {"Key": v["Key"], "VersionId": v["VersionId"]}
            for v in [*page.get("Versions", []), *page.get("DeleteMarkers", [])]
        ]
        for start in range(0, len(objects), 1000):
            agent.s3.delete_objects(
                Bucket=agent.artifact_bucket,
                Delete={"Objects": objects[start : start + 1000], "Quiet": True},
            )
        removed_objects += len(objects)
        if not page.get("IsTruncated"):
            break
        kwargs = {
            "Bucket": agent.artifact_bucket,
            "Prefix": prefix,
            "KeyMarker": page["NextKeyMarker"],
            "VersionIdMarker": page["NextVersionIdMarker"],
        }
    removed_images = 0
    if digests and agent.repository:
        out = agent.ecr.batch_delete_image(
            repositoryName=agent.repository, imageIds=[{"imageDigest": d} for d in digests]
        )
        removed_images = len(out.get("imageIds", []))
    left = agent.s3.list_object_versions(Bucket=agent.artifact_bucket, Prefix=prefix, MaxKeys=1)
    objects_left = bool(left.get("Versions") or left.get("DeleteMarkers"))
    images_left: list[str] = []
    for d in digests:
        try:
            agent.ecr.describe_images(
                repositoryName=agent.repository, imageIds=[{"imageDigest": d}]
            )
            images_left.append(d)
        except ClientError as exc:
            if exc.response["Error"]["Code"] != "ImageNotFoundException":
                raise
    return {
        "removedObjects": removed_objects,
        "removedImages": removed_images,
        "imagesLeft": images_left,
        "empty": not objects_left and not images_left,
    }


def _run_driver(agent: Agent, body: dict[str, Any]) -> dict[str, Any]:
    request = body.get("request")
    if not isinstance(request, dict):
        raise AgentError("INVALID_REQUEST", "request is an object")
    try:
        from runtime.drivers.remote import run_request  # noqa: PLC0415 - runtime layer
    except ImportError as exc:
        raise AgentError("DRIVER_UNAVAILABLE", f"the runtime layer is missing: {exc}") from exc
    return run_request(request, location_id=agent.location_id, environ=dict(os.environ))


def _deployment_id(body: dict[str, Any]) -> str:
    value = body.get("deploymentId")
    if not isinstance(value, str) or not _DEPLOYMENT_ID.fullmatch(value):
        raise AgentError("INVALID_REQUEST", "deploymentId is malformed")
    return value


def dispatch(agent: Agent, event: dict[str, Any]) -> dict[str, Any]:
    if event.get("source") == "aws.events":
        return {"ok": True, "result": agent.resync()}
    operation = event.get("operation")
    if operation not in OPERATIONS:
        return {"ok": False, "error": {"code": "OPERATION_NOT_ALLOWED", "message": str(operation)}}
    if not isinstance(event.get("identity"), str) or not _IDENTITY.fullmatch(event["identity"]):
        return {"ok": False, "error": {"code": "SOURCE_IDENTITY_INVALID", "message": "identity"}}
    run = {
        "apply": agent.apply,
        "remove": agent.remove,
        "probe": agent.probe,
        "quotaCheck": lambda body: _quota_check(agent, body),
        "resync": agent.resync,
        "cleanupLocation": agent.cleanup_location,
        "verifyReplica": lambda body: _verify_replica(agent, body),
        "deleteReplica": lambda body: _delete_replica(agent, body),
        "driver": lambda body: _run_driver(agent, body),
    }[operation]
    try:
        return {"ok": True, "result": run(event)}
    except AgentError as exc:
        return {"ok": False, "error": {"code": exc.code, "message": str(exc)}}


def handler(event: dict[str, Any], context: Any) -> dict[str, Any]:
    arn = context.invoked_function_arn.split(":")
    agent = Agent(account=arn[4], region=arn[3], env=dict(os.environ))
    result = dispatch(agent, event)
    LOGGER.info(
        json.dumps({"operation": event.get("operation") or "scheduled", "ok": result["ok"]})
    )
    return result
