"""Pure domain rules of the runtime table.

No AWS: identity helpers, entity invariants, the placement gate, the preview
evaluator (``MIN_READY_VIOLATION``), the preview-use decision contract, the derived
aggregate status and the Rollout ``deadlineAt`` rule.
"""

from __future__ import annotations

from datetime import timedelta

import pytest
from pydantic import ValidationError

from models.runtime.errors import ErrorCode, PlacementError, PreviewError, StateError
from models.runtime.state.clock import parse_duration
from models.runtime.state.entities import (
    PREVIEW_TTL,
    Location,
    MemberEvaluation,
    PlacementPreview,
    Rollout,
    RolloutWave,
    rollout_deadline_at,
)
from models.runtime.state.enums import (
    DeploymentStatus,
    FailoverMode,
    LocationKind,
    LocationStatus,
    ModelStatus,
    PlacementStrategy,
    PreviewOperation,
    PreviewStatus,
    RolloutOperation,
    RolloutStatus,
    SatelliteAttachment,
)
from models.runtime.state.identity import (
    deploy_key_hash,
    hf_source_key,
    new_id,
    package_source_key,
    parse_source_key,
    provider_model_id,
    source_key_hash,
)
from models.runtime.state.placement import (
    FailoverPolicy,
    PlacementMember,
    PlacementPolicy,
    PlacementSelector,
    RolloutPolicy,
    RolloutWaveSpec,
)
from models.runtime.state.placement_rules import (
    freeze_resolution,
    installable_home_drivers,
    resolve_members,
    validate_placement,
)
from models.runtime.state.preview import (
    EvaluationSnapshot,
    PreviewRequest,
    check_preview_use,
    evaluate_preview,
)
from models.runtime.state.status import derive_model_status

from . import state_builders as b

# ---------------------------------------------------------------------------
# Identity
# ---------------------------------------------------------------------------


def test_source_keys_are_revision_profile_and_location_free() -> None:
    assert package_source_key("moss-transcribe-diarize-0-9b") == (
        "package:moss-transcribe-diarize-0-9b#default"
    )
    assert hf_source_key("black-forest-labs/FLUX.1-schnell", "fp16") == (
        "hf:black-forest-labs/FLUX.1-schnell#fp16"
    )
    with pytest.raises(StateError) as exc:
        hf_source_key("org/name@0123abcd")  # a revision never enters the key
    assert exc.value.code == ErrorCode.SOURCE_KEY_INVALID
    with pytest.raises(StateError):
        package_source_key("Bad Id")


def test_provider_model_id_is_stable_across_revisions_and_profiles() -> None:
    assert provider_model_id("hf:org/repo#default") == "huggingface/org/repo#default"
    assert provider_model_id("package:qwen25-05b#default") == "qwen25-05b"
    assert provider_model_id("package:qwen25-05b#fp16") == "qwen25-05b#fp16"
    assert parse_source_key("hf:org/repo#bf16")[1:] == ("org/repo", "bf16")


def test_uniqueness_hashes_are_deterministic_and_unambiguous() -> None:
    assert source_key_hash("package:a#default") == source_key_hash("package:a#default")
    # JSON-array encoding: moving a boundary changes the hash
    assert deploy_key_hash("I", "home", "a#b", "d") != deploy_key_hash("I", "home#a", "b", "d")


def test_model_provider_id_must_derive_from_the_source_key() -> None:
    m = b.model()
    with pytest.raises(ValidationError):
        type(m).model_validate({**m.model_dump(), "provider_model_id": "something-else"})


# ---------------------------------------------------------------------------
# Entity invariants
# ---------------------------------------------------------------------------


def test_failed_always_carries_an_error_code() -> None:
    m = b.model()
    d = b.deployment(m)
    with pytest.raises(ValidationError, match="error_code"):
        type(d).model_validate({**d.model_dump(), "status": "failed", "error_code": None})


def test_status_sets_are_closed() -> None:
    m = b.model()
    d = b.deployment(m)
    with pytest.raises(ValidationError):
        type(d).model_validate({**d.model_dump(), "status": "upgrading"})
    assert {s.value for s in RolloutStatus if s.is_open} == {
        "running",
        "baking",
        "aborting",
        "rolling_back",
        "rollback_failed",
    }
    assert {s.value for s in RolloutStatus if not s.is_open} == {
        "completed",
        "aborted",
        "rolled_back",
    }


