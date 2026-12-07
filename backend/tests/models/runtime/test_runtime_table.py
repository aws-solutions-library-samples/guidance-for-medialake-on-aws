"""The ``models-runtime`` table adapter against moto.

The table is created from:data:`TABLE_DEFINITION`, the same dict CDK uses,
so the indexes the tests query are the ones that ship. The fixtures bypass the placement
API (which accepts only ``single`` at home) to exercise the data layer directly.
"""

from __future__ import annotations

import hashlib
from collections.abc import Iterator
from datetime import timedelta

import boto3
import pytest
from moto import mock_aws

from models.runtime.errors import ErrorCode, PreviewError, SourceConflictError, StateError
from models.runtime.infra.runtime_table import (
    InstallRequest,
    RemovalOutcome,
    RuntimeTable,
    _marshal,
    deploykey_pk,
    source_pk,
    to_item,
)
from models.runtime.infra.table_schema import (
    INDEX_PROJECTIONS,
    MAX_INCLUDE_ATTRIBUTES,
    RECONCILE_FIELDS,
    STATUS_INDEX,
    TABLE_DEFINITION,
    TTL_ATTRIBUTE,
    create_table_kwargs,
)
from models.runtime.state.entities import Deployment, ImageBuild, Model
from models.runtime.state.enums import (
    DeploymentStatus,
    ItemKind,
    LocationStatus,
    ModelStatus,
    PreviewOperation,
    VersionStatus,
)
from models.runtime.state.identity import new_id
from models.runtime.state.preview import EvaluationSnapshot, PreviewRequest, evaluate_preview

from . import state_builders as b

TABLE = "ml-dev-models-runtime"


@pytest.fixture()
def table(monkeypatch: pytest.MonkeyPatch) -> Iterator[RuntimeTable]:
    for k, v in {
        "AWS_DEFAULT_REGION": "eu-west-1",
        "AWS_ACCESS_KEY_ID": "testing",
        "AWS_SECRET_ACCESS_KEY": "testing",
    }.items():
        monkeypatch.setenv(k, v)
    with mock_aws():
        client = boto3.client("dynamodb", region_name="eu-west-1")
        client.create_table(**create_table_kwargs(TABLE))
        client.update_time_to_live(
            TableName=TABLE, TimeToLiveSpecification=TABLE_DEFINITION["TimeToLiveSpecification"]
        )
        repo = RuntimeTable(TABLE, client=client)
        repo.put_location(b.home(), expected_record_version=None)
        yield repo


def _digest(*parts: str) -> str:
    return hashlib.sha256("|".join(parts).encode()).hexdigest()


def _install(
    repo: RuntimeTable,
    *,
    key: str = "idem-1",
    model: Model | None = None,
    deployments: list[Deployment] | None = None,
    image_keys: tuple[str, ...] = (b.SM_IMAGE_KEY,),
    with_preview: bool = False,
):  # noqa: ANN202
    m = model or b.model()
    ds = deployments if deployments is not None else [b.deployment(m)]
    preview_id = None
    snapshot = None
    if with_preview:
        preview = evaluate_preview(
            PreviewRequest(
                PreviewOperation.INSTALL, source_key=m.source_key, placement=m.placement
            ),
            now=b.NOW,
            locations={"home": repo.get_location("home")},
        )
        repo.put_preview(preview)
        preview_id, snapshot = preview.preview_id, preview.snapshot
    req = InstallRequest(
        idempotency_key=key,
        payload_digest=_digest(m.source_key, key),
        model=m,
        version=b.version(m.installation_id),
        artifact_sets=[b.artifact_set(m.installation_id, *image_keys)],
        deployments=ds,
        rollout=b.rollout(m, preview_id=preview_id or new_id(at=b.NOW)),
        now=b.NOW,
        preview_id=preview_id,
        preview_snapshot=snapshot,
    )
    return m, req, repo.install(req)


def _code(fn) -> ErrorCode:  # noqa: ANN001
    with pytest.raises((StateError, PreviewError)) as exc:
        fn()
    return exc.value.code


# ---------------------------------------------------------------------------
# Table definition
# ---------------------------------------------------------------------------


