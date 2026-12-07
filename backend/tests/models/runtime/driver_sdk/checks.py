"""The driver conformance checks, each a function of a :class:`ConformanceHarness`.

Every check raises :class:`ConformanceFailure` on a violation (and turns any unexpected
driver exception into one), so ``driver_conformance/broken_fakes.py`` can prove each check
fails for the reason it exists. :data:`CHECKS` lists them in the design's order; the failure
injection checks come last: capacity everywhere, and a delete the platform
accepts but never completes.
"""

from __future__ import annotations

from collections.abc import Callable
from datetime import timedelta

from models.runtime.drivers.base import (
    DeploymentRecord,
    DeploymentSpec,
    InvocationRequest,
    Observed,
    Plan,
    RuntimeDriver,
)
from models.runtime.errors import CapabilityRefusedError, DriverError, ErrorCode
from models.runtime.infra.runtime_table import RemovalOutcome, removal_outcome
from models.runtime.state.enums import DeploymentStatus

from .. import state_builders as b
from .fake_cloud import SimulatedHang
from .harness import ConformanceFailure, ConformanceHarness, expect, guard
from .table_support import runtime_table, seed_deployment

__all__ = ["CHECKS", "Check"]

Check = Callable[[ConformanceHarness], None]

ABSENT = Observed(phase="absent")
OTHER_DEPLOYMENT = "01JOTHERDEPLOYMENT"
REQUEST = InvocationRequest(input_location="s3://in/x.json", output_prefix="s3://out/prefix")


# ---------------------------------------------------------------------------
# helpers
# ---------------------------------------------------------------------------


def _install(
    h: ConformanceHarness, cloud: object, driver: RuntimeDriver, spec: DeploymentSpec | None = None
) -> tuple[DeploymentRecord, Plan]:
    spec = spec or h.spec()
    with guard("install (plan + provision)"):
        plan = driver.plan(spec, ABSENT, h.location)
        driver.provision(plan)
    return h.record(spec, plan), plan


def _row_keys(h: ConformanceHarness, cloud: object) -> set[tuple[str, str]]:
    return {(r.resource_type, r.physical_id) for r in h.registry_rows(cloud)}


def _registered(h: ConformanceHarness, cloud: object) -> set[str]:
    return {r.physical_id for r in h.registry_rows(cloud)}


def _no_orphans(h: ConformanceHarness, cloud: object, when: str) -> None:
    orphans = h.resource_names(cloud) - _registered(h, cloud)
    expect(not orphans, f"{when}: resources exist without a registry row: {sorted(orphans)}")


def _rows_of(h: ConformanceHarness, cloud: object, deployment_id: str) -> list:
    return [r for r in h.registry_rows(cloud) if r.parent_entity_id == deployment_id]


# ---------------------------------------------------------------------------
# the checks (design order)
# ---------------------------------------------------------------------------


def check_plan_determinism(h: ConformanceHarness) -> None:
    spec = h.spec()
    with guard("plan"):
        a = h.driver(h.new_cloud()).plan(spec, ABSENT, h.location)
        b_ = h.driver(h.new_cloud()).plan(spec, ABSENT, h.location)
        same = h.driver(h.new_cloud())
        c1 = same.plan(spec, ABSENT, h.location)
        c2 = same.plan(spec, ABSENT, h.location)
        other = h.driver(h.new_cloud()).plan(
            h.spec(deployment_id=OTHER_DEPLOYMENT), ABSENT, h.location
        )
    expect(a == b_, "two driver instances plan the same Deployment differently")
    expect(c1 == c2, "one driver instance plans the same Deployment differently twice")
    expect(a.steps, "an absent Deployment plans no steps")
    orders = [s.order for s in a.steps]
    expect(orders == sorted(set(orders)), f"step orders are not strictly increasing: {orders}")
    prefix = f"{h.location.resource_prefix}-{h.location.environment}-model-"
    names = set(a.physical_names.values())
    for name in names:
        expect(name.startswith(prefix), f"{name} is outside the {prefix}* namespace (§7.3)")
    for step in a.steps:
        expect(step.physical_name in names, f"step {step.order} names an unplanned resource")
        if step.action == "create":
            expect(step.registry_type, f"create step {step.order} declares no registry type")
    expect(
        names.isdisjoint(other.physical_names.values()),
        "physical names do not differ per Deployment",
    )