def test_image_key_must_be_contract_and_architecture() -> None:
    m = b.model()
    d = b.deployment(m)
    with pytest.raises(ValidationError, match="imageKey"):
        type(d).model_validate({**d.model_dump(), "image_key": "sagemaker-serving-v1"})
    assert b.fake_deployment(m).image.contract == "test-local-v1"


def test_home_location_record_shape() -> None:
    assert b.home().kind == LocationKind.HOME
    with pytest.raises(ValidationError):
        Location(location_id="home", kind=LocationKind.SATELLITE)
    with pytest.raises(ValidationError):
        Location(
            location_id="home",
            kind=LocationKind.HOME,
            satellite_attachment=SatelliteAttachment.ATTACHED,
        )
    sat = Location(
        location_id="loc-eu-central-1-a",
        kind=LocationKind.SATELLITE,
        satellite_ref={"tenant_id": "PLATFORM", "satellite_id": "sat-1"},
        satellite_attachment=SatelliteAttachment.ATTACHED,
        attached_satellite_ref="PLATFORM#sat-1",
    )
    assert sat.attached_satellite_ref == "PLATFORM#sat-1"
    with pytest.raises(ValidationError, match="attached"):
        Location.model_validate(
            {**sat.model_dump(), "satellite_attachment": "released", "status": "decommissioned"}
        )


def test_preview_expiry_and_ttl_are_bound_to_creation() -> None:
    p = evaluate_preview(
        PreviewRequest(PreviewOperation.INSTALL, placement=b.single_home_policy()),
        now=b.NOW,
        locations={"home": b.home()},
    )
    assert p.expires_at == b.NOW + timedelta(hours=1)
    assert p.ttl == int((b.NOW + timedelta(hours=1, days=7)).timestamp())
    with pytest.raises(ValidationError, match="1h"):
        PlacementPreview.model_validate({**p.model_dump(), "expires_at": b.NOW})
    with pytest.raises(ValidationError, match="never stored"):
        PlacementPreview.model_validate({**p.model_dump(), "status": "expired"})


# ---------------------------------------------------------------------------
# Placement validation
# ---------------------------------------------------------------------------

_LOCS = {"home": b.home()}


def _validate(policy: PlacementPolicy) -> None:
    validate_placement(policy, resolve_members(policy, _LOCS.values()), locations=_LOCS)


def test_single_home_sagemaker_async_is_accepted() -> None:
    _validate(b.single_home_policy())


def test_follow_location_set_needs_a_selector() -> None:
    with pytest.raises(PlacementError) as exc:
        _validate(b.single_home_policy(follow_location_set=True))
    assert exc.value.code == ErrorCode.PLACEMENT_INVALID
    assert "selector" in exc.value.message


@pytest.mark.parametrize(
    "policy",
    [
        b.single_home_policy(members=[b.home_member(location_id="loc-eu-central-1-a")]),
        b.single_home_policy(
            members=[b.home_member(driver="fake-local", image_key=b.FAKE_IMAGE_KEY)]
        ),
        b.single_home_policy(members=[b.home_member(), b.home_member(profile="other")]),
    ],
    ids=["satellite", "fake", "two"],
)
def test_anything_but_single_home_is_unsupported(policy: PlacementPolicy) -> None:
    with pytest.raises(PlacementError) as exc:
        _validate(policy)
    assert exc.value.code == ErrorCode.PLACEMENT_UNSUPPORTED


def _lambda_home() -> tuple[dict, PlacementPolicy]:
    from models.runtime.state.entities import LocationDriver

    drivers = [
        LocationDriver(id="sagemaker-async", version_range=">=1 <2"),
        LocationDriver(id="lambda-container", version_range=">=1 <2"),
    ]
    member = b.home_member(driver="lambda-container", image_key="lambda-runtime-v1#arm64")
    return {"home": b.home(drivers=drivers)}, b.single_home_policy(members=[member])


