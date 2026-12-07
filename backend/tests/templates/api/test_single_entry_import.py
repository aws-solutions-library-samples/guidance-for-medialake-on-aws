"""One standalone resource or one internal template version.

The point of the story is *sameness*: a single-resource import must traverse the same
job model, the same plan phase and the same destination seam as a package import, and
appear in the same history. So the assertions are mostly comparisons between the three
planes rather than checks that each one works in isolation — a per-plane engine would
pass the latter and fail the product.
"""

from __future__ import annotations

import boto3
import pytest

from .test_preview_routes import _seed_internal, _seed_package, _seed_standalone

pytestmark = pytest.mark.usefixtures("templates_backend")

TENANT = "t-1"
PERMS = "templates:import"


@pytest.fixture
def started(monkeypatch):
    from infra import orchestrator

    calls: list[dict] = []

    def _start(*, tenant_id, job_id):
        calls.append({"tenant_id": tenant_id, "job_id": job_id})
        return f"arn:aws:states:us-east-1:123456789012:execution:m:import-{job_id}"

    monkeypatch.setattr(orchestrator, "start_import", _start)
    return calls


def _post(invoke, claims, path, body=None, tenant=TENANT, perms=PERMS):
    return invoke("POST", path, claims=claims(tenant=tenant, permissions=perms), body=body or {})


def _jobs(tenant=TENANT):
    table = boto3.resource("dynamodb", region_name="us-east-1").Table("test-template-imports-table")
    return [
        item
        for item in table.query(
            KeyConditionExpression="PK = :pk",
            ExpressionAttributeValues={":pk": f"TENANT#{tenant}"},
            ConsistentRead=True,
        )["Items"]
        if item["SK"].startswith("IMPORTJOB#")
    ]


PACKAGE_PATH = "/templates/packages/pkg-1/releases/1.0.0/import"
RESOURCE_PATH = "/templates/resources/res-solo/releases/1.0.0/import"
TEMPLATE_PATH = "/templates/tpl-1/versions/1.0.0/import"


class TestSameEngine:
    def test_a_standalone_resource_import_produces_a_job(self, invoke, claims, started):
        _seed_standalone()
        resp = _post(invoke, claims, RESOURCE_PATH)
        assert resp["statusCode"] == 202
        assert resp["body"]["data"]["jobId"]

    def test_an_internal_template_import_produces_a_job(self, invoke, claims, started):
        _seed_internal()
        resp = _post(invoke, claims, TEMPLATE_PATH)
        assert resp["statusCode"] == 202
        assert resp["body"]["data"]["jobId"]

    def test_all_three_planes_write_the_same_item_shape(self, invoke, claims, started):
        _seed_package()
        _seed_standalone()
        _seed_internal()
        for path in (PACKAGE_PATH, RESOURCE_PATH, TEMPLATE_PATH):
            assert _post(invoke, claims, path)["statusCode"] == 202
        shapes = [set(item) for item in _jobs()]
        assert len(shapes) == 3
        assert shapes[0] == shapes[1] == shapes[2]

    def test_all_three_planes_appear_in_the_same_history(self, invoke, claims, started):
        # Single-resource jobs appear in the same history as package jobs. One
        # partition, one sort-key prefix — so this is a property of the key shape.
        _seed_package()
        _seed_standalone()
        _seed_internal()
        for path in (PACKAGE_PATH, RESOURCE_PATH, TEMPLATE_PATH):
            _post(invoke, claims, path)
        assert len(_jobs()) == 3

    def test_all_three_planes_start_the_same_machine(self, invoke, claims, started):
        _seed_package()
        _seed_standalone()
        _seed_internal()
        for path in (PACKAGE_PATH, RESOURCE_PATH, TEMPLATE_PATH):
            _post(invoke, claims, path)
        assert len(started) == 3

    def test_all_three_planes_consume_a_concurrency_slot(self, invoke, claims, started):
        _seed_package()
        _seed_standalone()
        _seed_internal()
        for path in (PACKAGE_PATH, RESOURCE_PATH, TEMPLATE_PATH):
            _post(invoke, claims, path)
        from infra.imports_repository import ImportsRepository

        repo = ImportsRepository("test-template-imports-table")
        assert repo.active_import_count(TENANT) == 3

    def test_a_single_resource_plan_has_one_level_with_one_resource(self, invoke, claims, started):
        _seed_standalone()
        plan = _post(invoke, claims, RESOURCE_PATH)["body"]["data"]["plan"]
        assert plan["levels"] == [["res-solo"]]
        assert len(plan["resources"]) == 1

    def test_the_destination_is_derived_from_the_resource_kind(self, invoke, claims, started):
        _seed_standalone(kind="prompt")
        plan = _post(invoke, claims, RESOURCE_PATH)["body"]["data"]["plan"]
        assert plan["resources"][0]["destination"] == "prompts"