def check_idempotent_provision(h: ConformanceHarness) -> None:
    cloud = h.new_cloud()
    driver = h.driver(cloud)
    spec = h.spec()
    with guard("provision"):
        plan = driver.plan(spec, ABSENT, h.location)
        first = driver.provision(plan)
    rows, resources = _row_keys(h, cloud), h.resource_names(cloud)
    planned = {s.physical_name for s in plan.steps if s.action == "create"}
    expect(set(first.created) == planned, f"first provision created {first.created}")
    with guard("second provision of the same plan"):
        second = driver.provision(plan)
    expect(not second.created and not second.registered, "a repeated provision created again")
    expect(
        sorted(second.already_present) == sorted(first.created),
        "a repeated provision did not report the existing resources",
    )
    expect(_row_keys(h, cloud) == rows, "a repeated provision changed the registry")
    expect(h.resource_names(cloud) == resources, "a repeated provision changed the resources")
    record = h.record(spec, plan)
    with guard("re-plan from observed"):
        replan = driver.plan(spec, driver.observe(record), h.location)
    expect(
        not [s for s in replan.steps if s.action == "create"],
        "a provisioned Deployment still plans creates",
    )


def _converged_after_resume(
    h: ConformanceHarness,
    operation: str,
    prepare: Callable[[RuntimeDriver], None],
    run: Callable[[RuntimeDriver], None],
) -> None:
    """Crash before every mutation ``run`` makes, resume on a fresh driver, compare.

    ``prepare`` brings a fresh cloud to the operation's starting state; ``run`` is the
    operation as a worker performs it. Each crash point gets its own cloud, the crash is
    followed by one ``run`` on a NEW driver instance (a new worker), and the result must
    equal an uncrashed run's registry rows and resources exactly.
    """
    clean = h.new_cloud()
    with guard(f"{operation} (uncrashed)"):
        prepare(h.driver(clean))
        start = h.mutations(clean)
        run(h.driver(clean))
    total = h.mutations(clean) - start
    expect(total > 0, f"{operation} made no cloud mutation")
    want_rows, want_resources = _row_keys(h, clean), h.resource_names(clean)
    for k in range(total):
        cloud = h.new_cloud()
        with guard(f"{operation} setup"):
            prepare(h.driver(cloud))
        h.crash_before_mutation(cloud, h.mutations(cloud) + k)
        try:
            with guard(f"{operation} before the crash at mutation {k}"):
                run(h.driver(cloud))
        except h.crash_type:
            pass
        else:
            raise ConformanceFailure(f"{operation}: no crash before mutation {k}")
        _no_orphans(h, cloud, f"{operation} crashed before mutation {k}")
        with guard(f"{operation} resumed after a crash before mutation {k}"):
            run(h.driver(cloud))
        expect(
            _row_keys(h, cloud) == want_rows and h.resource_names(cloud) == want_resources,
            f"{operation} resumed after a crash before mutation {k} did not converge: "
            f"rows {sorted(_row_keys(h, cloud) ^ want_rows)}, "
            f"resources {sorted(h.resource_names(cloud) ^ want_resources)}",
        )


def check_crash_resume(h: ConformanceHarness) -> None:
    spec = h.spec()
    with guard("plan"):
        names = h.driver(h.new_cloud()).plan(spec, ABSENT, h.location)
    record = h.record(spec, names)

    def nothing(_driver: RuntimeDriver) -> None:
        return None

    def provision(driver: RuntimeDriver) -> None:
        # A fresh worker reads what exists, re-plans and provisions (recovery).
        driver.provision(driver.plan(spec, driver.observe(record), h.location))

    def installed(driver: RuntimeDriver) -> None:
        driver.provision(driver.plan(spec, ABSENT, h.location))

    def delete(driver: RuntimeDriver) -> None:
        result = driver.delete(record)
        expect(
            not result.remaining_registry_rows,
            f"delete left registry rows: {result.remaining_registry_rows}",
        )

    _converged_after_resume(h, "provision", nothing, provision)
    _converged_after_resume(h, "delete", installed, delete)


