"""Route tests for the import preview.

Driven through the real ``handler()`` so the middleware builds the RequestContext
from the event's claims and RBAC is exercised end to end, against moto-backed
DynamoDB.

The load-bearing assertions are the ones a "does it return 200" test would miss:
nothing is persisted, no job id is issued, an invisible entry answers exactly as a
nonexistent one, and an entry that is visible-but-ineligible still returns its plan
with the gate named.
"""

from __future__ import annotations

import boto3
import pytest

pytestmark = pytest.mark.usefixtures("templates_backend")

TENANT = "t-1"
PERMS = "templates:import"


# ---------------------------------------------------------------------------
# Seeding — writes through the repository so the key shape is the shipped one
# ---------------------------------------------------------------------------


def _repo():
    import deps

    return deps.repo()


def _seed_package(
    *,
    package_id="pkg-1",
    version="1.0.0",
    resources=(("app", "pipeline"), ("greeting", "prompt")),
    edges=(("app", "greeting"),),
    availability_state="active",
    publication_state="published",
    targeting=None,
    min_platform_version=None,
    variables=None,
    importability_state="importable",
    required_capabilities=(),
):
    from domain.manifests import VariableDecl
    from domain.models import (
        Package,
        PackageRelease,
        ResolvedResource,
        StandaloneResourceRecord,
        TenantAvailability,
    )

    repo = _repo()
    repo.put_package(
        Package(
            package_id=package_id,
            name="Sports Review Suite",
            publication_state=publication_state,
            availability_state=availability_state,
            tenant_availability=targeting or TenantAvailability(),
        )
    )
    repo.put_package_release(
        PackageRelease(
            package_id=package_id,
            package_release_version=version,
            resolved_resources=[
                ResolvedResource(
                    resource_logical_id=logical_id,
                    kind=kind,
                    standalone_resource_id=f"res-{logical_id}",
                    resource_version="2.0.0",
                    declared_version_range="^2.0.0",
                )
                for logical_id, kind in resources
            ],
            min_platform_version=min_platform_version,
            importability_state=importability_state,
            required_capabilities=list(required_capabilities),
        )
    )
    for from_id, to_id in edges:
        repo.put_dependency_edge(package_id, version, from_id, to_id, "depends_on")
    for logical_id, kind in resources:
        repo.put_standalone_release(
            StandaloneResourceRecord(
                standalone_resource_id=f"res-{logical_id}",
                resource_version="2.0.0",
                kind=kind,
                variables=[VariableDecl.model_validate(v) for v in (variables or [])],
            )
        )
    return package_id, version


def _seed_standalone(*, resource_id="res-solo", version="1.0.0", kind="prompt", variables=()):
    from domain.manifests import VariableDecl
    from domain.models import StandaloneResourceRecord, StandaloneResourceRoot

    repo = _repo()
    repo.put_standalone_root(
        StandaloneResourceRoot(standalone_resource_id=resource_id, name="Solo", kind=kind)
    )
    repo.put_standalone_release(
        StandaloneResourceRecord(
            standalone_resource_id=resource_id,
            resource_version=version,
            kind=kind,
            variables=[VariableDecl.model_validate(v) for v in variables],
        )
    )
    return resource_id, version


def _seed_internal(*, template_id="tpl-1", version="1.0.0", owner=TENANT, variables=None):
    from domain.models import InternalTemplate, TemplateVersion

    repo = _repo()
    repo.put_internal_template(
        owner, InternalTemplate(template_id=template_id, name="Mine", domain="pipeline")
    )
    repo.put_template_version(
        owner,
        TemplateVersion(
            template_id=template_id,
            version=version,
            domain="pipeline",
            variables=variables if variables is not None else {},
        ),
    )
    return template_id, version


def _preview(invoke, path, *, claims, body=None):
    return invoke("POST", path, claims=claims, body=body if body is not None else {})


# ---------------------------------------------------------------------------