def test_table_definition_has_exactly_the_design_indexes() -> None:
    gsis = {g["IndexName"]: g for g in TABLE_DEFINITION["GlobalSecondaryIndexes"]}
    assert set(gsis) == {
        "status-index",
        "endpoint-index",
        "location-index",
        "satellite-attachment-index",
    }
    keys = {
        n: [(k["AttributeName"], k["KeyType"]) for k in g["KeySchema"]] for n, g in gsis.items()
    }
    assert keys["status-index"] == [("status_key", "HASH"), ("deadline_at", "RANGE")]
    assert keys["endpoint-index"] == [("endpoint_name", "HASH")]
    assert keys["location-index"] == [("location_id", "HASH"), ("item_kind", "RANGE")]
    assert keys["satellite-attachment-index"] == [("attached_satellite_ref", "HASH")]
    assert TABLE_DEFINITION["TimeToLiveSpecification"]["AttributeName"] == TTL_ATTRIBUTE
    assert sum(len(v) for v in INDEX_PROJECTIONS.values()) <= 100  # DynamoDB's limit


def test_every_include_projection_fits_dynamodb_limits() -> None:
    """CloudFormation refuses an INCLUDE projection with more than 20 non-key attributes
    (found live: a gate-run deploy failed early validation); moto does not check."""
    included = 0
    for gsi in TABLE_DEFINITION["GlobalSecondaryIndexes"]:
        projection = gsi["Projection"]
        needed = INDEX_PROJECTIONS[gsi["IndexName"]]
        if projection["ProjectionType"] == "INCLUDE":
            assert len(projection["NonKeyAttributes"]) <= MAX_INCLUDE_ATTRIBUTES, gsi["IndexName"]
            assert set(projection["NonKeyAttributes"]) == set(needed)
            included += len(projection["NonKeyAttributes"])
        else:
            # Only an index that cannot fit its fields falls back to ALL.
            assert projection == {"ProjectionType": "ALL"}
            assert len(needed) > MAX_INCLUDE_ATTRIBUTES, gsi["IndexName"]
    assert included <= 100


def test_gsi_projections_carry_what_reconcile_needs(table: RuntimeTable) -> None:
    m, _, res = _install(table)
    did = res.deployment_ids[0]
    table.transition_deployment(
        m.installation_id,
        did,
        expected=[DeploymentStatus.READY],
        to=DeploymentStatus.DRAINING,
        now=b.NOW,
        deadline_at=b.NOW + timedelta(minutes=30),
    )
    rows = table.due(ItemKind.DEPLOYMENT, "draining", now=b.NOW + timedelta(hours=1))
    assert len(rows) == 1
    row = rows[0]
    for f in (
        "installation_id",
        "deployment_id",
        "driver_id",
        "driver_version",
        "location_id",
        "profile",
        "physical_names",
        "status",
        "item_kind",
        "deadline_at",
        "image_key",
    ):
        assert f in row, f
    assert not table.due(ItemKind.DEPLOYMENT, "draining", now=b.NOW)  # not yet due
    # the endpoint event path finds the Deployment without a scan
    name = table.get_deployment(m.installation_id, did).endpoint_name
    hit = table.deployment_for_endpoint(name)
    assert hit["deployment_id"] == did and hit["installation_id"] == m.installation_id
    # every reconcile field the status-index projects is in its definition
    assert set(INDEX_PROJECTIONS[STATUS_INDEX]) == set(RECONCILE_FIELDS) - {"deadline_at"}
    # open Rollouts are indexed by deadline; the install Rollout is running
    assert table.due(ItemKind.ROLLOUT, "running", now=b.NOW + timedelta(hours=9))


# ---------------------------------------------------------------------------
# Install
# ---------------------------------------------------------------------------


def test_install_writes_every_item_in_one_transaction(table: RuntimeTable) -> None:
    m, req, res = _install(table, with_preview=True)
    part = table.read_model(m.installation_id)
    assert part.model.installation_id == m.installation_id
    assert [v.version for v in part.versions] == [b.VERSION]
    assert len(part.artifact_sets) == 1 and len(part.rollouts) == 1
    assert [d.deployment_id for d in part.deployments] == list(res.deployment_ids)
    assert table.get_source(m.source_key).installation_id == m.installation_id
    d = part.deployments[0]
    assert table.get_deploy_key(
        m.installation_id, "home", d.profile, d.driver_id
    ).deployment_id == (d.deployment_id)
    preview = table.get_preview(req.preview_id)
    assert preview.status == "consumed" and preview.consumed_by == "idem-1"
    assert table.get_request("idem-1", "install").result["installation_id"] == m.installation_id


def test_install_replay_returns_the_same_result_and_reuse_is_409(table: RuntimeTable) -> None:
    m, req, first = _install(table)
    again = table.install(req)
    assert again.replayed and again.installation_id == first.installation_id
    assert again.deployment_ids == first.deployment_ids and again.rollout_id == first.rollout_id
    other = InstallRequest(**{**req.__dict__, "payload_digest": "different"})
    assert _code(lambda: table.install(other)) == ErrorCode.IDEMPOTENCY_KEY_REUSED


