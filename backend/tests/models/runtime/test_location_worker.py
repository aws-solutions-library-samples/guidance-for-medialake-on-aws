"""The home location worker and status verifier (tasks 7.2, 7.4, 7.4b), on moto tables.

The ports are fakes: a satellite manager that walks stack states, an agent that answers from a
dict, and STS that can refuse. The tables and the signature checks are real.
"""

from __future__ import annotations

import json
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from typing import Any

import boto3
import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec, utils
from moto import mock_aws

from models.runtime.foundation.template import FOUNDATION_VERSION
from models.runtime.infra.runtime_table import RuntimeTable
from models.runtime.infra.satellite_directory import SatelliteDirectory
from models.runtime.infra.status_signature import verify_digest_signature
from models.runtime.infra.table_schema import TABLE_DEFINITION, create_table_kwargs
from models.runtime.state.enums import LocationStatus, SatelliteAttachment
from models.runtime.state.location_attach import AttachRequest, plan_attach
from models.runtime.state.status_envelope import envelope_digest, fingerprint
from models.runtime.workers.locations.flow import AccessDenied, Config, Worker
from models.runtime.workers.status_verifier.handler import Verifier

RUNTIME, CONFIG = "ml-dev-models-runtime", "ml-dev-config"
HOME, LOC_ACCT, REGION = "555566667777", "210987654321", "eu-central-1"
LOC = "loc-eu-central-1-a"
STATUS_BUS = f"arn:aws:events:eu-west-1:{HOME}:event-bus/ml-dev-modelctl-status"
OUTPUTS = {
    "FoundationVersion": FOUNDATION_VERSION,
    "LocationRoleArn": f"arn:aws:iam::{LOC_ACCT}:role/ml-dev-modelctl-{REGION}-location",
    "StatusDeliveryRoleArn": f"arn:aws:iam::{LOC_ACCT}:role/ml-dev-modelctl-{REGION}-status",
    "SigningKeyArn": f"arn:aws:kms:{REGION}:{LOC_ACCT}:key/1111",
    "ArtifactBucketName": "art",
    "IoBucketName": "io",
    "ImagesRepositoryName": "ml-dev-modelctl-images",
    "ArtifactsKeyArn": f"arn:aws:kms:{REGION}:{LOC_ACCT}:key/2222",
    "IoKeyArn": f"arn:aws:kms:{REGION}:{LOC_ACCT}:key/3333",
    "EcrKeyArn": f"arn:aws:kms:{REGION}:{LOC_ACCT}:key/4444",
}


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 11, 12, 21, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        return self.now


