"""Deploy-time hydration through the import engine.

The route under test is the closure's load-bearing half: it is what lets the
custom resource stop fabricating ``custom:permissions: "*:*"`` claims, because the
authority hydration needs now exists as a real, narrow, frozen identity resolved in
exactly one module.

"""

from __future__ import annotations

from pathlib import Path

import deps
import pytest
from domain.import_state import JobState

from .test_preview_routes import _seed_internal, _seed_package

pytestmark = pytest.mark.usefixtures("templates_backend")

TENANT = "t-1"
SYSTEM = "SYSTEM"

_HYDRATION_SOURCE = (
    Path(__file__).resolve().parents[3] / "src" / "templates" / "api" / "routes" / "hydration.py"
)


@pytest.fixture
def started(monkeypatch):
    from infra import orchestrator

    calls: list[dict] = []

    def _start(*, tenant_id, job_id):
        calls.append({"tenant_id": tenant_id, "job_id": job_id})
        return f"arn:aws:states:us-east-1:123456789012:execution:m:import-{job_id}"

    monkeypatch.setattr(orchestrator, "start_import", _start)
    return calls


class FakeDestinations:
    """Observe/delete double for the supersede path. Records what acted as whom."""

    def __init__(self, observed: dict | None = None, delete_kind: str = "deleted") -> None:
        self.observed = observed
        self.delete_kind = delete_kind
        self.observe_calls: list[dict] = []
        self.delete_calls: list[dict] = []

    def observe(self, *, destination, runtime_resource_id, actor, variant=None, scope=None):
        self.observe_calls.append(
            {
                "destination": destination,
                "runtime_resource_id": runtime_resource_id,
                "actor": actor,
                "scope": scope,
            }
        )
        return self.observed

    def delete(
        self,
        *,
        destination,
        runtime_resource_id,
        actor,
        job_id,
        resource_logical_id,
        variant=None,
        scope=None,
    ):
        from infra.destinations import DestinationOutcome

        self.delete_calls.append(
            {
                "destination": destination,
                "runtime_resource_id": runtime_resource_id,
                "actor": actor,
            }
        )
        return DestinationOutcome(kind=self.delete_kind, runtime_resource_id=runtime_resource_id)


@pytest.fixture
def destinations(monkeypatch):
    """Patch the hydration route's DestinationClient; configured per test."""
    from routes import hydration

    fake = FakeDestinations()
    monkeypatch.setattr(hydration, "DestinationClient", lambda: fake)
    return fake


def _hydrate(invoke, *, entry_id="tpl-1", version="1.0.0", plane="internal_template", **kw):
    body = {
        "tenant_id": kw.pop("tenant", TENANT),
        "plane": plane,
        "entry_id": entry_id,
        "version": version,
        "variables": kw.pop("variables", {}),
    }
    # No claims == IAM/service-principal call, exactly like the publish routes.
    return invoke("POST", "/templates/hydrate", body=body, **kw)


def _import_live(
    *,
    tenant=TENANT,
    plane="internal_template",
    entry_id="tpl-1",
    version="1.0.0",
    runtime_id="pipe-old",
    destination="pipelines",
    scope=None,
):
    """Record a settled install of ``entry_id`` the way an install's finalize would.

    The installation plus the shared record of its one resource, so the hydrate route's
    decision (noop / restore / upgrade) runs against real stored state.
    """
    from domain.installations import ConsumerRecord, Installation, RenderContext

    kind = "entity-view" if destination == "entity-views" else "pipeline"
    key = f"{kind}:{entry_id}"
    installations = deps.installations_repo()
    installations.lease_for_create(
        tenant,
        resource_key=key,
        job_id="job-seed",
        kind=kind,
        resource_ref=entry_id,
        destination=destination,
        version=version,
    )
    installations.land(
        tenant,
        resource_key=key,
        job_id="job-seed",
        installation=f"{plane}:{entry_id}",
        consumer=ConsumerRecord(
            logical_id=entry_id, declared_range=f"^{version}", pinned_version=version
        ),
        runtime_resource_id=runtime_id,
        version=version,
        render=RenderContext(job_id="job-seed", logical_id=entry_id),
        destination_scope=scope,
    )
    installations.put_installation(
        tenant,
        Installation(
            plane=plane,
            entry_id=entry_id,
            owner_tenant_id=SYSTEM if plane == "internal_template" else None,
            version=version,
            state="installed",
            resources={entry_id: key},
            runtime_ids={entry_id: runtime_id},
            destinations={entry_id: destination},
            last_job_id="job-seed",
            system_installed=True,
        ),
    )