def test_conflicting_source_returns_the_existing_installation(table: RuntimeTable) -> None:
    m, _, _ = _install(table)
    with pytest.raises(SourceConflictError) as exc:
        _install(table, key="idem-2")  # same sourceKey, new installation ID
    assert exc.value.code == ErrorCode.SOURCE_CONFLICT
    assert exc.value.existing_installation_id == m.installation_id


def test_install_refuses_a_deployment_whose_image_key_the_artifact_set_lacks(
    table: RuntimeTable,
) -> None:
    m = b.model()
    code = _code(
        lambda: _install(
            table, model=m, deployments=[b.fake_deployment(m)], image_keys=(b.SM_IMAGE_KEY,)
        )
    )
    assert code == ErrorCode.IMAGE_CONTRACT_MISMATCH


def test_install_rechecks_the_bound_location_version(table: RuntimeTable) -> None:
    m = b.model()
    preview = evaluate_preview(
        PreviewRequest(PreviewOperation.INSTALL, source_key=m.source_key, placement=m.placement),
        now=b.NOW,
        locations={"home": table.get_location("home")},
    )
    table.put_preview(preview)
    table.put_location(table.get_location("home"), expected_record_version=1)  # drift
    req = InstallRequest(
        idempotency_key="k",
        payload_digest="d",
        model=m,
        version=b.version(m.installation_id),
        artifact_sets=[b.artifact_set(m.installation_id, b.SM_IMAGE_KEY)],
        deployments=[b.deployment(m)],
        rollout=b.rollout(m, preview_id=preview.preview_id),
        now=b.NOW,
        preview_id=preview.preview_id,
        preview_snapshot=preview.snapshot,
    )
    assert _code(lambda: table.install(req)) == ErrorCode.PREVIEW_STALE
    assert table.get_model(m.installation_id) is None  # nothing was written


# ---------------------------------------------------------------------------
# item 3: one Version on two drivers at home
# ---------------------------------------------------------------------------


def test_one_version_two_deployments_share_one_bundle_and_one_catalog_row(
    table: RuntimeTable,
) -> None:
    m = b.model()
    sm = b.deployment(m)
    fake = b.fake_deployment(m)
    _install(table, model=m, deployments=[sm], image_keys=(b.SM_IMAGE_KEY,))
    token = table.get_model(m.installation_id).version_token
    table.add_deployment(
        fake,
        expected_version_token=token,
        now=b.NOW,
        image_build=ImageBuild(source_hash="e" * 64, image_uri="local://fake", status="ready"),
    )
    part = table.read_model(m.installation_id)
    assert len(part.artifact_sets) == 1  # one ArtifactSet per Version × profile
    artset = part.artifact_sets[0]
    assert set(artset.images) == {b.SM_IMAGE_KEY, b.FAKE_IMAGE_KEY}  # one bundle, two images
    by_driver = {d.driver_id: d for d in part.deployments}
    assert by_driver["sagemaker-async"].image_key == b.SM_IMAGE_KEY
    assert by_driver["fake-local"].image_key == b.FAKE_IMAGE_KEY
    assert {d.current_version for d in part.deployments} == {b.VERSION}
    for d in part.deployments:
        assert d.image_key in artset.images  # each selects its own image from the one set
    rows = table.catalog_at("home")
    assert len(rows) == 1
    assert rows[0]["provider_model_id"] == m.provider_model_id
    assert {x["driver_id"] for x in rows[0]["deployments"]} == {"sagemaker-async", "fake-local"}
    # and the location matrix lists both Deployments
    assert len(table.at_location("home", ItemKind.DEPLOYMENT)) == 2


def test_add_deployment_refuses_a_held_slot_and_a_stale_token(table: RuntimeTable) -> None:
    m, _, _ = _install(table)
    token = table.get_model(m.installation_id).version_token
    assert (
        _code(
            lambda: table.add_deployment(b.deployment(m), expected_version_token=token, now=b.NOW)
        )
        == ErrorCode.DEPLOYMENT_EXISTS
    )
    assert (
        _code(
            lambda: table.add_deployment(
                b.fake_deployment(m), expected_version_token="old", now=b.NOW
            )
        )
        == ErrorCode.VERSION_TOKEN_STALE
    )


# ---------------------------------------------------------------------------
# item 17: removal, DEPLOYKEY and re-add
# ---------------------------------------------------------------------------


def _drain(table: RuntimeTable, m: Model, did: str) -> None:
    table.transition_deployment(
        m.installation_id,
        did,
        expected=[DeploymentStatus.READY],
        to=DeploymentStatus.DRAINING,
        now=b.NOW,
        deadline_at=b.NOW + timedelta(minutes=45),
    )