class FakePorts:
    def __init__(self) -> None:
        self.key = ec.generate_private_key(ec.SECP256R1())
        self.der = self.key.public_key().public_bytes(
            serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo
        )
        self.stack: str | None = None  # None, CREATE_IN_PROGRESS, CREATE_COMPLETE, ...
        self.templates: list[str] = []
        self.staged: set[str] = set()
        self.calls: list[str] = []
        self.policy: dict[str, Any] | None = None
        self.agent: dict[str, Any] = {"probe": {"healthy": True, "checks": {}}}
        self.deny_location_role = False
        self.agent_unreachable = False

    def satellite_manager(self, payload: dict[str, Any]) -> dict[str, Any]:
        step = payload["step"]
        self.calls.append(step)
        assert payload["tenant_id"] == "PLATFORM" and payload["account_id"] == LOC_ACCT
        if step == "lookup":
            return {"status": "complete", "s3_prefix_list_id": "pl-6ea54007"}
        if step == "stage_code":
            assert payload["code_bucket"] == f"ml-dev-artifacts-{LOC_ACCT}-eu-central-1"
            self.staged.update(payload["keys"])
            return {"status": "complete", "staged": list(payload["keys"])}
        if step == "apply":
            body = payload["template_body"]
            if self.stack is None or (self.templates and self.templates[-1] != body):
                self.templates.append(body)
                self.stack = "IN_PROGRESS"
                return {"status": "in_progress", "stack_status": "CREATE_IN_PROGRESS"}
            if self.stack == "IN_PROGRESS":
                self.stack = "COMPLETE"
                return {"status": "in_progress", "stack_status": "CREATE_IN_PROGRESS"}
            with_code = '"AgentFunction"' in body
            outputs = {**OUTPUTS}
            if with_code:
                outputs |= {
                    "AgentFunctionName": "ml-dev-modelctl-agent",
                    "GatewayFunctionName": "ml-dev-modelctl-gateway",
                }
            return {"status": "complete", "stack_status": "CREATE_COMPLETE", "outputs": outputs}
        if step == "delete":
            if self.stack == "DELETING":
                self.stack = None
                return {"status": "complete", "stack_status": "DELETE_COMPLETE"}
            self.stack = "DELETING"
            return {"status": "in_progress", "stack_status": "DELETE_IN_PROGRESS"}
        raise AssertionError(step)

    def manager_credentials(self, identity: str | None) -> dict[str, str]:
        assert identity in ("system.locations", None)
        if identity is None:
            return {"aws_access_key_id": "manager-bare"}
        return {"aws_access_key_id": "manager", "identity": identity}

    def location_credentials(self, request, manager) -> dict[str, str]:  # noqa: ANN001
        assert manager["aws_access_key_id"] == "manager"
        assert request.role_arn == OUTPUTS["LocationRoleArn"]
        assert dict(request.tags)["medialake:location"] == LOC
        if self.deny_location_role:
            raise AccessDenied("not authorized")
        return {"aws_access_key_id": "location"}

    def invoke_agent(self, credentials, region, function, payload):  # noqa: ANN001, ANN201
        assert credentials == {"aws_access_key_id": "location"} and region == REGION
        if self.agent_unreachable:
            raise TimeoutError("agent unreachable")
        return {"ok": True, "result": self.agent[payload["operation"]]}

    def try_assume(self, manager, kwargs) -> str:  # noqa: ANN001
        """A model of the location role's trust (statement 1)."""
        tags = {t["Key"]: t["Value"] for t in kwargs["Tags"]}
        ok = (
            manager.get("identity") is not None
            and kwargs.get("ExternalId", "").startswith("wrong") is False
            and set(tags) == {"medialake:deployment", "medialake:location", "medialake:operation"}
            and tags["medialake:deployment"] == "ml-dev"
            and tags["medialake:location"] == LOC
            and tags["medialake:operation"]
            in ("apply", "remove", "probe", "resync", "cleanupLocation")
        )
        return "allowed" if ok else "refused"

    def manager_attempt(self, identity: str) -> str:
        return "allowed" if identity.startswith("system.") else "refused"

    def session_denied(self, manager, kwargs, region, gateway) -> bool:  # noqa: ANN001
        return gateway == "ml-dev-modelctl-gateway"

    def public_key(self, credentials, region, key_arn) -> bytes:  # noqa: ANN001
        assert key_arn == OUTPUTS["SigningKeyArn"]
        return self.der

    def set_status_bus_policy(self, policy):  # noqa: ANN001, ANN201
        self.policy = policy

    def publish_code(self) -> dict[str, str]:
        return {
            "agent": "layers/modelctl/location-code/agent/" + "a" * 64 + ".zip",
            "gateway": "layers/modelctl/location-code/gateway/" + "b" * 64 + ".zip",
        }

    def home_invoker_role_arn(self) -> str:
        return f"arn:aws:iam::{HOME}:role/ml-dev-models-async-worker"