def check_registry_before_create(h: ConformanceHarness) -> None:
    cloud = h.new_cloud(enforce_registration=False)
    driver = h.driver(cloud)
    before = len(h.events(cloud))
    with guard("provision"):
        plan = driver.plan(h.spec(), ABSENT, h.location)
        driver.provision(plan)
    events = h.events(cloud)[before:]
    for i, (op, name) in enumerate(events):
        if op == "create":
            expect(("register", name) in events[:i], f"{name} was created before it was registered")
    _no_orphans(h, cloud, "after provision")
    rows = {r.physical_id: r.resource_type for r in h.registry_rows(cloud)}
    for step in plan.steps:
        if step.action == "create":
            expect(
                rows.get(step.physical_name) == step.registry_type,
                f"{step.physical_name} is registered as {rows.get(step.physical_name)!r}, "
                f"not {step.registry_type!r}",
            )


def check_descriptor_shape(h: ConformanceHarness) -> None:
    cloud = h.new_cloud()
    driver = h.driver(cloud)
    spec = h.spec()
    record, _ = _install(h, cloud, driver, spec)
    with guard("build_descriptor"):
        d = driver.build_descriptor(record, driver.observe(record))
    expect(d.deployment_id == record.deployment_id, "descriptor names another Deployment")
    expect(d.location_id == record.location_id, "descriptor names another location")
    expect(d.driver_id == h.driver_id, f"descriptor driver is {d.driver_id}")
    expect(d.driver_version == record.driver_version, "descriptor driver version differs")
    expect(d.profile == record.profile_class, "descriptor profile differs")
    expect(d.version == spec.version, f"descriptor version is {d.version}, not {spec.version}")
    expect(d.image_key == record.image_key, "descriptor image key differs")
    caps = h.entry.capabilities.invocation
    expect(
        (d.mode == "sync" and caps.sync) or (d.mode == "async" and caps.async_),
        f"descriptor mode {d.mode} is not a mode the registry declares",
    )
    targets = [t for t in (d.endpoint_name, d.function_alias_arn) if t is not None]
    expect(len(targets) == 1, "a descriptor names exactly one endpoint or function alias")
    names = set(record.physical_names.values())
    if d.endpoint_name is not None:
        expect(
            d.endpoint_name in names,
            f"endpoint {d.endpoint_name!r} is not a recorded physical name (no derived ARNs)",
        )
    if d.function_alias_arn is not None:
        expect(
            d.function_alias_arn.startswith("arn:")
            and any(f":function:{n}:" in d.function_alias_arn for n in names),
            "the function alias ARN does not name a recorded function",
        )
    ceiling = caps.max_runtime_seconds
    expect(
        0 < d.invocation_timeout_seconds <= (ceiling or d.invocation_timeout_seconds),
        f"invocation timeout {d.invocation_timeout_seconds}s exceeds the declared {ceiling}s",
    )
    expect(d.billing, "descriptor carries no billing basis")


def check_upgrade_failure_keeps_previous(h: ConformanceHarness) -> None:
    cloud = h.new_cloud()
    driver = h.driver(cloud)
    record, _ = _install(h, cloud, driver)
    resources = h.resource_names(cloud)
    h.fail_all_creates(cloud, True)
    with guard("upgrade under capacity failure"):
        result = driver.upgrade(record, h.spec("1.1.0"))
    h.fail_all_creates(cloud, False)
    expect(not result.succeeded, "an upgrade that could not create reports success")
    expect(result.previous_version_preserved, "a failed upgrade does not preserve the previous")
    with guard("observe after a failed upgrade"):
        observed = driver.observe(record)
        health = driver.probe(record).health
    expect(
        observed.phase == "ready" and observed.versions == ["1.0.0"],
        f"after a failed upgrade the Deployment is {observed.phase} {observed.versions}",
    )
    expect(health == "healthy", f"after a failed upgrade probe is {health}")
    expect(h.resource_names(cloud) == resources, "a failed upgrade changed the resources")
    _no_orphans(h, cloud, "after a failed upgrade")