class TestExactVersion:
    def test_a_resource_release_is_identified_by_exact_version(self, invoke, claims, started):
        _seed_standalone(version="1.0.0")
        _seed_standalone(version="2.0.0")
        plan = _post(invoke, claims, RESOURCE_PATH)["body"]["data"]["plan"]
        assert plan["entry"]["version"] == "1.0.0"
        assert plan["resources"][0]["resolvedVersion"] == "1.0.0"

    def test_a_nonexistent_version_is_refused(self, invoke, claims, started):
        _seed_standalone()
        resp = _post(invoke, claims, "/templates/resources/res-solo/releases/9.9.9/import")
        assert resp["statusCode"] == 404
        assert resp["body"]["error"]["code"] == "TEMPLATE-002"

    def test_an_internal_version_is_identified_by_exact_version(self, invoke, claims, started):
        _seed_internal(version="1.0.0")
        plan = _post(invoke, claims, TEMPLATE_PATH)["body"]["data"]["plan"]
        assert plan["entry"]["version"] == "1.0.0"

    def test_a_nonexistent_internal_version_is_refused(self, invoke, claims, started):
        _seed_internal()
        resp = _post(invoke, claims, "/templates/tpl-1/versions/9.9.9/import")
        assert resp["statusCode"] == 404
        assert resp["body"]["error"]["code"] == "TEMPLATE-002"


class TestPartitionResolution:
    """Platform-scope and tenant-scope templates resolve from their own partitions."""

    def test_a_tenant_scope_template_resolves_from_the_callers_partition(
        self, invoke, claims, started
    ):
        _seed_internal(owner=TENANT)
        plan = _post(invoke, claims, TEMPLATE_PATH)["body"]["data"]["plan"]
        assert plan["entry"]["ownerTenantId"] == TENANT

    def test_a_platform_scope_template_resolves_from_the_platform_partition(
        self, invoke, claims, started
    ):
        _seed_internal(owner="PLATFORM")
        plan = _post(invoke, claims, TEMPLATE_PATH)["body"]["data"]["plan"]
        assert plan["entry"]["ownerTenantId"] == "PLATFORM"

    def test_a_shipped_template_resolves_from_the_system_partition(self, invoke, claims, started):
        _seed_internal(owner="SYSTEM")
        plan = _post(invoke, claims, TEMPLATE_PATH)["body"]["data"]["plan"]
        assert plan["entry"]["ownerTenantId"] == "SYSTEM"

    def test_the_callers_own_partition_wins_over_the_shared_libraries(
        self, invoke, claims, started
    ):
        # Both exist under the same id. Reading PLATFORM first would let a shared
        # template shadow the tenant's own edit of it.
        _seed_internal(owner="PLATFORM")
        _seed_internal(owner=TENANT)
        plan = _post(invoke, claims, TEMPLATE_PATH)["body"]["data"]["plan"]
        assert plan["entry"]["ownerTenantId"] == TENANT

    def test_another_tenants_template_is_unreachable(self, invoke, claims, started):
        _seed_internal(owner="t-other")
        assert _post(invoke, claims, TEMPLATE_PATH)["statusCode"] == 404

    def test_the_job_lands_in_the_callers_partition_not_the_templates_owner(
        self, invoke, claims, started
    ):
        # The job belongs to whoever ran the import, even when the template is
        # SYSTEM-owned — otherwise a tenant's import history would be filed under
        # the shipped library.
        _seed_internal(owner="SYSTEM")
        _post(invoke, claims, TEMPLATE_PATH)
        assert len(_jobs(TENANT)) == 1
        assert _jobs("SYSTEM") == []