@pytest.fixture
def world(monkeypatch) -> Iterator[dict[str, Any]]:
    for k, v in {
        "AWS_DEFAULT_REGION": "eu-west-1",
        "AWS_ACCESS_KEY_ID": "testing",
        "AWS_SECRET_ACCESS_KEY": "testing",
    }.items():
        monkeypatch.setenv(k, v)
    with mock_aws():
        client = boto3.client("dynamodb", region_name="eu-west-1")
        client.create_table(**create_table_kwargs(RUNTIME))
        client.update_time_to_live(
            TableName=RUNTIME, TimeToLiveSpecification=TABLE_DEFINITION["TimeToLiveSpecification"]
        )
        client.create_table(
            TableName=CONFIG,
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        satellite = {
            "PK": "TENANT#PLATFORM",
            "SK": f"SATELLITE#region#{REGION}#account#{LOC_ACCT}",
            "satellite_id": "sat-1",
            "tenant_id": "PLATFORM",
            "region": REGION,
            "account_id": LOC_ACCT,
            "status": "active",
            "provisioning_role_arn": f"arn:aws:iam::{LOC_ACCT}:role/m2-dev-MediaLakeTrustRole",
            "external_id": "satellite-external-id-0123456789abcdef",
        }
        boto3.resource("dynamodb", region_name="eu-west-1").Table(CONFIG).put_item(Item=satellite)
        table = RuntimeTable(RUNTIME, client=client)
        clock = Clock()
        plan = plan_attach(
            AttachRequest(location_id=LOC, satellite_id="sat-1", network_profile="managed"),
            satellite,
            actor="admin",
            now=clock.now,
        )
        table.attach_location(plan, satellite_table=CONFIG)
        satellites = SatelliteDirectory(CONFIG, client=client)
        ports = FakePorts()
        audit: list[tuple[str, dict]] = []
        worker = Worker(
            table=table,
            satellites=satellites,
            ports=ports,
            config=Config(
                prefix="ml",
                environment="dev",
                home_account=HOME,
                home_region="eu-west-1",
                status_bus_arn=STATUS_BUS,
                audit=lambda t, d: audit.append((t, dict(d))),
            ),
            clock=clock,
        )
        yield {
            "table": table,
            "satellites": satellites,
            "ports": ports,
            "worker": worker,
            "clock": clock,
            "audit": audit,
        }


def _run(world: dict[str, Any], ticks: int) -> LocationStatus:
    for _ in range(ticks):
        world["worker"].tick()
        world["clock"].now += timedelta(minutes=2)
    return world["table"].get_location(LOC).status


def _provision(world: dict[str, Any]) -> None:
    for _ in range(20):
        if _run(world, 1) == LocationStatus.ENABLED:
            return
    raise AssertionError(world["table"].get_location(LOC).foundation_progress)


def test_listing_includes_satellite_locations(world) -> None:
    ids = [loc.location_id for loc in world["table"].list_locations()]
    assert LOC in ids


def test_provisioning_reaches_enabled(world) -> None:
    _provision(world)
    ports, table = world["ports"], world["table"]
    assert ports.calls[:2] == ["lookup", "apply"] and "stage_code" in ports.calls
    # Two templates were applied: the base, then the same foundation with code.
    assert len(ports.templates) == 2
    assert '"AgentFunction"' not in ports.templates[0] and '"AgentFunction"' in ports.templates[1]
    assert set(ports.staged) == set(ports.publish_code().values())
    ext = world["satellites"].get("sat-1")["model_runtime"]
    assert ext["location_role_arn"] == OUTPUTS["LocationRoleArn"]
    assert ext["agent_id"] == "ml-dev-modelctl-agent"
    assert ext["signing_key_fingerprints"] == [fingerprint(ports.der)]
    assert table.signing_pins(LOC) == {fingerprint(ports.der): ports.der}
    (st,) = ports.policy["Statement"]
    assert st["Principal"] == {"AWS": OUTPUTS["StatusDeliveryRoleArn"]}
    location = table.get_location(LOC)
    assert location.foundation_version == FOUNDATION_VERSION
    assert location.health["status"] == "healthy"
    assert ("ModelLocationEnabled", {"location_id": LOC, "from": "probing"}) in world["audit"]


def test_an_unhealthy_probe_degrades_and_recovers(world) -> None:
    _provision(world)
    ports = world["ports"]
    ports.agent["probe"] = {"healthy": False, "checks": {"gateway": {"ok": False}}}
    world["clock"].now += timedelta(minutes=6)
    assert _run(world, 1) == LocationStatus.DEGRADED
    ports.agent["probe"] = {"healthy": True, "checks": {}}
    world["clock"].now += timedelta(minutes=6)
    assert _run(world, 1) == LocationStatus.ENABLED


def test_probes_wait_five_minutes(world) -> None:
    _provision(world)
    before = world["table"].get_location(LOC).foundation_progress["probed_at"]
    _run(world, 1)  # two minutes later
    assert world["table"].get_location(LOC).foundation_progress["probed_at"] == before


def test_a_probe_that_changes_no_status_keeps_the_record_version(world) -> None:
    """Found live in a gate run: two writes per probe made every preview that read the
    location stale within minutes. Health is not what a preview binds; status is."""
    _provision(world)
    table = world["table"]
    before = table.get_location(LOC)
    world["clock"].now += timedelta(minutes=6)
    assert _run(world, 1) == LocationStatus.ENABLED
    after = table.get_location(LOC)
    assert after.record_version == before.record_version
    assert after.foundation_progress["probed_at"] != before.foundation_progress["probed_at"]
    assert after.health["probedAt"] == after.foundation_progress["probed_at"]
    # A status change still bumps it.
    world["ports"].agent["probe"] = {"healthy": False, "checks": {"gateway": {"ok": False}}}
    world["clock"].now += timedelta(minutes=6)
    assert _run(world, 1) == LocationStatus.DEGRADED
    assert table.get_location(LOC).record_version > after.record_version


def test_a_steady_probe_writes_only_what_the_worker_role_allows(world, monkeypatch) -> None:
    """The locations worker's role may PutItem a location, not UpdateItem it (found live:
    the first steady-probe write was AccessDenied)."""
    _provision(world)
    table = world["table"]

    def denied(**_kw):  # noqa: ANN003, ANN202
        raise AssertionError("the locations worker may not call UpdateItem")

    before = table.get_location(LOC).foundation_progress["probed_at"]
    monkeypatch.setattr(table.client, "update_item", denied)
    world["clock"].now += timedelta(minutes=6)
    assert _run(world, 1) == LocationStatus.ENABLED
    assert table.get_location(LOC).foundation_progress["probed_at"] != before  # it was stored


@pytest.mark.parametrize("status", ["decommissioning", "cleanup_pending"])
def test_a_decommissioning_location_still_runs_the_drivers_cleanup(world, status) -> None:
    """Found live in a gate run: a forced decommission handed its members' removal to
    the deploy worker, but the location was already decommissioning and every driver call
    was refused LOCATION_NOT_ENABLED, so the members stayed cleanup_pending."""
    _provision(world)
    table, worker, ports = world["table"], world["worker"], world["ports"]
    loc = table.get_location(LOC)
    loc = table.put_location(
        loc.model_copy(update={"status": LocationStatus(status)}),
        expected_record_version=loc.record_version,
    )
    ports.agent["driver"] = {"value": "done"}
    for method in ("drain", "delete", "observe", "delete_rows"):
        out = worker.run_driver(loc, {"method": method})
        assert out == {"value": "done"}, (method, out)
    for method in ("provision", "upgrade", "plan"):
        out = worker.run_driver(loc, {"method": method})
        assert out["error"]["code"] == "LOCATION_NOT_ENABLED", (method, out)


def test_a_recreated_home_role_is_repaired_by_a_trust_epoch_reapply(world) -> None:
    _provision(world)
    ports = world["ports"]
    ports.deny_location_role = True
    world["clock"].now += timedelta(minutes=6)
    assert _run(world, 1) == LocationStatus.DEGRADED
    progress = world["table"].get_location(LOC).foundation_progress
    assert progress["phase"] == "repair" and progress["trust_epoch"] == 1
    ports.deny_location_role = False
    for _ in range(5):
        if _run(world, 1) == LocationStatus.ENABLED:
            break
    assert world["table"].get_location(LOC).status == LocationStatus.ENABLED
    assert "ManagerE1" in ports.templates[-1]


def test_a_failed_foundation_stops_after_three_attempts(world) -> None:
    ports = world["ports"]
    original = ports.satellite_manager

    def failing(payload):  # noqa: ANN001, ANN202
        if payload["step"] == "apply":
            return {"status": "failed", "stack_status": "ROLLBACK_COMPLETE", "reason": "boom"}
        return original(payload)

    ports.satellite_manager = failing
    _run(world, 6)
    progress = world["table"].get_location(LOC).foundation_progress
    assert progress["phase"] == "failed" and progress["attempts"] == 3
    assert progress["reason"] == "boom"


def _decommission(world: dict[str, Any]) -> None:
    table = world["table"]
    current = table.get_location(LOC)
    table.put_location(
        current.model_copy(update={"status": LocationStatus.DECOMMISSIONING}),
        expected_record_version=current.record_version,
    )


def test_decommission_releases_the_satellite(world) -> None:
    _provision(world)
    world["ports"].agent["cleanupLocation"] = {"empty": True, "registryRows": 0}
    _decommission(world)
    for _ in range(6):
        if _run(world, 1) == LocationStatus.DECOMMISSIONED:
            break
    location = world["table"].get_location(LOC)
    assert location.status == LocationStatus.DECOMMISSIONED
    assert location.satellite_attachment == SatelliteAttachment.RELEASED
    assert "model_runtime" not in world["satellites"].get("sat-1")
    assert world["table"].signing_pins(LOC) == {}
    assert world["ports"].policy is None
    assert world["ports"].stack is None


def test_a_non_empty_registry_keeps_the_location_pending(world) -> None:
    _provision(world)
    world["ports"].agent["cleanupLocation"] = {"empty": False, "registryRows": 2}
    _decommission(world)
    assert _run(world, 3) == LocationStatus.CLEANUP_PENDING
    assert world["satellites"].get("sat-1")["model_runtime"]["location_id"] == LOC
    assert "delete" not in world["ports"].calls
    assert world["table"].signing_pins(LOC)


def test_an_unreachable_agent_keeps_the_location_pending(world) -> None:
    _provision(world)
    world["ports"].agent_unreachable = True
    _decommission(world)
    assert _run(world, 2) == LocationStatus.CLEANUP_PENDING
    assert "AGENT_UNREACHABLE" in world["table"].get_location(LOC).foundation_progress["reason"]


# ── verifier ─────────────────────────────────────────────────────────────────


def _signed(world: dict[str, Any], *, seq: int = 1, **over: Any) -> dict[str, Any]:
    envelope = {
        "detailType": "ModelLocationHealth",
        "accountId": LOC_ACCT,
        "region": REGION,
        "locationId": LOC,
        "entityKind": "LocationHealth",
        "entityId": LOC,
        "seq": seq,
        "desiredStateVersion": 0,
        "observedAt": "2026-11-12T21:00:00Z",
        "snapshot": {"status": "healthy"},
    }
    envelope.update(over.pop("envelope", {}))
    key = over.pop("key", world["ports"].key)
    signature = key.sign(envelope_digest(envelope), ec.ECDSA(utils.Prehashed(hashes.SHA256())))
    import base64

    der = world["ports"].der
    event = {
        "detail-type": "ModelLocationHealth",
        "account": LOC_ACCT,
        "region": REGION,
        "detail": {
            "envelope": envelope,
            "signature": base64.b64encode(signature).decode(),
            "keyFingerprint": fingerprint(der),
        },
    }
    event.update(over)
    return event


def _verifier(world: dict[str, Any]) -> tuple[Verifier, list, list]:
    audit: list = []
    metrics: list = []
    v = Verifier(
        table=world["table"],
        satellites=world["satellites"],
        verify=verify_digest_signature,
        audit=lambda t, d: audit.append((t, dict(d))),
        metric=lambda n, d: metrics.append((n, d)),
        clock=world["clock"],
    )
    return v, audit, metrics


def test_the_verifier_stores_newer_and_skips_older(world) -> None:
    _provision(world)
    v, _, metrics = _verifier(world)
    assert v.handle(_signed(world, seq=5))["stored"] is True
    assert v.handle(_signed(world, seq=5))["stored"] is False
    assert v.handle(_signed(world, seq=3))["stored"] is False
    assert v.handle(_signed(world, seq=6))["stored"] is True
    assert [m[0] for m in metrics] == [
        "StatusVerified",
        "StatusSkipped",
        "StatusSkipped",
        "StatusVerified",
    ]


@pytest.mark.parametrize(
    ("over", "code"),
    [
        ({"account": "999999999999"}, "ACCOUNT_MISMATCH"),
        ({"region": "us-east-1"}, "REGION_MISMATCH"),
        ({"envelope": {"locationId": "loc-unknown"}}, "UNKNOWN_LOCATION"),
        ({"detail-type": "ModelDeploymentObserved"}, "DETAIL_TYPE_MISMATCH"),
        ({"key": ec.generate_private_key(ec.SECP256R1())}, "BAD_SIGNATURE"),
    ],
)
def test_the_verifier_refuses_and_audits(world, over, code) -> None:
    _provision(world)
    v, audit, metrics = _verifier(world)
    assert v.handle(_signed(world, **over)) == {"verified": False, "code": code}
    assert audit[-1][0] == "ModelStatusRefused" and audit[-1][1]["code"] == code
    assert metrics[-2:] == [("StatusRefused", {"code": code}), ("StatusRefusals", None)]


def test_an_unpinned_key_is_refused_after_decommission(world) -> None:
    _provision(world)
    world["table"].unpin_signing_keys(LOC)
    v, _, _ = _verifier(world)
    assert v.handle(_signed(world))["code"] == "UNPINNED_KEY"


def test_event_detail_round_trips_through_json(world) -> None:
    _provision(world)
    v, _, _ = _verifier(world)
    event = json.loads(json.dumps(_signed(world, seq=9)))
    assert v.handle(event)["verified"] is True


def test_the_trust_selftest_reports_every_refusal(world) -> None:
    _provision(world)
    out = world["worker"].trust_selftest(world["table"].get_location(LOC))
    assert out["ok"] is True, out
    for name in (
        "wrong_external_id",
        "missing_operation_tag",
        "wrong_deployment_tag",
        "extra_tag_key",
        "replicate_image",
        "missing_source_identity",
        "malformed_source_identity",
    ):
        assert out[name] == "refused", name
    assert out["valid"] == "allowed"


def test_an_older_foundation_is_upgraded_with_its_code_restaged(world) -> None:
    _provision(world)
    ports, table = world["ports"], world["table"]
    old = table.get_location(LOC)
    table.put_location(
        old.model_copy(update={"foundation_version": "1.0.0"}),
        expected_record_version=old.record_version,
    )
    staged_before = ports.calls.count("stage_code")
    world["clock"].now += timedelta(minutes=10)
    for _ in range(6):
        _run(world, 1)
        if (table.get_location(LOC).foundation_progress or {}).get("phase") == "probe" and (
            table.get_location(LOC).foundation_version == FOUNDATION_VERSION
        ):
            break
    location = table.get_location(LOC)
    assert location.foundation_version == FOUNDATION_VERSION
    assert location.status == LocationStatus.ENABLED
    assert ports.calls.count("stage_code") == staged_before + 1
    assert any(a[0] == "ModelLocationUpgradeStarted" for a in world["audit"])


# ── regional artifacts ───────────────────────────────────────────


def _ready_artifact_set(table: RuntimeTable) -> None:
    from models.runtime.infra.runtime_table import _marshal, to_item
    from models.runtime.state.entities import (
        ArtifactBundle,
        ArtifactSet,
        FileReceipt,
        ImageBuild,
        ImageBuildReceipt,
    )
    from models.runtime.state.enums import ArtifactSetStatus, ImageBuildStatus

    digest = "sha256:" + "d" * 64
    art = ArtifactSet(
        installation_id="01JIID",
        version="1.0.0",
        profile="package",
        status=ArtifactSetStatus.READY,
        bundle=ArtifactBundle(
            bundle_digest="b" * 64,
            bundle_prefix="models/01JIID/1.0.0/bundles/sha256/" + "b" * 64 + "/",
            files=[
                FileReceipt(
                    path="w.bin",
                    sha256="e" * 64,
                    size=3,
                    s3_version_id="v1",
                    stored_checksum="Y2hr",
                )
            ],
            manifest_version_id="mv1",
        ),
        images={
            "sagemaker-serving-v1#amd64": ImageBuild(
                source_hash="s",
                image_digest=digest,
                image_uri=f"{HOME}.dkr.ecr.eu-west-1.amazonaws.com/ml-dev-modelctl-images@{digest}",
                status=ImageBuildStatus.READY,
                build_receipt=ImageBuildReceipt(
                    source_hash="s",
                    image_digest=digest,
                    image_uri="u",
                    tag="img-tag",
                    built_at=datetime(2026, 1, 1, tzinfo=UTC),
                ),
            )
        },
    )
    table.client.put_item(TableName=RUNTIME, Item=_marshal(to_item(art)))


def test_a_replica_is_copied_then_verified_by_the_agent(world) -> None:
    from models.runtime.state.enums import ArtifactReplicaStatus

    _provision(world)
    ports, table, worker = world["ports"], world["table"], world["worker"]
    _ready_artifact_set(table)
    started: list[dict[str, Any]] = []
    ports.start_replication = lambda req: started.append(req) or "build-1"
    ports.replication_status = lambda bid: "SUCCEEDED"
    digest = "sha256:" + "d" * 64
    ports.replication_result = lambda key: {
        "status": "replicated",
        "images": {"sagemaker-serving-v1#amd64": {"digest": digest}},
        "manifest": {"sha256": "b" * 64, "size": 90, "storedChecksum": "bWFu"},
        "seconds": 12.0,
    }
    location = table.get_location(LOC)
    replica = worker.replicate(location, "01JIID", "1.0.0", "package")
    assert replica.status == ArtifactReplicaStatus.REPLICATING
    (req,) = started
    assert req["destRepository"] == "ml-dev-modelctl-images"
    assert req["images"][0]["tag"] == "img-tag" and req["images"][0]["digest"] == digest
    assert req["locationRoleArn"] == OUTPUTS["LocationRoleArn"]
    # A second call while it runs starts nothing.
    worker.replicate(location, "01JIID", "1.0.0", "package")
    assert len(started) == 1
    seen: list[dict[str, Any]] = []
    agent = ports.invoke_agent

    def invoke(creds, region, fn, payload):  # noqa: ANN001, ANN202
        if payload["operation"] == "verifyReplica":
            seen.append(payload)
            return {
                "ok": True,
                "result": {
                    "images": {"sagemaker-serving-v1#amd64": f"ml-dev-modelctl-images@{digest}"},
                    "objects": {"w.bin": {"versionId": "lv1", "checksum": "Y2hr"}},
                    "bundleDigest": "b" * 64,
                    "verifiedAt": "2026-01-01T00:00:00Z",
                },
            }
        return agent(creds, region, fn, payload)

    ports.invoke_agent = invoke
    world["clock"].now += timedelta(minutes=10)
    _run(world, 1)
    got = table.get_replica("01JIID", "1.0.0", "package", LOC)
    assert got.status == ArtifactReplicaStatus.READY, got
    assert got.images["sagemaker-serving-v1#amd64"].ref.endswith(digest)
    assert [f["path"] for f in seen[0]["files"]] == ["w.bin", "_bundle.json"]
    assert any(a[0] == "ModelReplicaReady" for a in world["audit"])


def test_a_replica_another_writer_moved_is_not_an_error(world, caplog) -> None:
    """Found in a gate-run log check: a replica poll raced another writer and logged
    an ERROR for STATE_CONFLICT, though the replica was simply already past replicating."""
    import logging

    from models.runtime.errors import ErrorCode, StateError

    _provision(world)
    ports, table, worker = world["ports"], world["table"], world["worker"]
    _ready_artifact_set(table)
    ports.start_replication = lambda req: "build-1"
    worker.replicate(table.get_location(LOC), "01JIID", "1.0.0", "package")

    def moved(*_a, **_kw):  # noqa: ANN002, ANN003, ANN202
        raise StateError(ErrorCode.STATE_CONFLICT, "replica loc moved from replicating")

    worker._poll_replica = moved  # type: ignore[method-assign]
    world["clock"].now += timedelta(minutes=10)
    with caplog.at_level(logging.INFO):
        _run(world, 1)
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]