@pytest.mark.parametrize("environment", ["dev", "prod", "Production"])
def test_accepted_lambda_container_is_installable_unflagged_single_home_only(
    environment: str,
) -> None:
    """Accepted at a gate review: an unflagged install, production names
    included, places on single-home ``lambda-container``; a second home member is still
    ``PLACEMENT_UNSUPPORTED``."""
    from models.runtime.driver_registry import load_registry

    from .paths import REAL_REGISTRY

    accepted = installable_home_drivers(load_registry(REAL_REGISTRY), environment, ())
    assert accepted == {"sagemaker-async", "lambda-container"}
    locs, policy = _lambda_home()
    validate_placement(policy, policy.members, locations=locs, accepted_home_drivers=accepted)
    two = b.single_home_policy(members=[*policy.members, b.home_member()])
    with pytest.raises(PlacementError) as exc:
        validate_placement(two, two.members, locations=locs, accepted_home_drivers=accepted)
    assert exc.value.code == ErrorCode.PLACEMENT_UNSUPPORTED


def test_a_driver_missing_from_the_accepted_set_is_driver_not_accepted() -> None:
    """The rule itself still holds for whatever is not installable here."""
    locs, policy = _lambda_home()
    with pytest.raises(PlacementError) as exc:
        validate_placement(
            policy, policy.members, locations=locs, accepted_home_drivers={"sagemaker-async"}
        )
    assert exc.value.code == ErrorCode.DRIVER_NOT_ACCEPTED


def test_home_must_enable_the_driver() -> None:
    locs = {"home": b.home(drivers=[])}
    policy = b.single_home_policy()
    with pytest.raises(PlacementError) as exc:
        validate_placement(policy, policy.members, locations=locs)
    assert exc.value.code == ErrorCode.PLACEMENT_UNSUPPORTED


def test_plan_deadline_pt24h_accepted_pt25h_refused() -> None:
    def with_deadline(plan: str, wave: str = "PT1H") -> PlacementPolicy:
        return b.single_home_policy(
            rollout=RolloutPolicy(
                waves=[RolloutWaveSpec(name="all", members="*", deadline=wave)], plan_deadline=plan
            )
        )

    _validate(with_deadline("PT24H"))
    _validate(with_deadline("P1D"))
    for refused in (with_deadline("PT25H"), with_deadline("PT8H", wave="PT9H")):
        with pytest.raises(PlacementError) as exc:
            _validate(refused)
        assert exc.value.code == ErrorCode.ROLLOUT_DEADLINE_INVALID
    assert RolloutPolicy().plan_deadline == "PT8H"
    with pytest.raises(ValueError):
        parse_duration("P1M")  # calendar-dependent units are refused


def test_full_schema_parses_from_phase_1() -> None:
    policy = PlacementPolicy.model_validate(
        {
            "policy_version": 3,
            "strategy": "active-passive",
            "members": [
                {
                    "location_id": "home",
                    "profile": "p",
                    "driver": "sagemaker-async",
                    "image_key": "sagemaker-serving-v1#amd64",
                    "role": "active",
                    "priority": 10,
                },
                {
                    "location_id": "loc-a",
                    "profile": "p",
                    "driver": "sagemaker-async",
                    "image_key": "sagemaker-serving-v1#amd64",
                    "role": "passive",
                    "priority": 5,
                },
            ],
            "min_ready": 1,
            "rollout": {
                "waves": [
                    {"name": "canary", "members": ["loc-a"], "bake": "PT30M", "deadline": "PT2H"},
                    {"name": "rest", "members": "*", "deadline": "PT4H"},
                ],
                "plan_deadline": "PT8H",
                "abort": {"max_failed_deployments": 1, "max_error_rate_pct": 5, "window": "PT15M"},
            },
            "failover": {"mode": "before-acceptance", "unhealthy_for": "PT2M"},
            "constraints": {
                "allowed_jurisdictions": ["EU"],
                "max_cross_region_transfer_gb_per_day": 50,
                "max_added_latency_ms": 200,
                "max_monthly_cost_usd": 2000,
            },
            "on_partial_failure": "rollback-all",
            "follow_location_set": False,
        }
    )
    assert policy.policy_version == 3
    with pytest.raises(PlacementError) as exc:
        _validate(policy)
    assert exc.value.code == ErrorCode.PLACEMENT_UNSUPPORTED


