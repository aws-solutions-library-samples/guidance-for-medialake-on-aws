"""Tests for parking a job when a required binding or variable is unresolved.

The assertions that matter are the ones that were *wrong* before this story and looked
right: requirements were not derived for the standalone plane at all, and the park
decision read a list frozen before anything had been supplied.
"""

from __future__ import annotations

import deps
import pytest
from domain.import_state import JobState
from domain.manifests import IntegrationBindingDecl, NodeRequirementDecl
from domain.models import (
    Package,
    PackageRelease,
    ResolvedResource,
    StandaloneResourceRecord,
    StandaloneResourceRoot,
)

IMPORT = "templates:import"
READ = "templates:read"


def _binding(**overrides):
    row = {
        "ref": "slack",
        "provider": "slack",
        "auth_type": "oauth2",
        "required": True,
        "required_scopes": ["chat:write"],
    }
    row.update(overrides)
    return IntegrationBindingDecl(**row)


def _requirement(logical_node_ref="node.notify", bindings=None, node_type="slack-post"):
    return NodeRequirementDecl(
        logical_node_ref=logical_node_ref,
        node_type=node_type,
        version_range="^1.0.0",
        integration_bindings=list(bindings if bindings is not None else [_binding()]),
    )


def _seed_standalone(*, resource_id="pipe-res", node_requirements=None, kind="pipeline"):
    repo = deps.repo()
    repo.put_standalone_root(
        StandaloneResourceRoot(
            standalone_resource_id=resource_id,
            name="A pipeline",
            kind=kind,
            latest_release_version="1.0.0",
        )
    )
    repo.put_standalone_release(
        StandaloneResourceRecord(
            standalone_resource_id=resource_id,
            resource_version="1.0.0",
            name="A pipeline",
            kind=kind,
            snapshot_s3_key="templates/x.json",
            checksum_sha256="deadbeef",
            node_requirements=list(node_requirements or []),
        )
    )


def _seed_package(*, package_id="pkg-1", node_requirements=None, member_variables=None):
    repo = deps.repo()
    repo.put_package(Package(package_id=package_id, name="Suite", latest_release_version="1.0.0"))
    repo.put_standalone_root(
        StandaloneResourceRoot(
            standalone_resource_id="member",
            name="Member",
            kind="pipeline",
            latest_release_version="1.0.0",
        )
    )
    repo.put_standalone_release(
        StandaloneResourceRecord(
            standalone_resource_id="member",
            resource_version="1.0.0",
            name="Member",
            kind="pipeline",
            snapshot_s3_key="templates/m.json",
            checksum_sha256="feed",
            # Set at seed time: a published release is immutable (`TEMPLATE-010`), so a
            # test cannot amend one after the fact.
            variables=list(member_variables or []),
        )
    )
    repo.put_package_release(
        PackageRelease(
            package_id=package_id,
            package_release_version="1.0.0",
            resolved_resources=[
                ResolvedResource(
                    resource_logical_id="app",
                    kind="pipeline",
                    standalone_resource_id="member",
                    resource_version="1.0.0",
                )
            ],
            node_requirements=list(node_requirements or []),
        )
    )