def _fake_upgrade(monkeypatch, *, dispositions, executable=True, blockers=()):
    """Stand the planner's upgrade in for the reconcile, which has its own tests."""
    from domain.import_plan import EntryRef
    from domain.resolution import Intent, Resolution
    from domain.update_plan import UpdatePlan, UpdateResourcePlan
    from infra.installation_planner import InstallationPlan

    class _Planned(InstallationPlan):
        @property
        def blockers(self):  # type: ignore[override]
            return list(blockers)

    def plan_upgrade(
        self, *, tenant_id, actor, installation, to_version, supplied_variables=None, job_id=None
    ):
        rows = tuple(
            UpdateResourcePlan(
                resource_logical_id=lid,
                kind="pipeline",
                destination="pipelines",
                disposition=disp,
                runtime_resource_id="pipe-old",
                from_version=installation.version,
                to_version=to_version,
                reversible=True,
            )
            for lid, disp in dispositions.items()
        )
        entry = EntryRef(
            plane=installation.plane, entry_id=installation.entry_id, version=to_version
        )
        return _Planned(
            intent=Intent.UPGRADE,
            installation_key=installation.key,
            entry=entry,
            resolution=Resolution(
                installation=installation.key, intent=Intent.UPGRADE, resources=()
            ),
            plan=None,
            plan_doc={
                "entry": entry.to_api_response(),
                "resources": [],
                "levels": [list(dispositions)],
            },
            update_plan=UpdatePlan(
                from_entry=entry,
                to_version=to_version,
                resources=rows,
                levels=(tuple(dispositions),),
            ),
            installation=installation,
        )

    from infra import installation_planner

    monkeypatch.setattr(installation_planner.InstallationPlanner, "plan_upgrade", plan_upgrade)


# ---------------------------------------------------------------------------
# Hydrate through the same engine, as the installer
# ---------------------------------------------------------------------------