def test_removal_releases_deploykey_only_while_it_holds_the_deployment(table: RuntimeTable) -> None:
    m, _, res = _install(table)
    did = res.deployment_ids[0]
    _drain(table, m, did)
    out = table.finalize_removal(
        m.installation_id, did, outcome=RemovalOutcome.VERIFIED, now=b.NOW, removed_by="admin"
    )
    assert out.released_deploy_key is True
    tomb = table.get_deployment(m.installation_id, did)
    assert tomb.status == DeploymentStatus.REMOVED and tomb.removed_at == b.NOW
    assert tomb.physical_names  # the tombstone keeps its names for audit
    assert table.get_deploy_key(m.installation_id, "home", b.PROFILE, b.SM_DRIVER) is None
    assert not table.with_status(ItemKind.DEPLOYMENT, "removed")  # no deadline → not due

    # re-add: a new deploymentId (and so new physical names) takes the slot
    token = table.get_model(m.installation_id).version_token
    again = b.deployment(m)
    assert again.deployment_id != did and again.endpoint_name != tomb.endpoint_name
    table.add_deployment(again, expected_version_token=token, now=b.NOW)
    held = table.get_deploy_key(m.installation_id, "home", b.PROFILE, b.SM_DRIVER)
    assert held.deployment_id == again.deployment_id

    # removing a Deployment whose slot another one holds never deletes that key
    stale = Deployment.model_validate(
        {**tomb.model_dump(), "deployment_id": new_id(), "status": "draining", "removed_at": None}
    )
    # (an orphan row written directly, as a half-finished earlier removal would leave it)
    table.client.put_item(TableName=table.table_name, Item=_marshal(to_item(stale)))
    out = table.finalize_removal(
        m.installation_id, stale.deployment_id, outcome=RemovalOutcome.VERIFIED, now=b.NOW
    )
    assert out.released_deploy_key is False
    assert table.get_deploy_key(
        m.installation_id, "home", b.PROFILE, b.SM_DRIVER
    ).deployment_id == (again.deployment_id)


def test_unverified_cleanup_is_pending_and_keeps_deploykey(table: RuntimeTable) -> None:
    m, _, res = _install(table)
    did = res.deployment_ids[0]
    _drain(table, m, did)
    out = table.finalize_removal(
        m.installation_id, did, outcome=RemovalOutcome.UNVERIFIED, now=b.NOW
    )
    assert out.deployment.status == DeploymentStatus.CLEANUP_PENDING
    assert out.deployment.error_code == "CLEANUP_UNVERIFIED"
    assert out.deployment.deadline_at == b.NOW + timedelta(hours=1)
    assert table.get_deploy_key(m.installation_id, "home", b.PROFILE, b.SM_DRIVER) is not None
    assert table.due(ItemKind.DEPLOYMENT, "cleanup_pending", now=b.NOW + timedelta(hours=2))


def test_deadline_cleanup_ends_failed_and_keeps_deploykey(table: RuntimeTable) -> None:
    m = b.model()
    d = b.deployment(m, status=DeploymentStatus.PROVISIONING)
    _install(table, model=m, deployments=[d])
    out = table.finalize_removal(
        m.installation_id, d.deployment_id, outcome=RemovalOutcome.DEADLINE_CLEANUP, now=b.NOW
    )
    assert out.deployment.status == DeploymentStatus.FAILED
    assert out.deployment.error_code == "ROLLOUT_DEADLINE_EXCEEDED"
    assert out.deployment.deadline_at is None and out.released_deploy_key is False
    held = table.get_deploy_key(m.installation_id, "home", b.PROFILE, b.SM_DRIVER)
    assert held.deployment_id == d.deployment_id
    # a ready Deployment is never deleted by the deadline path
    m2 = b.model(model_id="other-model")
    _, _, res2 = _install(table, key="idem-2", model=m2)
    assert (
        _code(
            lambda: table.finalize_removal(
                m2.installation_id,
                res2.deployment_ids[0],
                outcome=RemovalOutcome.DEADLINE_CLEANUP,
                now=b.NOW,
            )
        )
        == ErrorCode.STATE_CONFLICT
    )