class TestPartialImportRefusal:
    """A subset of a whole-package-only entry is refused with TEMPLATE-016."""

    def test_naming_a_subset_of_a_package_is_refused(self, invoke, claims, started):
        _seed_package()
        resp = _post(invoke, claims, PACKAGE_PATH, {"resources": ["app"]})
        assert resp["statusCode"] == 409
        assert resp["body"]["error"]["code"] == "TEMPLATE-016"

    def test_the_refusal_points_at_the_standalone_route_as_the_escape_hatch(
        self, invoke, claims, started
    ):
        # The import-policy rule: a resource meant to be usable alone is also
        # published standalone. The message has to say so or the user has no next step.
        _seed_package()
        message = _post(invoke, claims, PACKAGE_PATH, {"resources": ["app"]})["body"]["error"][
            "message"
        ]
        assert "standalone" in message

    def test_a_refused_subset_creates_no_job_and_burns_no_slot(self, invoke, claims, started):
        _seed_package()
        _post(invoke, claims, PACKAGE_PATH, {"resources": ["app"]})
        assert _jobs() == []
        assert started == []

    def test_naming_every_resource_is_the_whole_package_and_is_accepted(
        self, invoke, claims, started
    ):
        # Explicitly enumerating the entry is not a subset. Refusing it would make an
        # idempotent, fully-specified request fail for saying more than it had to.
        _seed_package()
        resp = _post(invoke, claims, PACKAGE_PATH, {"resources": ["app", "greeting"]})
        assert resp["statusCode"] == 202

    def test_omitting_the_selector_is_the_whole_package(self, invoke, claims, started):
        _seed_package()
        assert _post(invoke, claims, PACKAGE_PATH)["statusCode"] == 202

    def test_naming_a_resource_the_entry_does_not_contain_is_a_different_error(
        self, invoke, claims, started
    ):
        # Reporting a policy refusal here would send the caller to fix the wrong thing.
        _seed_package()
        resp = _post(invoke, claims, PACKAGE_PATH, {"resources": ["ghost"]})
        assert resp["statusCode"] == 404
        assert resp["body"]["error"]["code"] == "TEMPLATE-001"

    def test_a_single_resource_import_is_never_a_partial_import(self, invoke, claims, started):
        # It has exactly one resource, so naming it is naming the whole entry.
        _seed_standalone()
        resp = _post(invoke, claims, RESOURCE_PATH, {"resources": ["res-solo"]})
        assert resp["statusCode"] == 202


class TestImportPolicyIsPersisted:
    def test_a_published_release_carries_the_declared_import_policy(self):
        # It used to be parsed at publish and thrown away, which made the import policy
        # unenforceable at import time: the engine could not know what the package
        # said.
        from domain.models import PackageRelease

        release = PackageRelease(package_id="p", package_release_version="1.0.0")
        assert release.import_policy_mode == "whole-package-only"
        assert release.activation_policy == "require-bindings"

    def test_the_shipped_package_declares_whole_package_only(self):
        from pathlib import Path

        import yaml
        from domain.manifests import parse_source_manifest

        path = (
            Path(__file__).resolve().parents[3].parent
            / "extensions/templates/packages/sports-review-suite/1.0.0/manifest.yaml"
        )
        manifest = parse_source_manifest(yaml.safe_load(path.read_text()))
        assert manifest.spec.import_policy.mode == "whole-package-only"


# ---------------------------------------------------------------------------
# Environment eligibility gating at the route
# ---------------------------------------------------------------------------


def _seed_gated(**kwargs):
    """A package seeded *with* its governance state.

    Seeded up front rather than patched afterwards: published releases are immutable
    (``TEMPLATE-010``), so a test that re-puts one is testing a write the product
    forbids.
    """
    _seed_package(**kwargs)


