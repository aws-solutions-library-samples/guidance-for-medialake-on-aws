"""The home location worker: provision, probe and decommission locations.

Every two minutes (and on demand) the worker advances each satellite location by one step and
records where it is in ``Location.foundation_progress``. Nothing here calls AWS directly: the
:class:`Ports` do, so the whole lifecycle is tested against fakes.

* ``registering``: ``lookup`` the region's S3 prefix list → apply the **base** foundation (storage,
  keys, roles, network) through the satellite manager → stage the agent and gateway code → apply
  again **with code** → write the outputs into the satellite's ``model_runtime`` extension →
  **pin** the signing key and add the location's statement to the home ``modelctl-status`` bus →
  ``probing``.
* ``probing`` / ``enabled`` / ``degraded``: every 5 minutes (at once while ``probing``) assume the
  location manager, then the model location role, and invoke the agent's ``probe``. Healthy →
  ``enabled``; otherwise ``degraded`` (``probing`` stays ``probing``). An ``AccessDenied`` on the
  model location role means home's location manager was recreated: the worker bumps
  ``trust_epoch`` and reapplies the foundation, which rewrites the trust (``repair``).
* A provisioned location on an older ``FOUNDATION_VERSION`` is moved onto this release's: its code
  is staged again and the foundation applied with it (``upgrade``), then probing resumes.
* ``decommissioning`` / ``cleanup_pending``: the agent's ``cleanupLocation`` verifies an empty
  registry and empties the buckets and repository; then the bus statement and pins are removed,
  the satellite manager deletes the stack, and one transaction clears the extension and stores the
  ``decommissioned`` tombstone with its attachment released. A registry that is not empty, or an
  unreachable agent, leaves the location ``cleanup_pending`` and its satellite attached.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from typing import Any, Protocol

from aws_lambda_powertools import Logger

from ...dlc_digests import dlc_parts
from ...errors import ErrorCode, StateError
from ...foundation.deployer import deployer_role_name, foundation_stack_name
from ...foundation.template import (
    FOUNDATION_VERSION,
    FoundationCode,
    FoundationInputs,
    build_foundation_template,
    extension_from_outputs,
    foundation_names,
    template_body,
)
from ...state.clock import format_instant
from ...state.entities import ArtifactReplica, Location, ReplicaImage
from ...state.enums import ArtifactReplicaStatus, ArtifactSetStatus, LocationKind, LocationStatus
from ...state.identity import new_id
from ...state.location_trust import LocationSessionRequest, session_request
from ...state.status_bus import status_bus_policy
from ...state.status_envelope import fingerprint

__all__ = ["Config", "Ports", "Worker"]

logger = Logger(child=True)

PROBE_INTERVAL = timedelta(minutes=5)
#: Driver methods a decommissioning location still runs: what removing a Deployment needs.
_REMOVAL_METHODS = frozenset({"drain", "delete", "delete_rows", "observe"})
#: A replicator run copies tens of GB; past this it is failed and can be started again.
REPLICA_DEADLINE = timedelta(hours=6)
REPLICA_RESULTS_PREFIX = "models-staging/replicas/"
MAX_ATTEMPTS = 3
IDENTITY = "system.locations"


class AccessDenied(Exception):
    """STS refused the model location role: its trust no longer admits home."""


class Ports(Protocol):
    def satellite_manager(self, payload: dict[str, Any]) -> dict[str, Any]: ...

    def manager_credentials(self, identity: str | None) -> dict[str, str]: ...

    def try_assume(self, manager: dict[str, str], kwargs: dict[str, Any]) -> str: ...

    def manager_attempt(self, identity: str) -> str: ...

    def session_denied(
        self, manager: dict[str, str], kwargs: dict[str, Any], region: str, gateway: str
    ) -> bool: ...

    def location_credentials(
        self, request: LocationSessionRequest, manager: dict[str, str]
    ) -> dict[str, str]: ...

    def invoke_agent(
        self, credentials: dict[str, str], region: str, function: str, payload: dict[str, Any]
    ) -> dict[str, Any]: ...

    def public_key(self, credentials: dict[str, str], region: str, key_arn: str) -> bytes: ...

    def set_status_bus_policy(self, policy: dict[str, Any] | None) -> None: ...

    def publish_code(self) -> dict[str, str]:
        """Put the location code in home's artifact bucket; ``{kind: key}``."""
        ...

    def home_invoker_role_arn(self) -> str: ...

    def start_replication(self, request: dict[str, Any]) -> str:
        """Start the home replicator CodeBuild run for one replica; its build ID."""
        ...

    def replication_status(self, build_id: str) -> str:
        """``IN_PROGRESS``, ``SUCCEEDED`` or a terminal CodeBuild status."""
        ...

    def replication_result(self, key: str) -> dict[str, Any] | None:
        """The run's result document from home's artifact bucket, if it wrote one."""
        ...