class TestRequirementsComeFromTheContent:
    """Derived from the resolved resources' node declarations, not a registry."""

    def test_a_standalone_resource_can_declare_per_node_requirements(
        self, invoke, templates_backend, claims
    ) -> None:
        # This plane declared `node_requirements=()` unconditionally, so a standalone
        # pipeline whose nodes need credentials imported with **zero** requirements and
        # never parked — the resource landed configured against a binding nobody
        # supplied, which is precisely what parking exists to stop.
        _seed_standalone(node_requirements=[_requirement()])
        resp = invoke(
            "POST",
            "/templates/resources/pipe-res/releases/1.0.0/preview",
            claims=claims(permissions=IMPORT),
        )
        assert resp["statusCode"] == 200, resp["body"]
        rows = resp["body"]["data"]["bindingRequirements"]
        assert [row["ref"] for row in rows] == ["slack"]
        assert rows[0]["logicalNodeRef"] == "node.notify"

    def test_a_resource_whose_nodes_need_nothing_declares_nothing(
        self, invoke, templates_backend, claims
    ) -> None:
        _seed_standalone(node_requirements=[])
        resp = invoke(
            "POST",
            "/templates/resources/pipe-res/releases/1.0.0/preview",
            claims=claims(permissions=IMPORT),
        )
        assert resp["body"]["data"]["bindingRequirements"] == []

    def test_a_node_declaring_two_bindings_is_two_decisions(
        self, invoke, templates_backend, claims
    ) -> None:
        _seed_standalone(
            node_requirements=[
                _requirement(
                    bindings=[_binding(ref="slack"), _binding(ref="drive", provider="google")]
                )
            ]
        )
        resp = invoke(
            "POST",
            "/templates/resources/pipe-res/releases/1.0.0/preview",
            claims=claims(permissions=IMPORT),
        )
        rows = resp["body"]["data"]["bindingRequirements"]
        assert [row["ref"] for row in rows] == ["slack", "drive"]

    def test_two_nodes_wanting_the_same_integration_are_two_decisions(
        self, invoke, templates_backend, claims
    ) -> None:
        _seed_standalone(node_requirements=[_requirement("node.a"), _requirement("node.b")])
        resp = invoke(
            "POST",
            "/templates/resources/pipe-res/releases/1.0.0/preview",
            claims=claims(permissions=IMPORT),
        )
        rows = resp["body"]["data"]["bindingRequirements"]
        assert [row["logicalNodeRef"] for row in rows] == ["node.a", "node.b"]


@pytest.mark.usefixtures("independent_submissions")
class TestParking:
    """An unresolved required binding parks, and no creation begins."""

    def test_a_submission_with_an_unresolved_binding_parks(
        self, invoke, templates_backend, claims
    ) -> None:
        _seed_package(node_requirements=[_requirement()])
        resp = invoke(
            "POST",
            "/templates/packages/pkg-1/releases/1.0.0/import",
            claims=claims(permissions=IMPORT),
            body={},
        )
        assert resp["statusCode"] == 202, resp["body"]
        job_id = resp["body"]["data"]["jobId"]

        # The plan phase is what parks; run it the way the machine would.
        import templates.workers.import_task.handler as task

        result = task._plan(claims()["custom:tenant_id"], job_id)
        assert result["parked"] is True
        # The task returns state-machine payload, not an API envelope — snake_case, and
        # the refs are binding *keys* so the message can name the node.
        assert result["unresolved_bindings"] == ["node.notify::slack"]

        job = deps.imports_repo().get_job(claims()["custom:tenant_id"], job_id)
        assert job.state == JobState.AWAITING_BINDINGS.value
        # No creation began: every row is still pending.
        assert {row["create_status"] for row in job.resource_states.values()} == {"pending"}

    def test_bindings_supplied_at_submission_do_not_park(
        self, invoke, templates_backend, claims
    ) -> None:
        # The frozen plan's `unresolved_bindings` was computed before anything was
        # supplied, so reading it would park this job anyway — and then park it again on
        # the way back through after the user re-supplied what they already had.
        _seed_package(node_requirements=[_requirement()])
        resp = invoke(
            "POST",
            "/templates/packages/pkg-1/releases/1.0.0/import",
            claims=claims(permissions=IMPORT),
            body={"bindings": {"node.notify::slack": {"integrationId": "int-1"}}},
        )
        job_id = resp["body"]["data"]["jobId"]

        import templates.workers.import_task.handler as task

        result = task._plan(claims()["custom:tenant_id"], job_id)
        assert result["parked"] is False
        assert result["state"] == JobState.IN_PROGRESS.value

    def test_an_optional_binding_never_parks(self, invoke, templates_backend, claims) -> None:
        _seed_package(node_requirements=[_requirement(bindings=[_binding(required=False)])])
        resp = invoke(
            "POST",
            "/templates/packages/pkg-1/releases/1.0.0/import",
            claims=claims(permissions=IMPORT),
            body={},
        )
        import templates.workers.import_task.handler as task

        result = task._plan(claims()["custom:tenant_id"], resp["body"]["data"]["jobId"])
        assert result["parked"] is False

    def test_the_parked_branch_returns_the_same_plan_keys_as_the_running_one(
        self, invoke, templates_backend, claims
    ) -> None:
        # A resumed job re-enters the very same `$.plan`-scoped states. A parked branch
        # missing `resource_ids` synthesizes perfectly and dies on `States.Runtime` at
        # the activation Map — the exact class of bug that was already hit once.
        _seed_package(node_requirements=[_requirement()])
        parked_job = invoke(
            "POST",
            "/templates/packages/pkg-1/releases/1.0.0/import",
            claims=claims(permissions=IMPORT),
            body={},
        )["body"]["data"]["jobId"]
        running_job = invoke(
            "POST",
            "/templates/packages/pkg-1/releases/1.0.0/import",
            claims=claims(permissions=IMPORT),
            body={"bindings": {"node.notify::slack": "int-1"}},
        )["body"]["data"]["jobId"]

        import templates.workers.import_task.handler as task

        tenant = claims()["custom:tenant_id"]
        parked = task._plan(tenant, parked_job)
        running = task._plan(tenant, running_job)
        shared = {"job_id", "tenant_id", "state", "parked", "levels", "resource_ids", "level_count"}
        assert shared <= set(parked)
        assert shared <= set(running)