class TestBlockedRefusesTheSubmission:
    def test_a_failing_version_gate_refuses_with_template_012(
        self, invoke, claims, started, monkeypatch
    ):
        monkeypatch.setenv("PLATFORM_VERSION", "1.0.0")
        _seed_package(min_platform_version="99.0.0")
        resp = _post(invoke, claims, PACKAGE_PATH)
        assert resp["statusCode"] == 422
        assert resp["body"]["error"]["code"] == "TEMPLATE-012"

    def test_the_refusal_names_the_gate_in_actionable_terms(
        self, invoke, claims, started, monkeypatch
    ):
        monkeypatch.setenv("PLATFORM_VERSION", "1.0.0")
        _seed_package(min_platform_version="99.0.0")
        message = _post(invoke, claims, PACKAGE_PATH)["body"]["error"]["message"]
        # The specific version, not just "ineligible" — a user with "ineligible" has
        # nothing to act on.
        assert "99.0.0" in message

    def test_a_blocked_entry_is_refused_with_template_025(self, invoke, claims, started):
        # Administratively disabled: no gate has to fail. A separate code because the
        # remedy is "ask an administrator", not "change the deployment".
        _seed_gated(importability_state="blocked")
        resp = _post(invoke, claims, PACKAGE_PATH)
        assert resp["statusCode"] == 409
        assert resp["body"]["error"]["code"] == "TEMPLATE-025"
        assert "administrator" in resp["body"]["error"]["message"]

    def test_a_refused_submission_creates_no_job(self, invoke, claims, started):
        # A job that can never run is a row in the user's history that only ever says
        # "failed".
        _seed_gated(importability_state="blocked")
        _post(invoke, claims, PACKAGE_PATH)
        assert _jobs() == []
        assert started == []

    def test_a_capability_gate_refuses_with_template_011(
        self, invoke, claims, started, monkeypatch
    ):
        monkeypatch.setenv("PLATFORM_CAPABILITIES", "assets")
        _seed_package(required_capabilities=["quantum-compute"])
        resp = _post(invoke, claims, PACKAGE_PATH)
        assert resp["statusCode"] == 409
        assert resp["body"]["error"]["code"] == "TEMPLATE-011"
        # A different code from the version gate, because "update the platform" and
        # "this capability is unavailable" are different remedies.
        assert "quantum-compute" in resp["body"]["error"]["message"]


class TestWarningOnlyProceeds:
    def test_a_failing_gate_under_warning_only_still_creates_the_job(
        self, invoke, claims, started, monkeypatch
    ):
        monkeypatch.setenv("PLATFORM_VERSION", "1.0.0")
        _seed_gated(importability_state="warning_only", min_platform_version="99.0.0")
        resp = _post(invoke, claims, PACKAGE_PATH)
        assert resp["statusCode"] == 202
        assert len(_jobs()) == 1

    def test_the_gap_is_recorded_on_the_job_not_only_logged(
        self, invoke, claims, started, monkeypatch
    ):
        # The operator who reads the job later is the person who needs to know it ran
        # with a requirement unverified.
        monkeypatch.setenv("PLATFORM_VERSION", "1.0.0")
        _seed_gated(importability_state="warning_only", min_platform_version="99.0.0")
        data = _post(invoke, claims, PACKAGE_PATH)["body"]["data"]
        assert any("min_platform_version" in w for w in data["warnings"])

    def test_the_warning_survives_to_the_job_read(self, invoke, claims, started, monkeypatch):
        monkeypatch.setenv("PLATFORM_VERSION", "1.0.0")
        _seed_gated(importability_state="warning_only", min_platform_version="99.0.0")
        job_id = _post(invoke, claims, PACKAGE_PATH)["body"]["data"]["jobId"]
        read = invoke(
            "GET",
            f"/templates/imports/{job_id}",
            claims=claims(tenant=TENANT, permissions="templates:read"),
        )["body"]["data"]
        assert any("min_platform_version" in w for w in read["warnings"])

    def test_the_eligibility_block_says_it_proceeds_despite_not_being_clean(
        self, invoke, claims, started, monkeypatch
    ):
        monkeypatch.setenv("PLATFORM_VERSION", "1.0.0")
        _seed_gated(importability_state="warning_only", min_platform_version="99.0.0")
        eligibility = _post(invoke, claims, PACKAGE_PATH)["body"]["data"]["eligibility"]
        assert eligibility["importable"] is False
        assert eligibility["proceeds"] is True
        assert eligibility["outcome"] == "warning_only"

    def test_a_clean_job_carries_no_warnings(self, invoke, claims, started):
        _seed_package()
        assert _post(invoke, claims, PACKAGE_PATH)["body"]["data"]["warnings"] == []


class TestPreviewStillShowsTheBlockedPlan:
    def test_a_preview_of_a_blocked_entry_is_not_refused(self, invoke, claims, monkeypatch):
        # Preview is a dry run: showing the plan plus the gate is the useful answer, and
        # refusing it would hide what the entry would have created.
        monkeypatch.setenv("PLATFORM_VERSION", "1.0.0")
        _seed_package(min_platform_version="99.0.0")
        resp = _post(invoke, claims, "/templates/packages/pkg-1/releases/1.0.0/preview")
        assert resp["statusCode"] == 200
        assert resp["body"]["data"]["eligibility"]["proceeds"] is False
        assert resp["body"]["data"]["plan"]["resources"]