class TestEnvelope:
    def test_a_package_preview_returns_the_plan_in_creation_order(self, invoke, claims):
        _seed_package()
        resp = _preview(
            invoke,
            "/templates/packages/pkg-1/releases/1.0.0/preview",
            claims=claims(tenant=TENANT, permissions=PERMS),
        )
        assert resp["statusCode"] == 200
        plan = resp["body"]["data"]["plan"]
        # app depends on greeting, so greeting is created first.
        assert [r["resourceLogicalId"] for r in plan["resources"]] == ["greeting", "app"]
        assert plan["levels"] == [["greeting"], ["app"]]

    def test_each_resource_carries_its_resolved_exact_version(self, invoke, claims):
        _seed_package()
        resp = _preview(
            invoke,
            "/templates/packages/pkg-1/releases/1.0.0/preview",
            claims=claims(tenant=TENANT, permissions=PERMS),
        )
        for row in resp["body"]["data"]["plan"]["resources"]:
            assert row["resolvedVersion"] == "2.0.0"
            assert row["declaredVersionRange"] == "^2.0.0"

    def test_no_job_id_is_issued(self, invoke, claims):
        _seed_package()
        resp = _preview(
            invoke,
            "/templates/packages/pkg-1/releases/1.0.0/preview",
            claims=claims(tenant=TENANT, permissions=PERMS),
        )
        data = resp["body"]["data"]
        assert data["jobId"] is None
        assert data["preview"] is True

    def test_every_resource_starts_pending_on_both_axes(self, invoke, claims):
        _seed_package()
        resp = _preview(
            invoke,
            "/templates/packages/pkg-1/releases/1.0.0/preview",
            claims=claims(tenant=TENANT, permissions=PERMS),
        )
        rows = resp["body"]["data"]["resourceStates"]
        assert len(rows) == 2
        for row in rows:
            assert row["status"] == "pending"
            assert row["createStatus"] == "pending"
            assert row["rollbackStatus"] == "none"

    def test_the_envelope_offers_no_actions_and_is_not_settled(self, invoke, claims):
        _seed_package()
        data = _preview(
            invoke,
            "/templates/packages/pkg-1/releases/1.0.0/preview",
            claims=claims(tenant=TENANT, permissions=PERMS),
        )["body"]["data"]
        assert data["availableActions"] == []
        assert data["settled"] is False

    def test_counts_come_from_the_server(self, invoke, claims):
        _seed_package()
        data = _preview(
            invoke,
            "/templates/packages/pkg-1/releases/1.0.0/preview",
            claims=claims(tenant=TENANT, permissions=PERMS),
        )["body"]["data"]
        assert data["counts"]["pending"] == 2
        assert data["counts"]["total"] == 2

    def test_the_destination_service_is_named_per_resource(self, invoke, claims):
        _seed_package()
        plan = _preview(
            invoke,
            "/templates/packages/pkg-1/releases/1.0.0/preview",
            claims=claims(tenant=TENANT, permissions=PERMS),
        )["body"]["data"]["plan"]
        by_id = {r["resourceLogicalId"]: r for r in plan["resources"]}
        assert by_id["app"]["destination"] == "pipelines"
        assert by_id["greeting"]["destination"] == "prompts"


class TestPersistsNothing:
    def _item_count(self):
        table = boto3.resource("dynamodb", region_name="us-east-1").Table("test-templates-table")
        return table.scan(Select="COUNT")["Count"]

    def test_a_preview_writes_nothing_at_all(self, invoke, claims):
        _seed_package()
        before = self._item_count()
        _preview(
            invoke,
            "/templates/packages/pkg-1/releases/1.0.0/preview",
            claims=claims(tenant=TENANT, permissions=PERMS),
        )
        assert self._item_count() == before

    def test_a_preview_is_repeatable_and_identical(self, invoke, claims):
        _seed_package()
        args = ("/templates/packages/pkg-1/releases/1.0.0/preview",)
        kwargs = {"claims": claims(tenant=TENANT, permissions=PERMS)}
        first = _preview(invoke, *args, **kwargs)["body"]["data"]
        second = _preview(invoke, *args, **kwargs)["body"]["data"]
        assert first == second