class TestHydrationEntryPoint:
    def test_jwt_callers_are_refused(self, invoke, claims, started) -> None:
        _seed_internal(owner=SYSTEM)
        resp = invoke(
            "POST",
            "/templates/hydrate",
            claims=claims(permissions="templates:admin"),
            body={
                "tenant_id": TENANT,
                "plane": "internal_template",
                "entry_id": "tpl-1",
                "version": "1.0.0",
            },
        )
        assert resp["statusCode"] == 403

    def test_service_principal_with_tenant_is_admitted(self, invoke, claims, started) -> None:
        """The post-0.4 authorizer shape — ``principalType=service`` plus the
        explicit ``X-Tenant-ID``-resolved tenant. Gating on context emptiness
        refused this exact caller live: every deploy-time hydrate 403'd
        TEMPLATE-003 while the deploy log read "Invalid authentication"."""
        _seed_internal(owner=SYSTEM)
        resp = _hydrate(
            invoke,
            claims={
                "principalType": "service",
                "principalId": "pipeline-hydration",
                "tenantId": TENANT,
                "permissions": "templates:admin,templates:read",
            },
        )
        assert resp["statusCode"] == 202, resp["body"]
        assert resp["body"]["data"]["action"] == "imported"

    def test_fresh_hydration_submits_an_ordinary_job_marked_system_actor(
        self, invoke, claims, started
    ) -> None:
        _seed_internal(owner=SYSTEM)
        resp = _hydrate(invoke)
        assert resp["statusCode"] == 202, resp["body"]
        data = resp["body"]["data"]
        assert data["action"] == "imported"
        job_id = data["job"]["jobId"]
        assert job_id
        assert started and started[0] == {"tenant_id": TENANT, "job_id": job_id}

        job = deps.imports_repo().get_job(TENANT, job_id)
        # The installer mark: recovery on this job demands templates:admin.
        assert job.system_actor is True
        assert job.performed_by == "system-installer"
        # The frozen authority is the narrow installer set — never a wildcard.
        assert "*:*" not in job.run_parameters.actor_permissions
        assert "pipelines:create" in job.run_parameters.actor_permissions

    def test_the_job_appears_in_the_tenants_ordinary_history(self, invoke, claims, started) -> None:
        _seed_internal(owner=SYSTEM)
        job_id = _hydrate(invoke)["body"]["data"]["job"]["jobId"]
        listed = invoke(
            "GET",
            "/templates/imports",
            claims=claims(tenant=TENANT, permissions="templates:read"),
        )
        assert listed["statusCode"] == 200
        assert job_id in [row["jobId"] for row in listed["body"]["data"]["items"]]

    def test_tenant_and_content_are_parameters_of_the_call(self, invoke, claims, started) -> None:
        """Per-tenant hydration at provisioning is a caller change."""
        _seed_internal(owner=SYSTEM)
        assert _hydrate(invoke, tenant="t-7")["statusCode"] == 202
        assert started[-1]["tenant_id"] == "t-7"

    def test_targeting_still_excludes_the_tenant(self, invoke, claims, started) -> None:
        """A deploy does not outrank the availability admin: an entry withheld
        from the tenant hydrates as the same not-found the tenant would see."""
        from domain.models import TenantAvailability

        _seed_package(targeting=TenantAvailability(mode="deny_tenants", tenant_ids=[TENANT]))
        resp = _hydrate(invoke, plane="package", entry_id="pkg-1", version="1.0.0")
        assert resp["statusCode"] == 404
        assert resp["body"]["error"]["code"] == "TEMPLATE-001"

    def test_content_that_would_park_is_refused_not_submitted(
        self, invoke, claims, started
    ) -> None:
        """Hydration can never park (6.3): nobody is present to resume it."""
        _seed_internal(
            owner=SYSTEM,
            variables={"bucket": {"type": "string", "required": True}},
        )
        resp = _hydrate(invoke)
        assert resp["statusCode"] == 400, resp["body"]
        assert "park" in resp["body"]["error"]["message"]
        assert started == []  # no job, no execution — refused before either

    def test_recovery_on_a_hydration_job_requires_platform_admin(
        self, invoke, claims, started, destinations
    ) -> None:
        _seed_internal(owner=SYSTEM)
        job_id = _hydrate(invoke)["body"]["data"]["job"]["jobId"]
        # Drive the job to a rollback-eligible terminal state.
        repo = deps.imports_repo()
        job = repo.get_job(TENANT, job_id)
        current = repo.transition(
            tenant_id=TENANT,
            job_id=job_id,
            from_state=JobState.PENDING.value,
            to_state=JobState.VALIDATING.value,
            expected_version=job.version,
        )
        current = repo.transition(
            tenant_id=TENANT,
            job_id=job_id,
            from_state=JobState.VALIDATING.value,
            to_state=JobState.IN_PROGRESS.value,
            expected_version=current.version,
        )
        current = repo.set_resource_state(
            tenant_id=TENANT,
            job_id=job_id,
            resource_logical_id="tpl-1",
            create_status="created",
            runtime_resource_id="pipe-h",
        )
        repo.transition(
            tenant_id=TENANT,
            job_id=job_id,
            from_state=JobState.IN_PROGRESS.value,
            to_state=JobState.CANCELLED.value,
            expected_version=current.version,
        )

        ordinary = invoke(
            "POST",
            f"/templates/imports/{job_id}/rollback",
            claims=claims(tenant=TENANT, permissions="templates:import,templates:read"),
            body={},
        )
        assert ordinary["statusCode"] == 403

    def test_the_installer_actor_is_constructible_only_in_the_entry_point(self) -> None:
        """Installer custody, held structurally: the spellings that mint installer
        authority appear in hydration.py and nowhere else."""
        src_root = _HYDRATION_SOURCE.parents[2]  # src/templates
        offenders: list[str] = []
        for path in src_root.rglob("*.py"):
            text = path.read_text()
            if "system_installer=True" in text or "system_actor=True" in text:
                if path != _HYDRATION_SOURCE:
                    offenders.append(str(path.relative_to(src_root)))
        assert offenders == [], f"installer authority minted outside the entry point: {offenders}"