def test_cleanup_abandoned_keeps_deploykey_and_the_source_item(table: RuntimeTable) -> None:
    m, _, res = _install(table)
    did = res.deployment_ids[0]
    _drain(table, m, did)
    table.finalize_removal(m.installation_id, did, outcome=RemovalOutcome.UNVERIFIED, now=b.NOW)
    abandoned = table.abandon_cleanup(
        m.installation_id, did, now=b.NOW, reason="audited break-glass"
    )
    assert abandoned.status == DeploymentStatus.CLEANUP_ABANDONED
    assert abandoned.error_code == "CLEANUP_ABANDONED" and abandoned.deadline_at is None
    # never retried automatically: no deadline, so never due
    assert not table.due(ItemKind.DEPLOYMENT, "cleanup_abandoned", now=b.NOW + timedelta(days=30))
    assert table.get_deploy_key(m.installation_id, "home", b.PROFILE, b.SM_DRIVER) is not None
    # uninstall cannot finish, so the source item stays
    table.begin_uninstall(
        m.installation_id,
        expected_version_token=table.get_model(m.installation_id).version_token,
        now=b.NOW,
    )
    assert _code(lambda: table.finalize_uninstall(m.installation_id, now=b.NOW)) == (
        ErrorCode.UNINSTALL_BLOCKED
    )
    assert table.get_source(m.source_key).installation_id == m.installation_id
    # and a removal attempt cannot turn it into a tombstone
    assert (
        _code(
            lambda: table.finalize_removal(
                m.installation_id, did, outcome=RemovalOutcome.VERIFIED, now=b.NOW
            )
        )
        == ErrorCode.STATE_CONFLICT
    )


# ---------------------------------------------------------------------------
# Delete-version and uninstall
# ---------------------------------------------------------------------------


def test_delete_version_is_in_use_while_any_deployment_uses_it(table: RuntimeTable) -> None:
    m = b.model()
    sm = b.deployment(m)
    _install(table, model=m, deployments=[sm])
    token = table.get_model(m.installation_id).version_token
    fake = b.fake_deployment(m, current_version=None, desired_version=b.VERSION)
    table.add_deployment(
        fake,
        expected_version_token=token,
        now=b.NOW,
        image_build=ImageBuild(source_hash="e" * 64, status="ready"),
    )
    assert _code(lambda: table.begin_delete_version(m.installation_id, b.VERSION, now=b.NOW)) == (
        ErrorCode.VERSION_IN_USE
    )
    # remove the sagemaker one; the fake one still has it as desired
    _drain(table, m, sm.deployment_id)
    table.finalize_removal(
        m.installation_id, sm.deployment_id, outcome=RemovalOutcome.VERIFIED, now=b.NOW
    )
    assert _code(lambda: table.begin_delete_version(m.installation_id, b.VERSION, now=b.NOW)) == (
        ErrorCode.VERSION_IN_USE
    )
    _drain(table, m, fake.deployment_id)
    table.finalize_removal(
        m.installation_id, fake.deployment_id, outcome=RemovalOutcome.VERIFIED, now=b.NOW
    )
    # the install Rollout is still open, but it only returns to this version on upgrade
    table.begin_delete_version(m.installation_id, b.VERSION, now=b.NOW)
    assert table.read_model(m.installation_id).versions[0].status == VersionStatus.REMOVING


def test_open_upgrade_rollout_blocks_delete_of_its_from_version(table: RuntimeTable) -> None:
    m, _, res = _install(table)
    up = b.rollout(m, operation="upgrade", from_version="0.9.0", to_version=b.VERSION)
    table.put_new(up)
    _drain(table, m, res.deployment_ids[0])
    table.finalize_removal(
        m.installation_id, res.deployment_ids[0], outcome=RemovalOutcome.VERIFIED, now=b.NOW
    )
    assert _code(lambda: table.begin_delete_version(m.installation_id, b.VERSION, now=b.NOW)) == (
        ErrorCode.VERSION_IN_USE
    )


def test_uninstall_waits_for_every_deployment(table: RuntimeTable) -> None:
    m = b.model()
    sm = b.deployment(m)
    _install(table, model=m, deployments=[sm])
    fake = b.fake_deployment(m)
    table.add_deployment(
        fake,
        expected_version_token=table.get_model(m.installation_id).version_token,
        now=b.NOW,
        image_build=ImageBuild(source_hash="e" * 64, status="ready"),
    )
    token = table.get_model(m.installation_id).version_token
    table.begin_uninstall(m.installation_id, expected_version_token=token, now=b.NOW)
    assert table.get_model(m.installation_id).aggregate_status == ModelStatus.REMOVING

    for d in (sm, fake):
        assert _code(lambda: table.finalize_uninstall(m.installation_id, now=b.NOW)) == (
            ErrorCode.UNINSTALL_BLOCKED
        )
        _drain(table, m, d.deployment_id)
        table.finalize_removal(
            m.installation_id, d.deployment_id, outcome=RemovalOutcome.VERIFIED, now=b.NOW
        )
    # every Deployment is a tombstone, but the Version still blocks
    assert _code(lambda: table.finalize_uninstall(m.installation_id, now=b.NOW)) == (
        ErrorCode.UNINSTALL_BLOCKED
    )
    table.begin_delete_version(m.installation_id, b.VERSION, now=b.NOW)
    table.mark_version_removed(m.installation_id, b.VERSION, now=b.NOW)
    final = table.finalize_uninstall(m.installation_id, now=b.NOW)
    assert final.aggregate_status == ModelStatus.REMOVED  # the audit tombstone stays
    assert table.get_source(m.source_key) is None
    # a later install of the same source is a new installation
    m2 = b.model()
    _, _, res = _install(table, key="idem-new", model=m2)
    assert res.installation_id == m2.installation_id != m.installation_id
    # and the old request token still replays its original tombstone
    assert table.get_request("idem-1", "install").result["installation_id"] == m.installation_id