def check_drain_respects_ttl(h: ConformanceHarness) -> None:
    cloud = h.new_cloud()
    driver = h.driver(cloud)
    record, _ = _install(h, cloud, driver)
    ttl = h.route_ttl_seconds(cloud)
    expect(ttl > 0, "the harness must give drain a positive routing TTL to respect")
    with guard("submit an in-flight request"):
        inflight = driver.invocation.submit(record, REQUEST, "conformance-inflight")
    t0, before = h.clock_seconds(cloud), len(h.events(cloud))
    with guard("drain"):
        result = driver.drain(record)
    events = h.events(cloud)[before:]
    expect(result.drained, "drain reports not drained")
    expect(result.waited_seconds >= ttl, f"drain waited {result.waited_seconds}s < TTL {ttl}s")
    expect(h.clock_seconds(cloud) - t0 >= ttl, "drain did not actually wait the TTL")
    sleeps = [i for i, (op, _) in enumerate(events) if op == "sleep"]
    stops = [i for i, (op, _) in enumerate(events) if op == "update"]
    expect(stops and sleeps and stops[0] < sleeps[0], "drain must stop new routes, then wait")
    with guard("observe and submit after drain"):
        phase = driver.observe(record).phase
        after = driver.invocation.submit(record, REQUEST, "conformance-after-drain")
        state = driver.invocation.check(inflight.handle).state if inflight.handle else "unknown"
    expect(phase == "draining", f"a drained Deployment observes as {phase}")
    expect(after.outcome == "not_accepted", f"a draining Deployment {after.outcome} new work")
    expect(state != "unknown", "drain lost an in-flight request")


def check_delete_leaves_no_registry_row(h: ConformanceHarness) -> None:
    cloud = h.new_cloud()
    driver = h.driver(cloud)
    record, _ = _install(h, cloud, driver)
    rows = _rows_of(h, cloud, record.deployment_id)
    owned = {r.physical_id for r in rows}
    expect(rows, "an installed Deployment has no registry rows")
    type_of = {r.physical_id: r.resource_type for r in rows}
    with guard("drain and delete"):
        driver.drain(record)
        before = len(h.events(cloud))
        result = driver.delete(record)
    expect(not result.remaining_registry_rows, f"delete left {result.remaining_registry_rows}")
    expect(not _rows_of(h, cloud, record.deployment_id), "the registry still holds rows")
    expect(not (h.resource_names(cloud) & owned), "delete left resources behind")
    order = driver.cleanup.resource_types
    deleted = [n for op, n in h.events(cloud)[before:] if op == "delete" and n in type_of]
    ranks = [order.index(type_of[n]) for n in deleted if type_of[n] in order]
    expect(ranks == sorted(ranks), f"deleted out of the cleanup adapter's order {order}")
    with guard("probe and repeat delete"):
        health = driver.probe(record).health
        again = driver.delete(record)
    expect(health == "absent", f"a deleted Deployment probes {health}")
    expect(not again.remaining_registry_rows, "a repeated delete is not a no-op")