def test_selector_resolves_once_and_freezes() -> None:
    sat = Location(
        location_id="loc-eu-central-1-a",
        kind=LocationKind.SATELLITE,
        satellite_ref={"tenant_id": "PLATFORM", "satellite_id": "sat-1"},
        satellite_attachment=SatelliteAttachment.ATTACHED,
        attached_satellite_ref="PLATFORM#sat-1",
        status=LocationStatus.ENABLED,
        drivers=[{"id": "sagemaker-async", "version_range": ">=1 <2"}],
        residency={"jurisdictions": ["US"]},
    )
    policy = PlacementPolicy(
        selector=PlacementSelector(
            profile="package",
            image_key=b.SM_IMAGE_KEY,
            drivers=["sagemaker-async"],
            jurisdictions=["EU"],
        )
    )
    members = resolve_members(policy, [sat, b.home()])
    assert [m.location_id for m in members] == ["home"]
    frozen = freeze_resolution(policy, members, b.NOW)
    assert frozen.members == members and frozen.selector == policy.selector
    assert frozen.resolved_at == b.NOW
    preview = evaluate_preview(
        PreviewRequest(PreviewOperation.INSTALL, placement=policy),
        now=b.NOW,
        locations={"home": b.home(), sat.location_id: sat},
    )
    assert preview.status == PreviewStatus.APPLICABLE
    assert [m.location_id for m in preview.resolved_members] == ["home"]
    assert preview.resolved_at == b.NOW
    # a selector reads every location, so every one is bound
    assert set(preview.snapshot.record_versions) == {"LOCATION#home", f"LOCATION#{sat.location_id}"}


# ---------------------------------------------------------------------------
# Preview evaluator
# ---------------------------------------------------------------------------


def _two_member_model():  # noqa: ANN202
    members = [b.home_member(), b.home_member(profile="second")]
    return b.model(
        placement=b.single_home_policy(strategy=PlacementStrategy.ACTIVE_ACTIVE, members=members)
    )


def test_remove_deployment_below_min_ready_warns_min_ready_violation() -> None:
    m = _two_member_model()
    first = b.deployment(m)
    second = b.deployment(m, profile="second", status=DeploymentStatus.PROVISIONING)
    request = PreviewRequest(
        PreviewOperation.REMOVE_DEPLOYMENT,
        installation_id=m.installation_id,
        deployment_id=first.deployment_id,
    )
    p = evaluate_preview(request, now=b.NOW, locations=_LOCS, model=m, deployments=[first, second])
    assert p.status == PreviewStatus.APPLICABLE  # a warning, not a refusal
    assert p.warnings == [ErrorCode.MIN_READY_VIOLATION.value]
    # The frozen policy is what is left: one member, so a single placement.
    assert p.placement is not None and p.placement.strategy == PlacementStrategy.SINGLE
    assert [x.profile for x in p.placement.members] == ["second"]

    ready = second.model_copy(update={"status": DeploymentStatus.READY})
    p2 = evaluate_preview(request, now=b.NOW, locations=_LOCS, model=m, deployments=[first, ready])
    assert p2.warnings == []


def test_the_last_deployment_is_removed_by_uninstall() -> None:
    m = b.model()
    only = b.deployment(m)
    request = PreviewRequest(
        PreviewOperation.REMOVE_DEPLOYMENT,
        installation_id=m.installation_id,
        deployment_id=only.deployment_id,
    )
    p = evaluate_preview(request, now=b.NOW, locations=_LOCS, model=m, deployments=[only])
    assert p.status == PreviewStatus.REFUSED and p.refusal_code == "PLACEMENT_INVALID"


def test_open_rollout_refuses_gated_previews_except_rollback_failed_recovery() -> None:
    m = _two_member_model()
    running = b.rollout(m)
    d = b.deployment(m, created_by_rollout_id=running.rollout_id)
    other = b.deployment(m, profile="second")
    req = PreviewRequest(
        PreviewOperation.REMOVE_DEPLOYMENT,
        installation_id=m.installation_id,
        deployment_id=d.deployment_id,
    )
    p = evaluate_preview(
        req, now=b.NOW, locations=_LOCS, model=m, deployments=[d, other], rollouts=[running]
    )
    assert p.status == PreviewStatus.REFUSED and p.refusal_code == "ROLLOUT_IN_PROGRESS"
    failed = running.model_copy(
        update={"status": RolloutStatus.ROLLBACK_FAILED, "deadline_at": None}
    )
    p = evaluate_preview(
        req, now=b.NOW, locations=_LOCS, model=m, deployments=[d, other], rollouts=[failed]
    )
    assert p.status == PreviewStatus.APPLICABLE, p.refusal_message