# ---------------------------------------------------------------------------
# Previews
# ---------------------------------------------------------------------------


def _preview(table: RuntimeTable, m: Model):  # noqa: ANN202
    p = evaluate_preview(
        PreviewRequest(
            PreviewOperation.UPGRADE, installation_id=m.installation_id, target_version="2.0.0"
        ),
        now=b.NOW,
        locations={"home": table.get_location("home")},
        model=m,
        version=b.version(m.installation_id),
    )
    table.put_preview(p)
    return p


def test_preview_is_consumed_once(table: RuntimeTable) -> None:
    m, _, _ = _install(table)
    m = table.get_model(m.installation_id)
    p = _preview(table, m)

    def consume(
        key: str,
        *,
        current: EvaluationSnapshot | None = None,
        at=b.NOW,
        op=PreviewOperation.UPGRADE,
        iid=None,
    ):  # noqa: ANN001, ANN202
        return table.consume_preview(
            p.preview_id,
            operation=op,
            installation_id=iid or m.installation_id,
            idempotency_key=key,
            current=current or p.snapshot,
            now=at,
        )

    stale = p.snapshot.model_copy(update={"version_token": "rotated"})
    assert _code(lambda: consume("k1", current=stale)) == ErrorCode.PREVIEW_STALE
    assert _code(lambda: consume("k1", op=PreviewOperation.INSTALL)) == ErrorCode.PREVIEW_MISMATCH
    assert _code(lambda: consume("k1", iid=new_id())) == ErrorCode.PREVIEW_MISMATCH
    used = consume("k1")
    assert used.preview.status == "consumed" and used.preview.consumed_by == "k1"
    assert consume("k1").replay is True
    assert _code(lambda: consume("k2")) == ErrorCode.PREVIEW_CONSUMED


def test_preview_expiry_while_retained_and_after_ttl_deletion(table: RuntimeTable) -> None:
    m, _, _ = _install(table)
    m = table.get_model(m.installation_id)
    p = _preview(table, m)
    late = p.expires_at + timedelta(seconds=1)
    assert (
        _code(
            lambda: table.consume_preview(
                p.preview_id,
                operation=PreviewOperation.UPGRADE,
                installation_id=m.installation_id,
                idempotency_key="k",
                current=p.snapshot,
                now=late,
            )
        )
        == ErrorCode.PREVIEW_EXPIRED
    )
    stored = table.get_preview(p.preview_id)
    assert stored.status_at(late) == "expired" and stored.status == "applicable"
    # DynamoDB TTL deletes it at expires_at + 7 days; the ULID still dates it
    table.client.delete_item(
        TableName=table.table_name,
        Key={"PK": {"S": f"PREVIEW#{p.preview_id}"}, "SK": {"S": "PREVIEW"}},
    )
    assert (
        _code(
            lambda: table.consume_preview(
                p.preview_id,
                operation=PreviewOperation.UPGRADE,
                installation_id=m.installation_id,
                idempotency_key="k",
                current=p.snapshot,
                now=late + timedelta(days=8),
            )
        )
        == ErrorCode.PREVIEW_EXPIRED
    )
    unknown = new_id(at=late)
    assert (
        _code(
            lambda: table.consume_preview(
                unknown,
                operation=PreviewOperation.UPGRADE,
                installation_id=m.installation_id,
                idempotency_key="k",
                current=p.snapshot,
                now=late,
            )
        )
        == ErrorCode.PREVIEW_NOT_FOUND
    )
    item = table.client.get_item(
        TableName=table.table_name, Key={"PK": {"S": "LOCATION#home"}, "SK": {"S": "LOCATION"}}
    )["Item"]
    assert "ttl" not in item  # only previews and request tokens expire