def test_a_failed_copy_fails_the_replica_and_can_be_started_again(world) -> None:
    from models.runtime.state.enums import ArtifactReplicaStatus

    _provision(world)
    ports, table, worker = world["ports"], world["table"], world["worker"]
    _ready_artifact_set(table)
    builds: list[str] = []
    ports.start_replication = lambda req: builds.append(req["runId"]) or f"b{len(builds)}"
    ports.replication_status = lambda bid: "FAILED"
    ports.replication_result = lambda key: {"status": "failed", "code": "AccessDenied"}
    location = table.get_location(LOC)
    worker.replicate(location, "01JIID", "1.0.0", "package")
    world["clock"].now += timedelta(minutes=10)
    _run(world, 1)
    got = table.get_replica("01JIID", "1.0.0", "package", LOC)
    assert got.status == ArtifactReplicaStatus.FAILED and got.error_code == "AccessDenied"
    again = worker.replicate(table.get_location(LOC), "01JIID", "1.0.0", "package")
    assert again.status == ArtifactReplicaStatus.REPLICATING and len(builds) == 2


def test_quota_check_asks_the_agent_and_refuses_a_disabled_location(world) -> None:
    _provision(world)
    table, worker, ports = world["table"], world["worker"], world["ports"]
    ports.agent["quotaCheck"] = {"quotas": [{"instanceType": "ml.g5.2xlarge", "ok": True}]}
    loc = table.get_location(LOC)
    assert worker.quota_check(loc, ["ml.g5.2xlarge"]) == ports.agent["quotaCheck"]
    off = table.put_location(
        loc.model_copy(update={"status": LocationStatus.DISABLED}),
        expected_record_version=loc.record_version,
    )
    assert worker.quota_check(off, ["ml.g5.2xlarge"])["error"]["code"] == "LOCATION_NOT_ENABLED"