class TestParkedJobNamesItsRequirements:
    """A parked job names each unresolved requirement against its node."""

    def test_the_job_read_names_the_node_for_each_unresolved_requirement(
        self, invoke, templates_backend, claims
    ) -> None:
        _seed_package(node_requirements=[_requirement("node.a"), _requirement("node.b")])
        job_id = invoke(
            "POST",
            "/templates/packages/pkg-1/releases/1.0.0/import",
            claims=claims(permissions=IMPORT),
            body={},
        )["body"]["data"]["jobId"]

        detail = invoke("GET", f"/templates/imports/{job_id}", claims=claims(permissions=READ))[
            "body"
        ]["data"]
        rows = detail["bindingRequirements"]
        assert [(row["logicalNodeRef"], row["ref"]) for row in rows] == [
            ("node.a", "slack"),
            ("node.b", "slack"),
        ]
        assert all(row["needsDecision"] is True for row in rows)

    def test_an_answered_requirement_stops_needing_a_decision_on_the_same_job(
        self, invoke, templates_backend, claims
    ) -> None:
        _seed_package(node_requirements=[_requirement("node.a"), _requirement("node.b")])
        job_id = invoke(
            "POST",
            "/templates/packages/pkg-1/releases/1.0.0/import",
            claims=claims(permissions=IMPORT),
            body={"bindings": {"node.a::slack": "int-1"}},
        )["body"]["data"]["jobId"]

        detail = invoke("GET", f"/templates/imports/{job_id}", claims=claims(permissions=READ))[
            "body"
        ]["data"]
        by_node = {row["logicalNodeRef"]: row for row in detail["bindingRequirements"]}
        assert by_node["node.a"]["resolved"] is True
        assert by_node["node.b"]["needsDecision"] is True

    def test_the_plan_itself_is_not_rewritten_by_an_answer(
        self, invoke, templates_backend, claims
    ) -> None:
        # The plan is frozen. The answers live beside it, and this read model is
        # the only thing that puts the two together.
        _seed_package(node_requirements=[_requirement("node.a")])
        job_id = invoke(
            "POST",
            "/templates/packages/pkg-1/releases/1.0.0/import",
            claims=claims(permissions=IMPORT),
            body={"bindings": {"node.a::slack": "int-1"}},
        )["body"]["data"]["jobId"]
        detail = invoke("GET", f"/templates/imports/{job_id}", claims=claims(permissions=READ))[
            "body"
        ]["data"]
        assert detail["plan"]["bindings"][0]["resolved"] is False
        assert detail["bindingRequirements"][0]["resolved"] is True