def test_stored_preview_carries_ttl_at_expiry_plus_seven_days(table: RuntimeTable) -> None:
    m, _, _ = _install(table)
    p = _preview(table, table.get_model(m.installation_id))
    raw = table.client.get_item(
        TableName=table.table_name,
        Key={"PK": {"S": f"PREVIEW#{p.preview_id}"}, "SK": {"S": "PREVIEW"}},
    )["Item"]
    assert int(raw[TTL_ATTRIBUTE]["N"]) == int((p.expires_at + timedelta(days=7)).timestamp())


# ---------------------------------------------------------------------------
# Lock, locations, aggregate status
# ---------------------------------------------------------------------------


def test_model_lock_is_exclusive_until_released_or_expired(table: RuntimeTable) -> None:
    m, _, _ = _install(table)
    iid = m.installation_id
    table.acquire_lock(iid, "worker-a", now=b.NOW, ttl=timedelta(minutes=5))
    table.acquire_lock(iid, "worker-a", now=b.NOW, ttl=timedelta(minutes=5))  # re-entrant
    assert _code(
        lambda: table.acquire_lock(iid, "worker-b", now=b.NOW, ttl=timedelta(minutes=5))
    ) == (ErrorCode.MODEL_LOCKED)
    assert _code(lambda: table.release_lock(iid, "worker-b")) == ErrorCode.MODEL_LOCKED
    table.acquire_lock(iid, "worker-b", now=b.NOW + timedelta(minutes=6), ttl=timedelta(minutes=5))
    table.release_lock(iid, "worker-b")
    table.acquire_lock(iid, "worker-c", now=b.NOW, ttl=timedelta(minutes=5))
    assert table.read_model(iid).lock.owner == "worker-c"


def test_location_record_version_is_optimistic(table: RuntimeTable) -> None:
    loc = table.get_location("home")
    assert loc.record_version == 1
    updated = table.put_location(
        loc.model_copy(update={"cost_tier": "premium"}), expected_record_version=1
    )
    assert updated.record_version == 2
    assert _code(lambda: table.put_location(loc, expected_record_version=1)) == (
        ErrorCode.RECORD_VERSION_CONFLICT
    )
    assert _code(lambda: table.put_location(loc, expected_record_version=None)) == (
        ErrorCode.RECORD_VERSION_CONFLICT
    )


def test_aggregate_status_is_derived_and_stored(table: RuntimeTable) -> None:
    m, _, res = _install(table)
    assert table.refresh_aggregate_status(m.installation_id, now=b.NOW) == ModelStatus.READY
    assert table.with_status(ItemKind.MODEL, "ready") == []  # no deadline → not in status-index
    stuck = b.rollout(m, operation="upgrade", status="rollback_failed", deadline_at=None)
    rollout_id = table.read_model(m.installation_id).rollouts[0].rollout_id
    # close the install Rollout first: only one may be open
    table.client.update_item(
        TableName=table.table_name,
        Key={"PK": {"S": f"MODEL#{m.installation_id}"}, "SK": {"S": f"ROLLOUT#{rollout_id}"}},
        UpdateExpression="SET #s = :c, status_key = :k REMOVE deadline_at",
        ExpressionAttributeNames={"#s": "status"},
        ExpressionAttributeValues={":c": {"S": "completed"}, ":k": {"S": "rollout#completed"}},
    )
    table.put_new(stuck)
    assert table.refresh_aggregate_status(m.installation_id, now=b.NOW) == ModelStatus.DEGRADED
    assert table.get_model(m.installation_id).aggregate_status == ModelStatus.DEGRADED


def test_keys_are_the_design_keys(table: RuntimeTable) -> None:
    m, _, res = _install(table)
    d = table.get_deployment(m.installation_id, res.deployment_ids[0])
    assert source_pk(m.source_key).startswith("SOURCE#")
    assert deploykey_pk(m.installation_id, "home", d.profile, d.driver_id).startswith("DEPLOYKEY#")
    sks = sorted(
        i["SK"]["S"]
        for i in table.client.query(
            TableName=table.table_name,
            KeyConditionExpression="PK = :pk",
            ExpressionAttributeValues={":pk": {"S": f"MODEL#{m.installation_id}"}},
        )["Items"]
    )
    assert sks[0] == f"ARTSET#{b.VERSION}#{b.PROFILE}"
    assert f"DEPLOYMENT#{d.deployment_id}" in sks and "MODEL" in sks
    assert f"VERSION#{b.VERSION}" in sks and any(s.startswith("ROLLOUT#") for s in sks)


# ---------------------------------------------------------------------------
# Location rules on the table
# ---------------------------------------------------------------------------


def test_list_locations_returns_what_the_table_holds(table: RuntimeTable) -> None:
    assert [loc.location_id for loc in table.list_locations()] == ["home"]