# ---------------------------------------------------------------------------
# Reconcile a stale hydrated pipeline as a declared supersede
# ---------------------------------------------------------------------------


class TestReconcileOnDeploy:
    """Hydration is an install or an upgrade of the installation."""

    def test_already_at_declared_version_is_a_noop(
        self, invoke, claims, started, destinations
    ) -> None:
        _seed_internal(owner=SYSTEM)
        _import_live(version="1.0.0")
        resp = _hydrate(invoke, version="1.0.0")
        assert resp["statusCode"] == 200
        assert resp["body"]["data"]["action"] == "noop"
        assert started == []

    def test_an_older_installation_is_upgraded_in_place(
        self, invoke, claims, started, destinations, monkeypatch
    ) -> None:
        _seed_internal(owner=SYSTEM, version="1.1.0")
        _import_live(version="1.0.0")
        _fake_upgrade(monkeypatch, dispositions={"tpl-1": "update"})

        resp = _hydrate(invoke, version="1.1.0")

        assert resp["statusCode"] == 202, resp["body"]
        data = resp["body"]["data"]
        assert data["action"] == "upgraded"
        job = deps.imports_repo().get_job(TENANT, data["job"]["jobId"])
        assert job.kind == "update"
        assert job.system_actor is True
        # Nothing is deleted to make room for a re-import.
        assert destinations.delete_calls == []

    def test_a_tenant_edit_is_kept_not_overwritten(
        self, invoke, claims, started, destinations, monkeypatch
    ) -> None:
        _seed_internal(owner=SYSTEM, version="1.1.0")
        _import_live(version="1.0.0")
        _fake_upgrade(monkeypatch, dispositions={"tpl-1": "conflict"})

        resp = _hydrate(invoke, version="1.1.0")

        # Every conflicted resource is answered keep_mine, so the upgrade would change
        # nothing and nothing runs.
        assert resp["statusCode"] == 200, resp["body"]
        assert resp["body"]["data"]["action"] == "retained_modified"
        assert started == []

    def test_a_newer_installation_is_never_downgraded(
        self, invoke, claims, started, destinations
    ) -> None:
        _seed_internal(owner=SYSTEM, version="1.0.0")
        _import_live(version="1.2.0")
        resp = _hydrate(invoke, version="1.0.0")
        assert resp["body"]["data"]["action"] == "installed_newer"
        assert resp["body"]["data"]["installedVersion"] == "1.2.0"
        assert started == []

    def test_a_blocked_upgrade_is_reported_not_run(
        self, invoke, claims, started, destinations, monkeypatch
    ) -> None:
        _seed_internal(owner=SYSTEM, version="1.1.0")
        _import_live(version="1.0.0")
        _fake_upgrade(
            monkeypatch,
            dispositions={"tpl-1": "update"},
            blockers=[{"resource_ref": "tpl-1", "blocker": {"reason": "incompatible_consumer"}}],
        )
        resp = _hydrate(invoke, version="1.1.0")
        assert resp["statusCode"] == 200
        assert resp["body"]["data"]["action"] == "blocked"
        assert resp["body"]["data"]["blockers"]
        assert started == []