def test_refusals_are_recorded_not_raised() -> None:
    p = evaluate_preview(
        PreviewRequest(
            PreviewOperation.INSTALL,
            placement=b.single_home_policy(
                members=[b.home_member(driver="fake-local", image_key=b.FAKE_IMAGE_KEY)]
            ),
        ),
        now=b.NOW,
        locations=_LOCS,
    )
    assert p.status == PreviewStatus.REFUSED and p.refusal_code == "PLACEMENT_UNSUPPORTED"
    m = b.model()
    p = evaluate_preview(
        PreviewRequest(PreviewOperation.FAILOVER, installation_id=m.installation_id),
        now=b.NOW,
        locations=_LOCS,
        model=m,
    )
    assert p.refusal_code == "FAILOVER_UNSUPPORTED"


def test_member_validate_refusal_refuses_the_preview() -> None:
    def refuse(member: PlacementMember) -> MemberEvaluation:
        return MemberEvaluation(
            member=member, accepted=False, refusal_code="IMAGE_CONTRACT_MISMATCH"
        )

    p = evaluate_preview(
        PreviewRequest(PreviewOperation.INSTALL, placement=b.single_home_policy()),
        now=b.NOW,
        locations=_LOCS,
        validate_member=refuse,
    )
    assert p.refusal_code == "IMAGE_CONTRACT_MISMATCH"
    assert len(p.member_results) == 1


# ---------------------------------------------------------------------------
# Preview use: the single-confirmation contract
# ---------------------------------------------------------------------------


def _upgrade_preview(**kw: object) -> tuple[PlacementPreview, EvaluationSnapshot]:
    m = b.model()
    p = evaluate_preview(
        PreviewRequest(
            PreviewOperation.UPGRADE, installation_id=m.installation_id, target_version="2.0.0"
        ),
        now=b.NOW,
        locations=_LOCS,
        model=m,
        version=b.version(m.installation_id),
        **kw,
    )
    assert p.status == PreviewStatus.APPLICABLE
    return p, p.snapshot.model_copy(deep=True)


def _use(p: PlacementPreview | None, current: EvaluationSnapshot, **kw: object):  # noqa: ANN202
    args = {
        "preview_id": p.preview_id if p else new_id(at=b.NOW),
        "operation": PreviewOperation.UPGRADE,
        "installation_id": p.installation_id if p else None,
        "idempotency_key": "key-1",
        "current": current,
        "now": b.NOW + timedelta(minutes=5),
    }
    args.update(kw)
    return check_preview_use(p, **args)


def _code(fn) -> ErrorCode:  # noqa: ANN001
    with pytest.raises(PreviewError) as exc:
        fn()
    return exc.value.code


def test_preview_contract() -> None:
    p, current = _upgrade_preview()
    assert _use(p, current).replay is False
    # expired while retained
    assert _code(lambda: _use(p, current, now=p.expires_at)) == ErrorCode.PREVIEW_EXPIRED
    # mismatch: another operation, or another installation
    assert (
        _code(lambda: _use(p, current, operation=PreviewOperation.INSTALL))
        == ErrorCode.PREVIEW_MISMATCH
    )
    assert _code(lambda: _use(p, current, installation_id=new_id())) == ErrorCode.PREVIEW_MISMATCH
    # stale: the version token, policy version or any bound record version drifted
    for drift in (
        {"version_token": "other"},
        {"policy_version": 2},
        {"record_versions": {**current.record_versions, "LOCATION#home": 2}},
        {"record_versions": {**current.record_versions, "VERSION#1.0.0": 9}},
    ):
        assert (
            _code(lambda d=drift: _use(p, current.model_copy(update=d))) == ErrorCode.PREVIEW_STALE
        )
    # consumed: the consuming key replays; any other key is PREVIEW_CONSUMED
    consumed = p.model_copy(update={"status": PreviewStatus.CONSUMED, "consumed_by": "key-1"})
    assert _use(consumed, current).replay is True
    assert (
        _code(lambda: _use(consumed, current, idempotency_key="key-2"))
        == ErrorCode.PREVIEW_CONSUMED
    )


def test_preview_after_ttl_deletion_is_decided_by_the_ulid_timestamp() -> None:
    old = new_id(at=b.NOW - PREVIEW_TTL - timedelta(seconds=1))
    fresh = new_id(at=b.NOW - timedelta(minutes=10))
    now_snapshot = EvaluationSnapshot()
    assert (
        _code(lambda: _use(None, now_snapshot, preview_id=old, now=b.NOW))
        == ErrorCode.PREVIEW_EXPIRED
    )
    assert (
        _code(lambda: _use(None, now_snapshot, preview_id=fresh, now=b.NOW))
        == ErrorCode.PREVIEW_NOT_FOUND
    )
    assert (
        _code(lambda: _use(None, now_snapshot, preview_id="not-a-ulid"))
        == ErrorCode.PREVIEW_NOT_FOUND
    )