@pytest.mark.parametrize(
    ("rehashed", "status"),
    [("e" * 64, "ready"), (None, "failed"), ("f" * 64, "failed")],
)
def test_a_multipart_file_must_be_rehashed_in_the_location(world, rehashed, status) -> None:
    """A multipart object's S3 checksum is composite, so the replicator's full
    re-hash of the location's copy must equal the digest the build recorded."""
    from models.runtime.infra.runtime_table import _marshal, to_item
    from models.runtime.state.entities import FileReceipt
    from models.runtime.state.enums import ArtifactReplicaStatus

    _provision(world)
    ports, table, worker = world["ports"], world["table"], world["worker"]
    _ready_artifact_set(table)
    art = table.get_artifact_set("01JIID", "1.0.0", "package")
    multipart = FileReceipt(
        path="w.bin",
        sha256="e" * 64,
        size=3,
        s3_version_id="v1",
        part_count=3,
        stored_checksum="Y2hr-3",
    )
    art = art.model_copy(update={"bundle": art.bundle.model_copy(update={"files": [multipart]})})
    table.client.put_item(TableName=RUNTIME, Item=_marshal(to_item(art)))
    ports.start_replication = lambda req: "build-1"
    ports.replication_status = lambda bid: "SUCCEEDED"
    digest = "sha256:" + "d" * 64
    landed = {"versionId": "lv1", "checksum": "Y2hr-3"}
    if rehashed:
        landed["rehashedSha256"] = rehashed
    ports.replication_result = lambda key: {
        "status": "replicated",
        "images": {"sagemaker-serving-v1#amd64": {"digest": digest}},
        "objects": {"w.bin": landed},
        "manifest": {"sha256": "b" * 64, "size": 90, "storedChecksum": "bWFu"},
    }
    agent = ports.invoke_agent

    def invoke(creds, region, fn, payload):  # noqa: ANN001, ANN202
        if payload["operation"] == "verifyReplica":
            return {
                "ok": True,
                "result": {
                    "images": {"sagemaker-serving-v1#amd64": f"ml-dev-modelctl-images@{digest}"},
                    "objects": {"w.bin": {"versionId": "lv1", "checksum": "Y2hr-3"}},
                    "bundleDigest": "b" * 64,
                    "verifiedAt": "2026-01-01T00:00:00Z",
                },
            }
        return agent(creds, region, fn, payload)

    ports.invoke_agent = invoke
    worker.replicate(table.get_location(LOC), "01JIID", "1.0.0", "package")
    world["clock"].now += timedelta(minutes=10)
    _run(world, 1)
    got = table.get_replica("01JIID", "1.0.0", "package", LOC)
    assert got.status == ArtifactReplicaStatus(status), got
    if status == "failed":
        assert got.error_code == "REPLICA_CHECKSUM_MISMATCH"