class TestVariables:
    def test_a_variable_with_no_default_is_reported_required_and_missing(self, invoke, claims):
        _seed_package(variables=[{"name": "pipeline_name"}])
        plan = _preview(
            invoke,
            "/templates/packages/pkg-1/releases/1.0.0/preview",
            claims=claims(tenant=TENANT, permissions=PERMS),
        )["body"]["data"]["plan"]
        var = next(v for v in plan["variables"] if v["name"] == "pipeline_name")
        assert var["required"] is True
        assert var["missing"] is True
        assert "pipeline_name" in plan["missingVariables"]
        assert plan["wouldPark"] is True

    def test_supplying_a_value_clears_the_missing_set(self, invoke, claims):
        _seed_package(variables=[{"name": "pipeline_name"}])
        plan = _preview(
            invoke,
            "/templates/packages/pkg-1/releases/1.0.0/preview",
            claims=claims(tenant=TENANT, permissions=PERMS),
            body={"variables": {"pipeline_name": "demo"}},
        )["body"]["data"]["plan"]
        assert plan["missingVariables"] == []
        assert plan["wouldPark"] is False

    def test_a_variable_name_is_never_case_transformed_on_the_wire(self, invoke, claims):
        # Carried as a value, not a key — the camelCase mapper is not injective
        # over user-authored names (slack_channel_id_2 does not round-trip).
        _seed_package(variables=[{"name": "slack_channel_id_2"}])
        plan = _preview(
            invoke,
            "/templates/packages/pkg-1/releases/1.0.0/preview",
            claims=claims(tenant=TENANT, permissions=PERMS),
        )["body"]["data"]["plan"]
        assert [v["name"] for v in plan["variables"]] == ["slack_channel_id_2"]

    def test_a_supplied_value_matches_the_verbatim_name(self, invoke, claims):
        _seed_package(variables=[{"name": "slack_channel_id_2"}])
        plan = _preview(
            invoke,
            "/templates/packages/pkg-1/releases/1.0.0/preview",
            claims=claims(tenant=TENANT, permissions=PERMS),
            body={"variables": {"slack_channel_id_2": "C123"}},
        )["body"]["data"]["plan"]
        assert plan["missingVariables"] == []

    def test_an_opaque_default_keeps_its_own_keys(self, invoke, claims):
        _seed_package(variables=[{"name": "cfg", "default": {"retry_count": 3}}])
        plan = _preview(
            invoke,
            "/templates/packages/pkg-1/releases/1.0.0/preview",
            claims=claims(tenant=TENANT, permissions=PERMS),
        )["body"]["data"]["plan"]
        var = next(v for v in plan["variables"] if v["name"] == "cfg")
        assert var["default"] == {"retry_count": 3}


class TestNotFoundParity:
    """An entry the tenant may not import answers as a nonexistent one."""

    def _resp(self, invoke, claims_fn):
        return _preview(
            invoke,
            "/templates/packages/pkg-1/releases/1.0.0/preview",
            claims=claims_fn(tenant=TENANT, permissions=PERMS),
        )

    def test_a_nonexistent_package_is_404_template_001(self, invoke, claims):
        resp = self._resp(invoke, claims)
        assert resp["statusCode"] == 404
        assert resp["body"]["error"]["code"] == "TEMPLATE-001"

    def test_a_deny_targeted_tenant_gets_the_same_answer(self, invoke, claims):
        from domain.models import TenantAvailability

        _seed_package(
            targeting=TenantAvailability(mode="deny_tenants", tenant_ids=[TENANT]),
        )
        excluded = self._resp(invoke, claims)
        assert excluded["statusCode"] == 404
        assert excluded["body"]["error"]["code"] == "TEMPLATE-001"

    def test_the_two_answers_are_byte_identical_apart_from_correlation(self, invoke, claims):
        # Non-disclosure is only real if the two responses are indistinguishable.
        missing = self._resp(invoke, claims)["body"]["error"]
        from domain.models import TenantAvailability

        _seed_package(targeting=TenantAvailability(mode="deny_tenants", tenant_ids=[TENANT]))
        excluded = self._resp(invoke, claims)["body"]["error"]
        volatile = {"correlationId", "timestamp"}
        assert {k: v for k, v in missing.items() if k not in volatile} == {
            k: v for k, v in excluded.items() if k not in volatile
        }

    def test_a_disabled_entry_is_not_found(self, invoke, claims):
        _seed_package(availability_state="disabled")
        assert self._resp(invoke, claims)["statusCode"] == 404

    def test_an_unpublished_entry_is_not_found(self, invoke, claims):
        _seed_package(publication_state="draft")
        assert self._resp(invoke, claims)["statusCode"] == 404

    def test_a_hidden_entry_is_previewable_by_direct_reference(self, invoke, claims):
        # `hidden` is absent from browse but resolves when addressed
        # directly. Evaluating the `browse` verb here would 404 it wrongly.
        _seed_package(availability_state="hidden")
        assert self._resp(invoke, claims)["statusCode"] == 200

    def test_a_missing_version_is_404_template_002(self, invoke, claims):
        _seed_package()
        resp = _preview(
            invoke,
            "/templates/packages/pkg-1/releases/9.9.9/preview",
            claims=claims(tenant=TENANT, permissions=PERMS),
        )
        assert resp["statusCode"] == 404
        assert resp["body"]["error"]["code"] == "TEMPLATE-002"