def test_refused_preview_returns_its_recorded_refusal() -> None:
    p = evaluate_preview(
        PreviewRequest(
            PreviewOperation.INSTALL,
            placement=b.single_home_policy(
                members=[b.home_member(driver="fake-local", image_key=b.FAKE_IMAGE_KEY)]
            ),
        ),
        now=b.NOW,
        locations=_LOCS,
    )
    code = _code(
        lambda: _use(p, p.snapshot, operation=PreviewOperation.INSTALL, installation_id=None)
    )
    assert code == ErrorCode.PLACEMENT_UNSUPPORTED


# ---------------------------------------------------------------------------
# Aggregate status and the Rollout deadline rule
# ---------------------------------------------------------------------------


def _status(deployments, rollouts=(), min_ready=1, model_status=ModelStatus.READY):  # noqa: ANN001, ANN202
    return derive_model_status(
        model_status=model_status, min_ready=min_ready, deployments=deployments, rollouts=rollouts
    )


def test_aggregate_status_by_min_ready() -> None:
    m = b.model()
    ready = b.deployment(m)
    failed = b.fake_deployment(m, status=DeploymentStatus.FAILED)
    assert _status([ready, failed]) == ModelStatus.READY
    assert _status([ready, failed], min_ready=2) == ModelStatus.DEGRADED
    assert _status([failed]) == ModelStatus.UNAVAILABLE
    assert _status([]) == ModelStatus.UNAVAILABLE
    assert _status([ready], model_status=ModelStatus.REMOVING) == ModelStatus.REMOVING
    assert _status([], rollouts=[b.rollout(m)]) == ModelStatus.INSTALLING
    assert _status([ready], rollouts=[b.rollout(m, operation=RolloutOperation.UPGRADE)]) == (
        ModelStatus.UPGRADING
    )


def test_rollback_failed_forces_degraded_or_unavailable() -> None:
    m = b.model()
    stuck = b.rollout(m, operation=RolloutOperation.UPGRADE, status=RolloutStatus.ROLLBACK_FAILED)
    ready = b.deployment(m)
    # one ready Deployment meets minReady=1, but rollback_failed never reports ready/upgrading
    assert _status([ready], rollouts=[stuck]) == ModelStatus.DEGRADED
    assert _status([b.deployment(m, status=DeploymentStatus.FAILED)], rollouts=[stuck]) == (
        ModelStatus.UNAVAILABLE
    )
    closed = b.rollout(m, operation=RolloutOperation.UPGRADE, status=RolloutStatus.ROLLED_BACK)
    assert _status([ready], rollouts=[closed]) == ModelStatus.READY


def test_rollout_deadline_at_rule() -> None:
    m = b.model()
    r = b.rollout(m).model_copy(
        update={
            "plan_deadline": "PT3H",
            "waves": [
                RolloutWave(name="canary", members=["home"], deadline="PT2H", started_at=b.NOW),
                RolloutWave(name="rest", members=["home"], deadline="PT2H"),
            ],
        }
    )
    r = Rollout.model_validate(r.model_dump())
    assert rollout_deadline_at(r) == b.NOW + timedelta(hours=2)  # the wave bound wins
    later = Rollout.model_validate(
        {
            **r.model_dump(),
            "current_wave": 1,
            "waves": [
                r.waves[0].model_dump(),
                {**r.waves[1].model_dump(), "started_at": b.NOW + timedelta(hours=2)},
            ],
        }
    )
    assert rollout_deadline_at(later) == b.NOW + timedelta(hours=3)  # the plan bound wins
    aborting = later.model_copy(update={"status": RolloutStatus.ABORTING})
    with pytest.raises(ValueError):
        rollout_deadline_at(aborting)
    bound = b.NOW + timedelta(hours=5)
    assert rollout_deadline_at(aborting, state_bound=bound) == bound
    for status in (RolloutStatus.ROLLBACK_FAILED, RolloutStatus.COMPLETED):
        assert rollout_deadline_at(later.model_copy(update={"status": status})) is None
    with pytest.raises(ValidationError, match="no deadline_at"):
        Rollout.model_validate({**later.model_dump(), "status": "rollback_failed"})