class TestTheInstallerCeilingAndTheRegistryAgree:
    """``_INSTALLER_PERMISSIONS`` (the actor) and the ``SERVICE#templates-service``
    registry item (the ceiling) are ONE decision in two files.

    Effective authority is ceiling ∩ actor, so a capability present in one and
    absent from the other grants nothing — and the symptom is not an error. It is
    every hydrated resource of that kind landing ``created_inactive``: a draft the
    resolve ladder cannot see, on a deploy that reported success. That is the same
    failure ``prompts:publish`` and ``schemas:update`` were added to fix, twice.
    """

    _API_STACK = Path(__file__).resolve().parents[3].parent / "infra" / "stacks" / "api_stack.py"

    @classmethod
    def _registry_ceiling(cls) -> list[str]:
        """The ``templates-service`` allowedActions, read out of the CDK source.

        Parsed rather than imported: the CDK app needs ``aws_cdk``, which the backend
        test environment does not carry, and the alternative — a hand-copied list in
        this file — would be a third copy of the same decision.
        """
        import ast

        tree = ast.parse(cls._API_STACK.read_text(encoding="utf-8"))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Dict):
                continue
            for key, value in zip(node.keys, node.values, strict=False):
                if (
                    isinstance(key, ast.Constant)
                    and key.value == "templates-service"
                    and isinstance(value, ast.List)
                ):
                    return [
                        item.value
                        for item in value.elts
                        if isinstance(item, ast.Constant) and isinstance(item.value, str)
                    ]
        raise AssertionError(
            "no `templates-service` allowedActions list found in "
            f"{cls._API_STACK} — this assertion cannot be trusted until it is found"
        )

    def test_the_registry_list_is_actually_found(self) -> None:
        """A parser that quietly matched nothing would make the next test vacuous."""
        assert len(self._registry_ceiling()) > 5

    def test_every_installer_permission_is_within_the_registry_ceiling(self) -> None:
        from routes.hydration import _INSTALLER_PERMISSIONS

        outside = sorted(set(_INSTALLER_PERMISSIONS) - set(self._registry_ceiling()))
        assert outside == [], (
            "these installer permissions intersect to nothing, because the "
            f"SERVICE#templates-service ceiling does not grant them: {outside}"
        )

    def test_the_entity_view_capabilities_are_on_both_sides(self) -> None:
        from routes.hydration import _INSTALLER_PERMISSIONS

        required = {"entity-views:create", "entity-views:publish", "entity-views:read"}
        assert required <= set(_INSTALLER_PERMISSIONS)
        assert required <= set(self._registry_ceiling())


class TestDeletingASeedAndReHydratingRestoresIt:
    """*"Deleting a seed and re-hydrating restores it"* — for a platform resource whose
    removal event carries the partition, not the installing tenant, so the record cannot
    learn about it on its own. The route verifies against the destination instead."""

    @staticmethod
    def _live_platform_seed(version: str = "1.0.0") -> None:
        _seed_internal(owner=SYSTEM, version=version)
        _import_live(
            version=version, runtime_id="person", destination="entity-views", scope="platform"
        )

    def test_an_archived_seed_is_restored_rather_than_reported_present(
        self, invoke, claims, started, destinations
    ) -> None:
        self._live_platform_seed()
        destinations.observed = {"data": {"entityTypeId": "person", "active": None}}

        resp = _hydrate(invoke, version="1.0.0")

        assert resp["statusCode"] == 202, resp["body"]
        assert resp["body"]["data"]["action"] == "restored"
        assert destinations.delete_calls == []
        # The gone resource is marked removed, so the install creates it again (an
        # entity view's archive frees its entity type for a new create).
        record = deps.installations_repo().get_resource(TENANT, "entity-view:tpl-1")
        assert record.state == "removed"

    def test_a_present_seed_at_the_declared_version_is_still_a_noop(
        self, invoke, claims, started, destinations
    ) -> None:
        self._live_platform_seed()
        destinations.observed = {"data": {"entityTypeId": "person", "active": {"version": 1}}}
        resp = _hydrate(invoke, version="1.0.0")
        assert resp["statusCode"] == 200, resp["body"]
        assert resp["body"]["data"]["action"] == "noop"

    def test_an_unobservable_seed_is_retained_not_re_imported(
        self, invoke, claims, started, destinations
    ) -> None:
        self._live_platform_seed()
        destinations.observed = None
        resp = _hydrate(invoke, version="1.0.0")
        assert resp["body"]["data"]["action"] == "noop"

    def test_the_presence_check_carries_the_recorded_partition(
        self, invoke, claims, started, destinations
    ) -> None:
        self._live_platform_seed()
        destinations.observed = {"data": {"entityTypeId": "person", "active": {"version": 1}}}
        _hydrate(invoke, version="1.0.0")
        assert destinations.observe_calls, "the presence check never ran"
        assert destinations.observe_calls[-1]["scope"] == "platform"

    def test_a_single_partition_destination_is_not_probed_at_all(
        self, invoke, claims, started, destinations
    ) -> None:
        _seed_internal(owner=SYSTEM, version="1.0.0")
        _import_live(version="1.0.0", runtime_id="pipe-1", destination="pipelines")
        resp = _hydrate(invoke, version="1.0.0")
        assert resp["body"]["data"]["action"] == "noop"
        assert destinations.observe_calls == []