def test_home_is_not_disabled_while_a_deployment_uses_it(table: RuntimeTable) -> None:
    m, _, res = _install(table)
    did = res.deployment_ids[0]
    assert _code(
        lambda: table.set_location_status(
            "home", LocationStatus.DISABLED, expected_record_version=1
        )
    ) == (ErrorCode.LOCATION_IN_USE)
    assert table.get_location("home").status == LocationStatus.ENABLED
    # cleanup_pending still holds resources at home: still in use
    _drain(table, m, did)
    table.finalize_removal(m.installation_id, did, outcome=RemovalOutcome.UNVERIFIED, now=b.NOW)
    assert _code(
        lambda: table.set_location_status(
            "home", LocationStatus.DISABLED, expected_record_version=1
        )
    ) == (ErrorCode.LOCATION_IN_USE)
    # once the Deployment is a removed tombstone, home may be disabled (record version bumps)
    table.finalize_removal(m.installation_id, did, outcome=RemovalOutcome.VERIFIED, now=b.NOW)
    disabled = table.set_location_status("home", LocationStatus.DISABLED, expected_record_version=1)
    assert disabled.status == LocationStatus.DISABLED and disabled.record_version == 2
    assert table.get_location("home").status == LocationStatus.DISABLED


@pytest.mark.parametrize(
    "to",
    [
        LocationStatus.DECOMMISSIONING,
        LocationStatus.CLEANUP_PENDING,
        LocationStatus.CLEANUP_ABANDONED,
        LocationStatus.DECOMMISSIONED,
    ],
    ids=str,
)
def test_home_can_never_be_decommissioned(table: RuntimeTable, to: LocationStatus) -> None:
    assert _code(lambda: table.set_location_status("home", to, expected_record_version=1)) == (
        ErrorCode.LOCATION_PROTECTED
    )
    assert table.get_location("home").record_version == 1


def test_location_status_change_needs_an_existing_location(table: RuntimeTable) -> None:
    assert _code(
        lambda: table.set_location_status(
            "loc-nowhere", LocationStatus.DISABLED, expected_record_version=1
        )
    ) == (ErrorCode.NOT_FOUND)


def test_set_model_desired_version_keeps_the_descriptor_in_step(table: RuntimeTable) -> None:
    """``descriptor.desired_version`` mirrors ``Model.desired_version``."""
    m, _req, _res = _install(table)
    table.client.update_item(
        TableName=table.table_name,
        Key={"PK": {"S": f"MODEL#{m.installation_id}"}, "SK": {"S": "MODEL"}},
        UpdateExpression="SET #d = :d",
        ExpressionAttributeNames={"#d": "descriptor"},
        ExpressionAttributeValues={
            ":d": {
                "M": {
                    "desired_version": {"S": b.VERSION},
                    "catalog": {"M": {"trust": {"S": "tested"}}},
                }
            }
        },
    )
    updated = table.set_model_desired_version(m.installation_id, "9.9.9", now=b.NOW)
    assert updated.desired_version == "9.9.9"
    assert updated.descriptor["desired_version"] == "9.9.9"
    assert updated.descriptor["catalog"] == {"trust": "tested"}


def test_physical_names_written_by_update_reach_the_endpoint_index(table: RuntimeTable) -> None:
    """Gate-run regression: names are written after create, by an update; the
    endpoint state event path must still find the Deployment through endpoint-index."""
    m, _req, res = _install(table)
    (did,) = res.deployment_ids
    d = table.get_deployment(m.installation_id, did)
    table.transition_deployment(
        m.installation_id,
        did,
        expected=(d.status,),
        to=d.status,
        now=b.NOW,
        set_fields={"physical_names": {"endpointName": "m2-dev-model-late-name-0123456789"}},
    )
    hit = table.deployment_for_endpoint("m2-dev-model-late-name-0123456789")
    assert hit is not None and hit["deployment_id"] == did


def test_a_lambda_container_function_name_reaches_the_endpoint_index(table: RuntimeTable) -> None:
    """live check: the orphan report found the function's Deployment by name."""
    m, _req, res = _install(table)
    (did,) = res.deployment_ids
    d = table.get_deployment(m.installation_id, did)
    name = "m2-dev-model-audio-stub-echo-server-d550fab82d"
    table.transition_deployment(
        m.installation_id,
        did,
        expected=(d.status,),
        to=d.status,
        now=b.NOW,
        set_fields={"physical_names": {"functionName": name, "logGroupName": f"{name}-logs"}},
    )
    hit = table.deployment_for_endpoint(name)
    assert hit is not None and hit["deployment_id"] == did
    assert table.get_deployment(m.installation_id, did).endpoint_name == name