def _satellite(status: str = "enabled", drivers: tuple[str, ...] = ("sagemaker-async",)):  # noqa: ANN202
    from models.runtime.state.entities import Location, LocationDriver, SatelliteRef
    from models.runtime.state.enums import LocationKind, LocationStatus, SatelliteAttachment

    return Location(
        location_id="loc-euc1",
        kind=LocationKind.SATELLITE,
        satellite_ref=SatelliteRef(tenant_id="PLATFORM", satellite_id="sat-1"),
        satellite_attachment=SatelliteAttachment.ATTACHED,
        attached_satellite_ref="PLATFORM#sat-1",
        status=LocationStatus(status),
        drivers=[LocationDriver(id=d, version_range=">=1 <2") for d in drivers],
    )


@pytest.mark.parametrize(
    ("location", "driver", "accepted"),
    [
        (lambda: _satellite(), "sagemaker-async", True),
        (lambda: _satellite(status="probing"), "sagemaker-async", False),
        (lambda: _satellite(drivers=()), "sagemaker-async", False),
        (lambda: _satellite(drivers=("lambda-container",)), "lambda-container", False),
    ],
)
def test_a_single_member_in_an_enabled_satellite_location(location, driver, accepted) -> None:  # noqa: ANN001
    loc = location()
    locations = {**_LOCS, loc.location_id: loc}
    policy = b.single_home_policy(
        members=[b.home_member(location_id=loc.location_id, driver=driver)]
    )
    if accepted:
        validate_placement(policy, resolve_members(policy, locations.values()), locations=locations)
        return
    with pytest.raises(PlacementError) as exc:
        validate_placement(policy, resolve_members(policy, locations.values()), locations=locations)
    assert exc.value.code == ErrorCode.PLACEMENT_UNSUPPORTED


def _two_member_locs():  # noqa: ANN202
    loc = _satellite()
    return {**_LOCS, loc.location_id: loc}


def _two(strategy: PlacementStrategy, *, passive: bool, **away: object) -> PlacementPolicy:
    from models.runtime.state.enums import DeploymentRole

    second = b.home_member(
        location_id="loc-euc1",
        role=DeploymentRole.PASSIVE if passive else DeploymentRole.ACTIVE,
        priority=1,
    ).model_copy(update=away)
    return b.single_home_policy(strategy=strategy, members=[b.home_member(), second])


@pytest.mark.parametrize(
    ("policy", "code"),
    [
        (lambda: _two(PlacementStrategy.ACTIVE_ACTIVE, passive=False), None),
        (lambda: _two(PlacementStrategy.ACTIVE_PASSIVE, passive=True), None),
        (lambda: _two(PlacementStrategy.ACTIVE_ACTIVE, passive=True), "PLACEMENT_INVALID"),
        (lambda: _two(PlacementStrategy.ACTIVE_PASSIVE, passive=False), "PLACEMENT_INVALID"),
        (
            lambda: b.single_home_policy(strategy=PlacementStrategy.ACTIVE_ACTIVE),
            "PLACEMENT_INVALID",
        ),
        (
            lambda: _two(PlacementStrategy.ACTIVE_ACTIVE, passive=False).model_copy(
                update={"min_ready": 3}
            ),
            "PLACEMENT_INVALID",
        ),
        (
            lambda: _two(PlacementStrategy.ACTIVE_ACTIVE, passive=False).model_copy(
                update={"failover": FailoverPolicy(mode=FailoverMode.BEFORE_ACCEPTANCE)}
            ),
            "PLACEMENT_INVALID",
        ),
        (
            lambda: _two(PlacementStrategy.ACTIVE_ACTIVE, passive=False, driver="lambda-container"),
            "PLACEMENT_UNSUPPORTED",
        ),
    ],
    ids=[
        "aa",
        "ap",
        "aa-passive",
        "ap-two-active",
        "aa-one",
        "minready",
        "aa-failover",
        "remote-lc",
    ],
)
def test_multi_member_strategies(policy, code) -> None:  # noqa: ANN001
    locations = _two_member_locs()
    pol = policy()
    members = resolve_members(pol, locations.values())
    if code is None:
        validate_placement(pol, members, locations=locations)
        return
    with pytest.raises(PlacementError) as exc:
        validate_placement(pol, members, locations=locations)
    assert exc.value.code.value == code