def check_partial_delete_keeps_deploykey(h: ConformanceHarness) -> None:
    with runtime_table() as table:
        model, deployment = seed_deployment(table, h)
        spec = h.spec(installation_id=model.installation_id, deployment_id=deployment.deployment_id)
        cloud = h.new_cloud()
        driver = h.driver(cloud)
        record, _ = _install(h, cloud, driver, spec)
        table.transition_deployment(
            model.installation_id,
            deployment.deployment_id,
            expected=[DeploymentStatus.READY],
            to=DeploymentStatus.DRAINING,
            now=b.NOW,
            deadline_at=b.NOW + timedelta(minutes=45),
        )
        rows = _rows_of(h, cloud, record.deployment_id)
        order = driver.cleanup.resource_types
        victim = max(rows, key=lambda r: order.index(r.resource_type)).physical_id
        h.fail_delete(cloud, victim)
        with guard("drain and delete with one failing resource"):
            driver.drain(record)
            result = driver.delete(record)
        remaining = {r.physical_id for r in result.remaining_registry_rows}
        expect(victim in remaining, f"the undeleted {victim} is not reported as remaining")
        expect(victim in h.resource_names(cloud), "the failing resource vanished")
        expect(victim in _registered(h, cloud), "the undeleted resource lost its registry row")
        outcome = removal_outcome(result)
        expect(outcome == RemovalOutcome.UNVERIFIED, f"a partial delete is {outcome}")
        out = table.finalize_removal(
            model.installation_id, deployment.deployment_id, outcome=outcome, now=b.NOW
        )
        expect(out.deployment.status == DeploymentStatus.CLEANUP_PENDING, "not cleanup_pending")
        held = table.get_deploy_key(
            model.installation_id, deployment.location_id, deployment.profile, h.driver_id
        )
        expect(
            not out.released_deploy_key
            and held is not None
            and held.deployment_id == deployment.deployment_id,
            "a partial delete released the DEPLOYKEY",
        )
        h.clear_delete_failures(cloud)
        with guard("retry delete"):
            retry = driver.delete(record)
        expect(not retry.remaining_registry_rows, "the retried delete still leaves rows")
        done = table.finalize_removal(
            model.installation_id,
            deployment.deployment_id,
            outcome=removal_outcome(retry),
            now=b.NOW,
        )
        expect(
            done.deployment.status == DeploymentStatus.REMOVED and done.released_deploy_key,
            "the verified retry did not tombstone the Deployment and release the DEPLOYKEY",
        )


def check_probe_classification(h: ConformanceHarness) -> None:
    cloud = h.new_cloud()
    driver = h.driver(cloud)
    spec = h.spec()
    with guard("probe before install"):
        names = driver.plan(spec, ABSENT, h.location)
        before = driver.probe(h.record(spec, names)).health
    expect(before == "absent", f"a never-installed Deployment probes {before}")
    record, _ = _install(h, cloud, driver, spec)
    with guard("probe ready"):
        ready = driver.probe(record).health
    expect(ready == "healthy", f"a ready Deployment probes {ready}")
    with guard("probe draining"):
        driver.drain(record)
        draining = driver.probe(record).health
    expect(draining in ("degraded", "unhealthy"), f"a draining Deployment probes {draining}")
    with guard("probe deleted"):
        driver.delete(record)
        gone = driver.probe(record).health
    expect(gone == "absent", f"a deleted Deployment probes {gone}")

    broken_cloud = h.new_cloud()
    broken_driver = h.driver(broken_cloud)
    broken, _ = _install(h, broken_cloud, broken_driver, spec)
    h.break_deployment(broken_cloud, broken)
    with guard("probe broken"):
        phase = broken_driver.observe(broken).phase
        health = broken_driver.probe(broken).health
    expect(phase == "failed", f"a broken Deployment observes as {phase}")
    expect(health == "unhealthy", f"a broken Deployment probes {health}")