class TestParkedJobsHoldTheirSlot:
    """A parked job counts against the cap; cancelling releases the slot."""

    def test_a_parked_job_counts_against_the_concurrency_cap(
        self, invoke, templates_backend, claims
    ) -> None:
        _seed_package(node_requirements=[_requirement()])
        invoke(
            "POST",
            "/templates/packages/pkg-1/releases/1.0.0/import",
            claims=claims(permissions=IMPORT),
            body={},
        )
        import templates.workers.import_task.handler as task

        tenant = claims()["custom:tenant_id"]
        jobs, _ = deps.imports_repo().list_jobs(tenant)
        task._plan(tenant, jobs[0].job_id)
        assert deps.imports_repo().get_job(tenant, jobs[0].job_id).state == (
            JobState.AWAITING_BINDINGS.value
        )
        assert deps.imports_repo().active_import_count(tenant) == 1

    def test_cancelling_a_parked_job_releases_the_slot(
        self, invoke, templates_backend, claims
    ) -> None:
        _seed_package(node_requirements=[_requirement()])
        job_id = invoke(
            "POST",
            "/templates/packages/pkg-1/releases/1.0.0/import",
            claims=claims(permissions=IMPORT),
            body={},
        )["body"]["data"]["jobId"]
        import templates.workers.import_task.handler as task

        tenant = claims()["custom:tenant_id"]
        task._plan(tenant, job_id)
        resp = invoke(
            "POST", f"/templates/imports/{job_id}/cancel", claims=claims(permissions=IMPORT)
        )
        assert resp["statusCode"] == 200, resp["body"]
        assert deps.imports_repo().active_import_count(tenant) == 0

    def test_cancelling_a_parked_job_gives_its_leases_back(
        self, invoke, templates_backend, claims
    ) -> None:
        # A parked run never reaches finalize. Unless the cancel releases the leases
        # itself, every later import of a shared resource is refused as busy.
        _seed_package(node_requirements=[_requirement()])
        job_id = invoke(
            "POST",
            "/templates/packages/pkg-1/releases/1.0.0/import",
            claims=claims(permissions=IMPORT),
            body={},
        )["body"]["data"]["jobId"]
        import templates.workers.import_task.handler as task

        tenant = claims()["custom:tenant_id"]
        task._plan(tenant, job_id)
        job = deps.imports_repo().get_job(tenant, job_id)
        keys = [
            r["resource_key"]
            for r in (job.run_parameters.plan or {}).get("resources") or []
            if r.get("resource_key")
        ]
        assert keys
        installations = deps.installations_repo()
        assert all(installations.get_resource(tenant, k) is not None for k in keys)

        resp = invoke(
            "POST", f"/templates/imports/{job_id}/cancel", claims=claims(permissions=IMPORT)
        )
        assert resp["statusCode"] == 200, resp["body"]
        assert [k for k in keys if installations.get_resource(tenant, k) is not None] == []

    def test_cancel_is_offered_on_a_parked_job(self, invoke, templates_backend, claims) -> None:
        _seed_package(node_requirements=[_requirement()])
        job_id = invoke(
            "POST",
            "/templates/packages/pkg-1/releases/1.0.0/import",
            claims=claims(permissions=IMPORT),
            body={},
        )["body"]["data"]["jobId"]
        import templates.workers.import_task.handler as task

        task._plan(claims()["custom:tenant_id"], job_id)
        detail = invoke("GET", f"/templates/imports/{job_id}", claims=claims(permissions=READ))[
            "body"
        ]["data"]
        assert "cancel" in detail["availableActions"]


class TestVariablesParkToo:
    def test_a_missing_required_variable_parks_with_no_bindings_involved(
        self, invoke, templates_backend, claims
    ) -> None:
        from domain.manifests import VariableDecl

        _seed_package(member_variables=[VariableDecl(name="pipeline_name", required=True)])

        job_id = invoke(
            "POST",
            "/templates/packages/pkg-1/releases/1.0.0/import",
            claims=claims(permissions=IMPORT),
            body={},
        )["body"]["data"]["jobId"]
        import templates.workers.import_task.handler as task

        result = task._plan(claims()["custom:tenant_id"], job_id)
        assert result["parked"] is True
        assert result["missing_variables"] == ["pipeline_name"]


@pytest.fixture(autouse=True)
def _quiet_orchestrator(monkeypatch):
    """No Step Functions in these tests; the plan phase is driven directly."""
    import infra.orchestrator as orchestrator

    monkeypatch.setattr(orchestrator, "start_import", lambda **_: "")