class TestEligibility:
    def test_an_eligible_entry_says_so(self, invoke, claims):
        _seed_package()
        data = _preview(
            invoke,
            "/templates/packages/pkg-1/releases/1.0.0/preview",
            claims=claims(tenant=TENANT, permissions=PERMS),
        )["body"]["data"]
        assert data["eligibility"]["importable"] is True
        # The eligibility outcome vocabulary, not the raw gate outcome: the surface reads
        # importable / warning_only / blocked, which is what the UX banner maps.
        assert data["eligibility"]["outcome"] == "importable"
        assert data["eligibility"]["proceeds"] is True

    def test_a_blocked_entry_still_returns_its_plan_with_the_gate_named(
        self, invoke, claims, monkeypatch
    ):
        # BLOCKED is visible-and-flagged, not not-found. Returning 404 here
        # would tell a user an entry does not exist when the real answer is
        # "not on this platform version".
        monkeypatch.setenv("PLATFORM_VERSION", "1.0.0")
        _seed_package(min_platform_version="99.0.0")
        resp = _preview(
            invoke,
            "/templates/packages/pkg-1/releases/1.0.0/preview",
            claims=claims(tenant=TENANT, permissions=PERMS),
        )
        assert resp["statusCode"] == 200
        eligibility = resp["body"]["data"]["eligibility"]
        assert eligibility["importable"] is False
        assert eligibility["outcome"] == "blocked"
        assert eligibility["gate"] == "min_platform_version"
        assert "99.0.0" in eligibility["reason"]
        # The plan is still there — the user can see what would be created.
        assert resp["body"]["data"]["plan"]["resources"]


class TestOtherPlanes:
    def test_a_standalone_resource_preview_plans_exactly_one_resource(self, invoke, claims):
        _seed_standalone(variables=[{"name": "tone", "default": "neutral"}])
        resp = _preview(
            invoke,
            "/templates/resources/res-solo/releases/1.0.0/preview",
            claims=claims(tenant=TENANT, permissions=PERMS),
        )
        assert resp["statusCode"] == 200
        plan = resp["body"]["data"]["plan"]
        assert [r["resourceLogicalId"] for r in plan["resources"]] == ["res-solo"]
        assert plan["entry"]["plane"] == "resource"

    def test_an_internal_template_preview_resolves_from_the_owning_partition(self, invoke, claims):
        _seed_internal(variables={"pipeline_name": {"type": "string", "required": True}})
        resp = _preview(
            invoke,
            "/templates/tpl-1/versions/1.0.0/preview",
            claims=claims(tenant=TENANT, permissions=PERMS),
        )
        assert resp["statusCode"] == 200
        plan = resp["body"]["data"]["plan"]
        assert plan["entry"]["plane"] == "internal_template"
        assert plan["entry"]["ownerTenantId"] == TENANT
        assert plan["missingVariables"] == ["pipeline_name"]

    def test_another_tenants_internal_template_is_unreachable(self, invoke, claims):
        _seed_internal(owner="t-other")
        resp = _preview(
            invoke,
            "/templates/tpl-1/versions/1.0.0/preview",
            claims=claims(tenant=TENANT, permissions=PERMS),
        )
        assert resp["statusCode"] == 404

    def test_a_system_seeded_template_is_previewable_by_any_tenant(self, invoke, claims):
        _seed_internal(owner="SYSTEM")
        resp = _preview(
            invoke,
            "/templates/tpl-1/versions/1.0.0/preview",
            claims=claims(tenant=TENANT, permissions=PERMS),
        )
        assert resp["statusCode"] == 200
        assert resp["body"]["data"]["plan"]["entry"]["ownerTenantId"] == "SYSTEM"


class TestAuthorization:
    def test_preview_requires_the_import_permission(self, invoke, claims):
        _seed_package()
        resp = _preview(
            invoke,
            "/templates/packages/pkg-1/releases/1.0.0/preview",
            claims=claims(tenant=TENANT, permissions="templates:read"),
        )
        assert resp["statusCode"] == 403
        assert resp["body"]["error"]["code"] == "TEMPLATE-003"

    def test_the_permission_check_precedes_the_read(self, invoke, claims):
        # Nothing is seeded: a 403 rather than a 404 proves authorization ran
        # first, so an unauthorized caller cannot probe for existence.
        resp = _preview(
            invoke,
            "/templates/packages/pkg-1/releases/1.0.0/preview",
            claims=claims(tenant=TENANT, permissions=""),
        )
        assert resp["statusCode"] == 403