def check_invocation_outcomes(h: ConformanceHarness) -> None:
    cloud = h.new_cloud()
    driver = h.driver(cloud)
    record, _ = _install(h, cloud, driver)
    inv = driver.invocation
    with guard("submit"):
        first = inv.submit(record, REQUEST, "conformance-1")
        replay = inv.submit(record, REQUEST, "conformance-1")
    expect(first.outcome == "accepted" and first.handle is not None, f"submit {first.outcome}")
    handle = first.handle
    expect(
        handle.idempotency_key == "conformance-1"
        and handle.driver_id == h.driver_id
        and handle.deployment_id == record.deployment_id,
        "the handle does not carry its key, driver and Deployment",
    )
    expect(replay.outcome == "accepted" and replay.handle == handle, "submit is not idempotent")
    h.lose_next_submit_answer(driver)
    with guard("ambiguous submit"):
        ambiguous = inv.submit(record, REQUEST, "conformance-2")
    expect(ambiguous.outcome == "ambiguous", f"a lost answer is {ambiguous.outcome}")
    expect(ambiguous.handle is not None, "an ambiguous submit carries no durable handle")
    with guard("check and fetch"):
        resolved = inv.check(ambiguous.handle).state
        output = inv.fetch(handle)
    expect(resolved != "unknown", "check cannot resolve an ambiguous submit")
    expect(
        output.output_location is None
        or output.output_location.startswith(REQUEST.output_prefix + "/"),
        f"output {output.output_location} is outside the requested prefix",
    )
    with guard("submit after delete"):
        driver.delete(record)
        refused = inv.submit(record, REQUEST, "conformance-3")
    expect(refused.outcome == "not_accepted", f"a deleted Deployment {refused.outcome} work")
    expect(refused.handle is None, "a not-accepted submit carries a handle")


def check_quota_refusal(h: ConformanceHarness) -> None:
    cloud = h.new_cloud()
    driver = h.driver(cloud)
    with guard("plan and preflight"):
        plan = driver.plan(h.spec(), ABSENT, h.location)
        ok = driver.quota_cost.preflight(h.location, plan)
    expect(ok.quota_checks, "preflight reports no quota checks")
    expect(all(q.ok is True for q in ok.quota_checks), "preflight refuses with quota available")
    h.exhaust_quota(cloud)
    m0 = h.mutations(cloud)
    with guard("preflight without quota"):
        refused = driver.quota_cost.preflight(h.location, plan)
    failing = [q for q in refused.quota_checks if q.ok is False]
    expect(failing, "preflight does not refuse an exhausted quota")
    for q in failing:
        expect(
            q.available is not None and q.required > q.available,
            f"{q.service}/{q.quota} refused without required > available",
        )
    expect(h.mutations(cloud) == m0, "preflight changed the cloud")


def check_capability_refusal(h: ConformanceHarness) -> None:
    cloud = h.new_cloud()
    driver = h.driver(cloud)
    m0 = h.mutations(cloud)
    with guard("validate an acceptable config"):
        driver.validate(h.config, h.location, h.profile, h.image_key)
    refused_config, refused_profile = h.capability_refused_case()
    try:
        driver.validate(refused_config, h.location, refused_profile, h.image_key)
    except CapabilityRefusedError as exc:
        expect(exc.code is ErrorCode.DRIVER_CAPABILITY_REFUSED, f"refused with {exc.code}")
    except Exception as exc:  # noqa: BLE001
        raise ConformanceFailure(f"capability refusal raised {type(exc).__name__}: {exc}") from exc
    else:
        raise ConformanceFailure("validate accepted a config the capability policy refuses")
    expect(h.mutations(cloud) == m0, "validate has side effects")


def check_image_contract_refusal(h: ConformanceHarness) -> None:
    cloud = h.new_cloud()
    driver = h.driver(cloud)
    keys = h.undeclared_image_keys()
    expect(keys, "the harness offers no undeclared image key")
    for key in keys:
        try:
            driver.validate(h.config, h.location, h.profile, key)
        except DriverError as exc:
            expect(
                exc.code is ErrorCode.IMAGE_CONTRACT_MISMATCH,
                f"({key.contract}, {key.architecture}) refused with {exc.code}",
            )
        except Exception as exc:  # noqa: BLE001
            raise ConformanceFailure(
                f"({key.contract}, {key.architecture}) raised {type(exc).__name__}: {exc}"
            ) from exc
        else:
            raise ConformanceFailure(
                f"validate accepted the undeclared image key ({key.contract}, {key.architecture})"
            )
    expect(h.mutations(cloud) == 0, "validate has side effects")