@dataclass(frozen=True)
class Config:
    prefix: str
    environment: str
    home_account: str
    home_region: str
    status_bus_arn: str
    #: Home's ``modelctl-artifacts`` bucket: replica sources and the replicator's results.
    artifacts_bucket: str = ""
    audit: Callable[[str, Mapping[str, Any]], None] = field(default=lambda _t, _d: None)


@dataclass
class _Context:
    location: Location
    satellite: dict[str, Any]

    @property
    def extension(self) -> dict[str, Any]:
        return dict(self.satellite.get("model_runtime") or {})

    @property
    def account(self) -> str:
        return str(self.satellite["account_id"])

    @property
    def region(self) -> str:
        return str(self.satellite["region"])


class Worker:
    def __init__(self, *, table: Any, satellites: Any, ports: Ports, config: Config, clock):
        self.table, self.satellites, self.ports, self.cfg, self.clock = (
            table,
            satellites,
            ports,
            config,
            clock,
        )

    # ── entry points ──────────────────────────────────────────────────────

    # ── regional artifacts ────────────────────────────────

    def replicate(
        self, location: Location, installation_id: str, version: str, profile: str
    ) -> ArtifactReplica:
        """Start (or report) the replica of one ready ArtifactSet in an enabled location.

        A ``ready``, ``replicating`` or ``verifying`` replica is returned as it is; a ``failed``
        one is started again. The run's state lives on the replica, written conditionally, so
        two calls never start two runs.
        """
        if location.status not in (LocationStatus.ENABLED, LocationStatus.DEGRADED):
            raise StateError(
                ErrorCode.STATE_CONFLICT, f"{location.location_id} is {location.status.value}"
            )
        existing = self.table.get_replica(installation_id, version, profile, location.location_id)
        if existing is not None and existing.status != ArtifactReplicaStatus.FAILED:
            return existing
        art = self.table.get_artifact_set(installation_id, version, profile)
        if art is None or art.status != ArtifactSetStatus.READY:
            raise StateError(
                ErrorCode.STATE_CONFLICT, f"ArtifactSet {version}/{profile} is not ready"
            )
        ctx = self._context(location)
        names = self._names(ctx)
        run_id = new_id(at=self.clock())
        result_key = f"{REPLICA_RESULTS_PREFIX}{run_id}/result.json"
        images = []
        for key, build in sorted(art.images.items()):
            if build.image_digest is None or build.image_uri is None:
                continue
            if dlc_parts(build.image_uri) is not None:
                # A DLC is pulled from the location region's own DLC registry, never
                # copied: the dispatcher resolves its regional uri from dlc-digests.yaml.
                continue
            tag = (build.build_receipt.tag if build.build_receipt else None) or (
                "r-" + build.image_digest.split(":")[1][:20]
            )
            repo = build.image_uri.split("/", 1)[1].split("@")[0]
            images.append(
                {"key": key, "sourceRepository": repo, "digest": build.image_digest, "tag": tag}
            )
        request = {
            "runId": run_id,
            "locationId": location.location_id,
            "account": ctx.account,
            "region": ctx.region,
            "locationRoleArn": ctx.extension["location_role_arn"],
            "externalId": ctx.extension["external_id"],
            "deployment": f"{self.cfg.prefix}-{self.cfg.environment}",
            "images": images,
            "destRepository": names["repository"],
            "sourceBucket": self.cfg.artifacts_bucket,
            "bundlePrefix": art.bundle.bundle_prefix,
            "bundleDigest": art.bundle.bundle_digest,
            "manifestVersionId": art.bundle.manifest_version_id,
            "files": [
                {
                    "path": f.path,
                    "sha256": f.sha256,
                    "size": f.size,
                    "s3VersionId": f.s3_version_id,
                    "storedChecksum": f.stored_checksum,
                }
                for f in art.bundle.files
            ],
            "destBucket": names["artifact_bucket"],
            "destKmsKeyArn": ctx.extension["kms_key_arns"]["artifacts"],
            "resultBucket": self.cfg.artifacts_bucket,
            "resultKey": result_key,
        }
        now = self.clock()
        replica = ArtifactReplica(
            installation_id=installation_id,
            version=version,
            profile=profile,
            location_id=location.location_id,
            bucket=names["artifact_bucket"],
            prefix=art.bundle.bundle_prefix,
            status=ArtifactReplicaStatus.REPLICATING,
            deadline_at=now + REPLICA_DEADLINE,
            verification_receipt={"runId": run_id, "resultKey": result_key},
            updated_at=now,
        )
        self.table.put_replica(
            replica, expected_status=existing.status if existing is not None else None
        )
        build_id = self.ports.start_replication(request)
        replica = replica.model_copy(
            update={"verification_receipt": {**replica.verification_receipt, "buildId": build_id}}
        )
        self.table.put_replica(replica, expected_status=ArtifactReplicaStatus.REPLICATING)
        self.cfg.audit(
            "ModelReplicaStarted",
            {
                "location_id": location.location_id,
                "installation_id": installation_id,
                "version": version,
                "run_id": run_id,
            },
        )
        return replica

    def _poll_replicas(self, ctx: _Context) -> None:
        for replica in self.table.replicas_at(ctx.location.location_id):
            if replica.status != ArtifactReplicaStatus.REPLICATING:
                continue
            try:
                self._poll_replica(ctx, replica)
            except StateError as exc:
                if exc.code == ErrorCode.STATE_CONFLICT:
                    # Another writer (the replicate action, a retry) moved it first.
                    logger.info(
                        "replica already moved",
                        extra={"location": ctx.location.location_id, "reason": exc.message},
                    )
                else:
                    logger.exception(
                        "replica poll failed", extra={"location": ctx.location.location_id}
                    )
            except Exception:  # noqa: BLE001 - one replica must not stop the probe
                logger.exception(
                    "replica poll failed", extra={"location": ctx.location.location_id}
                )

    def _replica_failed(self, replica: ArtifactReplica, code: str, reason: str) -> None:
        self.table.put_replica(
            replica.model_copy(
                update={
                    "status": ArtifactReplicaStatus.FAILED,
                    "error_code": code,
                    "status_reason": reason[:1000],
                    "updated_at": self.clock(),
                }
            ),
            expected_status=replica.status,
        )
        self.cfg.audit(
            "ModelReplicaFailed",
            {
                "location_id": replica.location_id,
                "installation_id": replica.installation_id,
                "version": replica.version,
                "code": code,
            },
        )

    def _poll_replica(self, ctx: _Context, replica: ArtifactReplica) -> None:
        receipt = dict(replica.verification_receipt or {})
        build_id = receipt.get("buildId")
        if not build_id:
            return  # the start is still being recorded
        state = self.ports.replication_status(str(build_id))
        if state == "IN_PROGRESS":
            if replica.deadline_at is not None and self.clock() > replica.deadline_at:
                self._replica_failed(replica, "DEADLINE_EXCEEDED", "the replicator run is late")
            return
        result = self.ports.replication_result(str(receipt["resultKey"])) or {}
        if result.get("status") != "replicated":
            code = str(result.get("code") or "REPLICATION_FAILED")
            self._replica_failed(replica, code, str(result.get("message") or state))
            return
        art = self.table.get_artifact_set(replica.installation_id, replica.version, replica.profile)
        assert art is not None
        # A multipart object's S3 checksum is composite: the replicator re-hashed the
        # location's copy whole, and that full digest must be the one the build recorded.
        landed = result.get("objects") or {}
        for receipt_file in art.bundle.files:
            if receipt_file.part_count <= 1:
                continue
            got = (landed.get(receipt_file.path) or {}).get("rehashedSha256")
            if got != receipt_file.sha256:
                self._replica_failed(
                    replica,
                    "REPLICA_CHECKSUM_MISMATCH",
                    f"{receipt_file.path}: the location's copy was not re-hashed to "
                    f"{receipt_file.sha256} (got {got})",
                )
                return
        manifest = result.get("manifest") or {}
        files = [
            {
                "path": f.path,
                "sha256": f.sha256,
                "size": f.size,
                "storedChecksum": f.stored_checksum,
            }
            for f in art.bundle.files
        ]
        if manifest:
            files.append({"path": "_bundle.json", **manifest})
        _, creds = self._sessions(ctx, "verifyReplica")
        out = self.ports.invoke_agent(
            creds,
            ctx.region,
            str(ctx.extension["agent_id"]),
            {
                "operation": "verifyReplica",
                "identity": IDENTITY,
                "images": {k: v["digest"] for k, v in (result.get("images") or {}).items()},
                "bundlePrefix": art.bundle.bundle_prefix,
                "bundleDigest": art.bundle.bundle_digest,
                "files": files,
            },
        )
        if not out.get("ok"):
            error = out.get("error") or {}
            self._replica_failed(
                replica, str(error.get("code") or "AGENT_FAILED"), str(error.get("message"))
            )
            return
        verified = out["result"]
        now = self.clock()
        self.table.put_replica(
            replica.model_copy(
                update={
                    "status": ArtifactReplicaStatus.READY,
                    "images": {
                        k: ReplicaImage(ref=ref, verified_at=now)
                        for k, ref in verified["images"].items()
                    },
                    "object_versions": verified["objects"],
                    "verification_receipt": {
                        **receipt,
                        "seconds": result.get("seconds"),
                        "bundleDigest": verified["bundleDigest"],
                        "manifestVersionId": verified.get("manifestVersionId"),
                        "verifiedAt": verified["verifiedAt"],
                    },
                    "deadline_at": None,
                    "updated_at": now,
                }
            ),
            expected_status=ArtifactReplicaStatus.REPLICATING,
        )
        self.cfg.audit(
            "ModelReplicaReady",
            {
                "location_id": replica.location_id,
                "installation_id": replica.installation_id,
                "version": replica.version,
            },
        )

    def tick(self) -> dict[str, str]:
        """Advance every satellite location one step; one failure never stops the rest."""
        out: dict[str, str] = {}
        for location in self.table.list_locations():
            if location.kind != LocationKind.SATELLITE:
                continue
            try:
                out[location.location_id] = self.advance(location).status.value
            except Exception as exc:  # noqa: BLE001 - recorded per location, then the next one
                logger.exception("location step failed", extra={"location": location.location_id})
                self._note(location, reason=f"{type(exc).__name__}: {exc}"[:500])
                out[location.location_id] = f"error: {type(exc).__name__}"
        return out

    def advance(self, location: Location) -> Location:
        status = location.status
        if status == LocationStatus.REGISTERING:
            return self._provision(self._context(location))
        if status in (LocationStatus.PROBING, LocationStatus.ENABLED, LocationStatus.DEGRADED):
            return self._probe(self._context(location))
        if status in (LocationStatus.DECOMMISSIONING, LocationStatus.CLEANUP_PENDING):
            return self._decommission(self._context(location))
        return location

    def probe_now(self, location: Location) -> Location:
        """An on-demand probe (``POST …/probe``): a ``disabled`` location keeps its status."""
        if location.status not in (
            LocationStatus.PROBING,
            LocationStatus.ENABLED,
            LocationStatus.DEGRADED,
            LocationStatus.DISABLED,
        ):
            return location
        return self._probe(self._context(location), force=True)

    def describe(self, location: Location) -> dict[str, Any]:
        """Where a location runs, for the deploy worker's driver ``Location``."""
        ctx = self._context(location)
        return {
            "locationId": location.location_id,
            "account": ctx.account,
            "region": ctx.region,
            "status": location.status.value,
        }

    def delete_replica(
        self, location: Location, bundle_prefix: str, image_digests: list[str]
    ) -> dict[str, Any]:
        """The agent's ``deleteReplica`` for the deploy worker's delete-version."""
        if location.status in (LocationStatus.DECOMMISSIONED,):
            # The foundation, its bucket and repository are gone: nothing is left to delete.
            return {"empty": True, "removedObjects": 0, "removedImages": 0, "imagesLeft": []}
        ctx = self._context(location)
        _, creds = self._sessions(ctx, "driver")
        out = self.ports.invoke_agent(
            creds,
            ctx.region,
            str(ctx.extension["agent_id"]),
            {
                "operation": "deleteReplica",
                "identity": IDENTITY,
                "bundlePrefix": bundle_prefix,
                "imageDigests": image_digests,
            },
        )
        if not out.get("ok"):
            return {"error": out.get("error") or {"code": "AGENT_FAILED", "message": "no error"}}
        return dict(out["result"])

    def quota_check(self, location: Location, instance_types: list[str]) -> dict[str, Any]:
        """The location's SageMaker endpoint quotas for previews; read-only."""
        if location.status not in (LocationStatus.ENABLED, LocationStatus.DEGRADED):
            return {
                "error": {
                    "code": "LOCATION_NOT_ENABLED",
                    "message": f"{location.location_id} is {location.status.value}",
                }
            }
        ctx = self._context(location)
        _, creds = self._sessions(ctx, "probe")
        out = self.ports.invoke_agent(
            creds,
            ctx.region,
            str(ctx.extension["agent_id"]),
            {"operation": "quotaCheck", "identity": IDENTITY, "instanceTypes": instance_types},
        )
        if not out.get("ok"):
            return {"error": out.get("error") or {"code": "AGENT_FAILED", "message": "no error"}}
        return dict(out["result"])

    def run_driver(self, location: Location, request: dict[str, Any]) -> dict[str, Any]:
        """One driver method in the location's agent, for the deploy worker.

        Returns the agent's ``{"value"}`` or ``{"error"}`` unchanged, so a driver refusal reaches
        the deploy worker with its error code. An enabled or degraded location runs any
        method; one being decommissioned runs only the removal methods, so a forced
        decommission can remove its members (found in release testing).
        """
        removing = (
            location.status
            in (
                LocationStatus.DECOMMISSIONING,
                LocationStatus.CLEANUP_PENDING,
            )
            and request.get("method") in _REMOVAL_METHODS
        )
        if not removing and location.status not in (
            LocationStatus.ENABLED,
            LocationStatus.DEGRADED,
        ):
            return {
                "error": {
                    "code": "LOCATION_NOT_ENABLED",
                    "message": f"{location.location_id} is {location.status.value}",
                }
            }
        ctx = self._context(location)
        _, creds = self._sessions(ctx, "driver")
        out = self.ports.invoke_agent(
            creds,
            ctx.region,
            str(ctx.extension["agent_id"]),
            {"operation": "driver", "identity": IDENTITY, "request": request},
        )
        if not out.get("ok"):
            return {"error": out.get("error") or {"code": "AGENT_FAILED", "message": "no error"}}
        return dict(out["result"])

    def trust_selftest(self, location: Location) -> dict[str, Any]:
        """Send wrong AssumeRole requests to the model location role and report STS's answers.

        The live half: each variant differs from a valid request in one way, and
        STS must refuse it. The valid request must succeed, and its session must be refused a
        foundation resource. Nothing is changed in the location.
        """
        ctx = self._context(location)
        valid = session_request(
            extension=ctx.extension,
            satellite=ctx.satellite,
            location_id=location.location_id,
            operation="probe",
            identity=IDENTITY,
            prefix=self.cfg.prefix,
            environment=self.cfg.environment,
        ).as_kwargs()
        tags = {t["Key"]: t["Value"] for t in valid["Tags"]}

        def with_tags(**changes: str | None) -> list[dict[str, str]]:
            out = {**tags, **changes}
            return [{"Key": k, "Value": v} for k, v in out.items() if v is not None]

        variants = {
            "wrong_external_id": {**valid, "ExternalId": "wrong-" + "0" * 40},
            "missing_operation_tag": {**valid, "Tags": with_tags(**{"medialake:operation": None})},
            "wrong_deployment_tag": {**valid, "Tags": with_tags(**{"medialake:deployment": "x-y"})},
            "wrong_location_tag": {
                **valid,
                "Tags": with_tags(**{"medialake:location": "loc-other"}),
            },
            "extra_tag_key": {**valid, "Tags": with_tags(**{"medialake:extra": "1"})},
            "replicate_image": {
                **valid,
                "Tags": with_tags(**{"medialake:operation": "replicate-image"}),
            },
        }
        manager = self.ports.manager_credentials(IDENTITY)
        results: dict[str, Any] = {}
        for name, kwargs in variants.items():
            results[name] = self.ports.try_assume(manager, kwargs)
        # No source identity at all: a manager session started without one.
        bare = self.ports.manager_credentials(None)
        no_identity = {k: v for k, v in valid.items() if k != "SourceIdentity"}
        results["missing_source_identity"] = self.ports.try_assume(bare, no_identity)
        results["malformed_source_identity"] = self.ports.manager_attempt("root")
        results["valid"] = self.ports.try_assume(manager, valid)
        results["session_denied_foundation"] = self.ports.session_denied(
            manager, valid, ctx.region, str(ctx.extension.get("gateway_id") or "")
        )
        refused = list(variants) + ["missing_source_identity", "malformed_source_identity"]
        results["ok"] = (
            all(results[k] == "refused" for k in refused)
            and results["valid"] == "allowed"
            and results["session_denied_foundation"] is True
        )
        return results

    # ── helpers ───────────────────────────────────────────────────────────

    def _context(self, location: Location) -> _Context:
        assert location.satellite_ref is not None
        satellite = self.satellites.get(location.satellite_ref.satellite_id)
        if satellite is None:
            raise LookupError(f"satellite {location.satellite_ref.satellite_id} is gone")
        return _Context(location=location, satellite=satellite)

    def _save(self, ctx_or_location: _Context | Location, **update: Any) -> Location:
        location = (
            ctx_or_location.location if isinstance(ctx_or_location, _Context) else ctx_or_location
        )
        saved = self.table.put_location(
            location.model_copy(update={**update, "updated_at": self.clock()}),
            expected_record_version=location.record_version,
        )
        if isinstance(ctx_or_location, _Context):
            ctx_or_location.location = saved
        return saved

    def _progress(self, ctx: _Context, **changes: Any) -> Location:
        progress = {**(ctx.location.foundation_progress or {}), **changes}
        return self._save(ctx, foundation_progress=progress)

    def _note(self, location: Location, *, reason: str) -> None:
        current = self.table.get_location(location.location_id) or location
        progress = {**(current.foundation_progress or {}), "reason": reason}
        try:
            self._save(current, foundation_progress=progress)
        except Exception:  # noqa: BLE001 - best effort; the log already has the failure
            logger.exception(
                "could not record the failure", extra={"location": location.location_id}
            )

    def _sm(self, ctx: _Context, step: str, **fields: Any) -> dict[str, Any]:
        sat = ctx.satellite
        payload = {
            "action": "MODEL_RUNTIME",
            "step": step,
            "satellite_id": sat["satellite_id"],
            "tenant_id": sat["tenant_id"],
            "account_id": ctx.account,
            "region": ctx.region,
            "provisioning_role_arn": sat.get("provisioning_role_arn") or "",
            "external_id": sat.get("external_id") or "",
            **fields,
        }
        result = self.ports.satellite_manager(payload)
        if result.get("status") == "refused":
            raise RuntimeError(f"satellite manager refused {step}: {result.get('reason')}")
        return result

    def _names(self, ctx: _Context) -> dict[str, str]:
        return foundation_names(self.cfg.prefix, self.cfg.environment, ctx.account, ctx.region)

    def _template(self, ctx: _Context, *, with_code: bool) -> str:
        progress = ctx.location.foundation_progress or {}
        code = None
        if with_code:
            keys = progress["code"]
            code = FoundationCode(
                bucket=self._names(ctx)["code_bucket"],
                agent_key=keys["agent"],
                gateway_key=keys["gateway"],
                runtime_key=keys.get("runtime"),
            )
        inputs = FoundationInputs(
            prefix=self.cfg.prefix,
            environment=self.cfg.environment,
            location_id=ctx.location.location_id,
            location_account=ctx.account,
            location_region=ctx.region,
            external_id=ctx.extension["external_id"],
            home_account=self.cfg.home_account,
            home_region=self.cfg.home_region,
            home_status_bus_arn=self.cfg.status_bus_arn,
            home_invoker_role_arn=self.ports.home_invoker_role_arn(),
            deployer_role_arn=(
                f"arn:aws:iam::{ctx.account}:role/"
                f"{deployer_role_name(self.cfg.prefix, self.cfg.environment)}"
            ),
            s3_prefix_list_id=progress["s3_prefix_list_id"],
            network_profile=ctx.location.network_profile or "managed",
            code=code,
            trust_epoch=int(progress.get("trust_epoch", 0)),
        )
        return template_body(build_foundation_template(inputs))

    def _apply(self, ctx: _Context, *, with_code: bool) -> dict[str, Any]:
        return self._sm(
            ctx,
            "apply",
            stack_name=foundation_stack_name(self.cfg.prefix, self.cfg.environment),
            template_body=self._template(ctx, with_code=with_code),
            deployer_role_arn=(
                f"arn:aws:iam::{ctx.account}:role/"
                f"{deployer_role_name(self.cfg.prefix, self.cfg.environment)}"
            ),
            tags={"medialake:location": ctx.location.location_id},
        )

    def _write_outputs(self, ctx: _Context, outputs: Mapping[str, str]) -> None:
        fields = extension_from_outputs(outputs)
        version = fields.pop("foundation_version")
        self.satellites.update_extension(
            {"PK": ctx.satellite["PK"], "SK": ctx.satellite["SK"]}, ctx.location.location_id, fields
        )
        ctx.satellite = {**ctx.satellite, "model_runtime": {**ctx.extension, **fields}}
        self._save(ctx, foundation_version=version)

    def _failed(self, ctx: _Context, result: Mapping[str, Any]) -> Location:
        progress = ctx.location.foundation_progress or {}
        attempts = int(progress.get("attempts", 0)) + 1
        reason = str(result.get("reason") or result.get("stack_status") or "failed")
        phase = "failed" if attempts >= MAX_ATTEMPTS else progress.get("phase")
        return self._progress(ctx, attempts=attempts, reason=reason, phase=phase)

    def _sessions(self, ctx: _Context, operation: str) -> tuple[dict[str, str], dict[str, str]]:
        manager = self.ports.manager_credentials(IDENTITY)
        request = session_request(
            extension=ctx.extension,
            satellite=ctx.satellite,
            location_id=ctx.location.location_id,
            operation=operation,
            identity=IDENTITY,
            prefix=self.cfg.prefix,
            environment=self.cfg.environment,
        )
        return manager, self.ports.location_credentials(request, manager)

    def _agent(self, ctx: _Context, operation: str, **body: Any) -> dict[str, Any]:
        _, creds = self._sessions(ctx, operation)
        out = self.ports.invoke_agent(
            creds,
            ctx.region,
            str(ctx.extension["agent_id"]),
            {"operation": operation, "identity": IDENTITY, **body},
        )
        if not out.get("ok"):
            raise RuntimeError(f"agent {operation} failed: {json.dumps(out.get('error'))}")
        return dict(out["result"])

    def _rebuild_status_bus(self) -> None:
        deliveries = []
        for location in self.table.list_locations():
            if location.kind != LocationKind.SATELLITE or not location.satellite_ref:
                continue
            if not self.table.signing_pins(location.location_id):
                continue
            satellite = self.satellites.get(location.satellite_ref.satellite_id) or {}
            role = (satellite.get("model_runtime") or {}).get("status_delivery_role_arn")
            if role:
                deliveries.append((location.location_id, role))
        self.ports.set_status_bus_policy(status_bus_policy(self.cfg.status_bus_arn, deliveries))

    # ── provisioning ───────────────────────────────────────────

    def _provision(self, ctx: _Context) -> Location:
        progress = ctx.location.foundation_progress or {}
        phase = progress.get("phase", "lookup")
        if phase == "failed":
            return ctx.location
        if phase == "lookup":
            result = self._sm(ctx, "lookup")
            if result["status"] != "complete":
                return self._failed(ctx, result)
            return self._progress(
                ctx, phase="base", s3_prefix_list_id=result["s3_prefix_list_id"], attempts=0
            )
        if phase == "base":
            result = self._apply(ctx, with_code=False)
            if result["status"] == "in_progress":
                return self._progress(ctx, stack_status=result.get("stack_status"))
            if result["status"] != "complete":
                return self._failed(ctx, result)
            self._write_outputs(ctx, result["outputs"])
            return self._progress(ctx, phase="code", attempts=0, reason=None)
        if phase == "code":
            self._progress(
                ctx, phase="code-apply", code=self._stage_code(ctx, self.ports.publish_code())
            )
            phase = "code-apply"
        if phase == "code-apply":
            result = self._apply(ctx, with_code=True)
            if result["status"] == "in_progress":
                return self._progress(ctx, stack_status=result.get("stack_status"))
            if result["status"] != "complete":
                return self._failed(ctx, result)
            self._write_outputs(ctx, result["outputs"])
            return self._progress(ctx, phase="pin", attempts=0, reason=None)
        if phase == "pin":
            return self._pin(ctx)
        return ctx.location

    def _stage_code(self, ctx: _Context, keys: dict[str, str]) -> dict[str, str]:
        """Copy the published code from home's artifact bucket into the satellite's."""
        self._sm(
            ctx,
            "stage_code",
            code_bucket=self._names(ctx)["code_bucket"],
            keys=sorted(keys.values()),
        )
        return keys

    def _upgrade(self, ctx: _Context) -> Location | None:
        """Move a provisioned location onto this release's foundation and code; ``None`` once
        current.

        A newer ``FOUNDATION_VERSION`` or different code (keys are content hashes) starts it:
        the code is staged first (a replay copies nothing), then the foundation applied with it.
        """
        progress = ctx.location.foundation_progress or {}
        if progress.get("phase") != "upgrade":
            keys = self.ports.publish_code()
            if ctx.location.foundation_version in (None, FOUNDATION_VERSION) and (
                progress.get("code") == keys
            ):
                return None
            self.cfg.audit(
                "ModelLocationUpgradeStarted",
                {
                    "location_id": ctx.location.location_id,
                    "from": ctx.location.foundation_version,
                    "to": FOUNDATION_VERSION,
                },
            )
            self._progress(ctx, phase="upgrade", code=self._stage_code(ctx, keys), attempts=0)
        result = self._apply(ctx, with_code=True)
        if result["status"] == "in_progress":
            return self._progress(ctx, stack_status=result.get("stack_status"))
        if result["status"] != "complete":
            return self._failed(ctx, result)
        self._write_outputs(ctx, result["outputs"])
        self._progress(ctx, phase="probe", reason=None)
        return None

    def _pin(self, ctx: _Context) -> Location:
        manager = self.ports.manager_credentials(IDENTITY)
        der = self.ports.public_key(manager, ctx.region, str(ctx.extension["signing_key_arn"]))
        fp = fingerprint(der)
        self.table.pin_signing_key(
            ctx.location.location_id, fingerprint=fp, public_key_der=der, now=self.clock()
        )
        pinned = sorted({*ctx.extension.get("signing_key_fingerprints", []), fp})
        self.satellites.update_extension(
            {"PK": ctx.satellite["PK"], "SK": ctx.satellite["SK"]},
            ctx.location.location_id,
            {"signing_key_fingerprints": pinned},
        )
        self._rebuild_status_bus()
        self._save(ctx, status=LocationStatus.PROBING)
        return self._progress(ctx, phase="probe", reason=None)

    # ── probes ──────────────────────────────────────────

    def _probe(self, ctx: _Context, *, force: bool = False) -> Location:
        upgrading = self._upgrade(ctx)
        if upgrading is not None:
            return upgrading
        if ctx.location.status in (LocationStatus.ENABLED, LocationStatus.DEGRADED):
            self._poll_replicas(ctx)
        progress = ctx.location.foundation_progress or {}
        if progress.get("phase") == "repair":
            result = self._apply(ctx, with_code=True)
            if result["status"] == "in_progress":
                return ctx.location
            if result["status"] != "complete":
                return self._failed(ctx, result)
            self._progress(ctx, phase="probe", reason=None)
        probed = progress.get("probed_at")
        due = (
            force
            or ctx.location.status == LocationStatus.PROBING
            or probed is None
            or self.clock() - datetime.fromisoformat(str(probed).replace("Z", "+00:00"))
            >= PROBE_INTERVAL
        )
        if not due:
            return ctx.location
        now = format_instant(self.clock())
        try:
            result = self._agent(ctx, "probe")
        except AccessDenied:
            epoch = int(progress.get("trust_epoch", 0)) + 1
            self._save(
                ctx,
                status=LocationStatus.DEGRADED,
                health={"status": "trust-broken", "probedAt": now},
            )
            self.cfg.audit(
                "ModelLocationDegraded",
                {"location_id": ctx.location.location_id, "reason": "TRUST_BROKEN"},
            )
            return self._progress(
                ctx, phase="repair", trust_epoch=epoch, probed_at=now, reason="TRUST_BROKEN"
            )
        healthy = bool(result.get("healthy"))
        health = {
            "status": "healthy" if healthy else "degraded",
            "checks": result.get("checks"),
            "probedAt": now,
        }
        status = ctx.location.status
        if status == LocationStatus.DISABLED:
            new = status
        elif healthy:
            new = LocationStatus.ENABLED
        elif status == LocationStatus.PROBING:
            new = LocationStatus.PROBING
        else:
            new = LocationStatus.DEGRADED
        if new != status:
            self.cfg.audit(
                "ModelLocationEnabled"
                if new == LocationStatus.ENABLED
                else "ModelLocationDegraded",
                {"location_id": ctx.location.location_id, "from": status.value},
            )
        progress = {
            **(ctx.location.foundation_progress or {}),
            "probed_at": now,
            "reason": None if healthy else "PROBE_UNHEALTHY",
        }
        if new == status:
            # Nothing a preview binds changed: keep the record version.
            ctx.location = self.table.record_probe(
                ctx.location.model_copy(update={"updated_at": self.clock()}),
                health=health,
                foundation_progress=progress,
            )
            return ctx.location
        self._save(ctx, status=new, health=health)
        return self._progress(ctx, probed_at=now, reason=progress["reason"])

    # ── decommission ───────────────────────────────────

    def _decommission(self, ctx: _Context) -> Location:
        progress = ctx.location.foundation_progress or {}
        if progress.get("phase") != "delete":
            if ctx.extension.get("agent_id"):
                try:
                    result = self._agent(ctx, "cleanupLocation", empty=True)
                except Exception as exc:  # noqa: BLE001 - unreachable agent: stay pending
                    self._save(ctx, status=LocationStatus.CLEANUP_PENDING)
                    return self._progress(ctx, reason=f"AGENT_UNREACHABLE: {exc}"[:500])
                if not result.get("empty"):
                    self._save(ctx, status=LocationStatus.CLEANUP_PENDING)
                    return self._progress(
                        ctx,
                        reason=f"REGISTRY_NOT_EMPTY: {result.get('registryRows')} rows, "
                        f"{result.get('desiredDeployments')} desired",
                    )
            self.table.unpin_signing_keys(ctx.location.location_id)
            self._rebuild_status_bus()
            if ctx.location.status != LocationStatus.DECOMMISSIONING:
                self._save(ctx, status=LocationStatus.DECOMMISSIONING)
            self._progress(ctx, phase="delete", reason=None)
        result = self._sm(
            ctx,
            "delete",
            stack_name=foundation_stack_name(self.cfg.prefix, self.cfg.environment),
            code_bucket=self._names(ctx)["code_bucket"],
        )
        if result["status"] == "in_progress":
            return self._progress(ctx, stack_status=result.get("stack_status"))
        if result["status"] != "complete":
            return self._progress(ctx, reason=str(result.get("reason") or result))
        released = self.table.release_location(
            ctx.location,
            satellite_table=self.satellites.table_name,
            satellite_key={"PK": ctx.satellite["PK"], "SK": ctx.satellite["SK"]},
            now=self.clock(),
        )
        self.cfg.audit("ModelLocationDecommissioned", {"location_id": released.location_id})
        return released