def check_capacity_failure_recovers(h: ConformanceHarness) -> None:
    """No capacity anywhere: provision may fail, but leaves nothing unregistered, and a new
    worker finishes the same plan once capacity returns (``waiting_for_capacity``)."""
    cloud = h.new_cloud()
    driver = h.driver(cloud)
    spec = h.spec()
    with guard("plan"):
        plan = driver.plan(spec, ABSENT, h.location)
    h.fail_all_creates(cloud, True)
    try:
        driver.provision(plan)
    except h.crash_type:
        raise
    except Exception:  # noqa: BLE001, S110 - a capacity refusal may raise; what it leaves matters
        pass
    _no_orphans(h, cloud, "after a capacity failure")
    h.fail_all_creates(cloud, False)
    with guard("provision once capacity returns"):
        fresh = h.driver(cloud)
        fresh.provision(plan)
        observed = fresh.observe(h.record(spec, plan))
    planned = {s.physical_name for s in plan.steps if s.action == "create"}
    missing = planned - h.resource_names(cloud)
    expect(not missing, f"after capacity returned, still missing {sorted(missing)}")
    _no_orphans(h, cloud, "after recovery")
    expect(observed.phase in ("ready", "provisioning"), f"recovered Deployment is {observed.phase}")


def check_stalled_delete_is_bounded(h: ConformanceHarness) -> None:
    """The platform accepts every delete but nothing goes: delete returns in bounded time,
    claims nothing, keeps every registry row, and a later retry finishes."""
    cloud = h.new_cloud()
    driver = h.driver(cloud)
    record, _ = _install(h, cloud, driver)
    rows = _rows_of(h, cloud, record.deployment_id)
    expect(rows, "the installed Deployment has no registry rows")
    for row in rows:
        h.stall_delete(cloud, row.physical_id)
    try:
        with guard("delete while the platform stalls"):
            result = driver.delete(record)
    except SimulatedHang as exc:
        raise ConformanceFailure(f"delete never stopped waiting: {exc}") from exc
    remaining = {r.physical_id for r in result.remaining_registry_rows}
    ids = {r.physical_id for r in rows}
    expect(not set(result.deleted) & ids, f"a stalled delete was reported done: {result.deleted}")
    expect(ids <= remaining, f"stalled resources not reported remaining: {sorted(ids - remaining)}")
    expect(ids <= _registered(h, cloud), "a stalled resource lost its registry row")
    outcome = removal_outcome(result)
    expect(outcome == RemovalOutcome.UNVERIFIED, f"a stalled delete is {outcome}")
    h.clear_delete_failures(cloud)
    with guard("retry delete once the platform completes"):
        retry = h.driver(cloud).delete(record)
    expect(not retry.remaining_registry_rows, "the retried delete still leaves rows")


#: Every conformance property, in the design's order.
CHECKS: dict[str, Check] = {
    "plan_determinism": check_plan_determinism,
    "idempotent_provision": check_idempotent_provision,
    "crash_resume": check_crash_resume,
    "registry_before_create": check_registry_before_create,
    "descriptor_shape": check_descriptor_shape,
    "upgrade_failure_keeps_previous": check_upgrade_failure_keeps_previous,
    "drain_respects_ttl": check_drain_respects_ttl,
    "delete_leaves_no_registry_row": check_delete_leaves_no_registry_row,
    "partial_delete_keeps_deploykey": check_partial_delete_keeps_deploykey,
    "probe_classification": check_probe_classification,
    "invocation_outcomes": check_invocation_outcomes,
    "quota_refusal": check_quota_refusal,
    "capability_refusal": check_capability_refusal,
    "image_contract_refusal": check_image_contract_refusal,
    "capacity_failure_recovers": check_capacity_failure_recovers,
    "stalled_delete_is_bounded": check_stalled_delete_is_bounded,
}
