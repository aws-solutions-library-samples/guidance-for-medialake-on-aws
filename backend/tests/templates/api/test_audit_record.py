"""The audit record's shape and its redaction rule.

Lives under ``tests/templates/api/`` because ``rbac`` is a bare import that only
resolves under this package's conftest sys.path (the Lambda import style).

The redaction assertions are the point: a governance audit trail that quietly
accumulates template variables becomes a secret store, which is worse than no
trail at all — it is a new place secrets leak from, with retention.

"""

from __future__ import annotations

import pytest
import rbac

from shared_utilities.request_context import RequestContext


def _ctx(**over):
    return RequestContext(tenant_id=over.get("tenant", "t-1"), user_id=over.get("user", "u-9"))


class TestAuditStateReduction:
    def test_scalars_and_scalar_lists_are_kept(self) -> None:
        """The record says what changed; it is not a payload dump.

        A flat list of ids is the audited fact for targeting, so it stays. Dropping
        it would make an allow-list change audit as an identical before and after.
        """
        reduced = rbac._audit_state(
            {"mode": "deny_tenants", "tenant_ids": ["t-2"], "name": "pkg", "count": 3}
        )
        assert reduced == {
            "mode": "deny_tenants",
            "tenant_ids": ["t-2"],
            "name": "pkg",
            "count": 3,
        }

    def test_nested_structures_are_still_dropped(self) -> None:
        """Nesting is where an unreviewed payload can hide."""
        reduced = rbac._audit_state(
            {
                "mode": "deny_tenants",
                "nested": {"deep": "value"},
                "rows": [{"secret": "s3cret"}],
            }
        )
        assert reduced == {"mode": "deny_tenants"}
        assert "s3cret" not in str(reduced)

    def test_a_long_list_is_capped_and_counted(self) -> None:
        """Enough to recognise the decision, not enough to flood the log."""
        reduced = rbac._audit_state({"tenant_ids": [f"t-{i}" for i in range(60)]})
        assert len(reduced["tenant_ids"]) == rbac._AUDIT_LIST_CAP
        assert reduced["tenant_ids_count"] == 60

    @pytest.mark.parametrize("secret_key", ["variables", "body", "secrets", "credentials", "token"])
    def test_secret_bearing_keys_are_never_audited(self, secret_key) -> None:
        reduced = rbac._audit_state({secret_key: "s3cret", "mode": "all_tenants"})
        assert secret_key not in reduced
        assert "s3cret" not in str(reduced)

    def test_absent_state_stays_absent(self) -> None:
        """A create has no prior state; ``null`` would imply an empty one."""
        assert rbac._audit_state(None) is None

    def test_pydantic_models_are_accepted(self) -> None:
        from domain.models import TenantAvailability

        reduced = rbac._audit_state(TenantAvailability(mode="deny_tenants", tenant_ids=["t-2"]))
        assert reduced == {"mode": "deny_tenants", "tenant_ids": ["t-2"]}

    def test_non_mapping_state_passes_through(self) -> None:
        assert rbac._audit_state("deleted") == "deleted"


class TestAuditEmission:
    def test_audit_does_not_raise_without_optional_state(self) -> None:
        rbac.audit("thing_read", _ctx())

    def test_audit_accepts_before_and_after(self) -> None:
        rbac.audit(
            "availability_updated",
            _ctx(),
            package_id="p",
            before={"mode": "all_tenants"},
            after={"mode": "deny_tenants"},
        )

    def test_service_principal_actor_is_labelled(self) -> None:
        """A service call has no user id; the actor must still be attributable."""
        ctx = RequestContext(tenant_id="t-1", user_id="")
        rbac.audit("published", ctx)


class TestAvailabilityRoutesAudit:
    """The governance mutations must record before/after, not just the new value."""

    def test_package_availability_records_the_prior_targeting(
        self, invoke, templates_backend, claims, monkeypatch
    ) -> None:
        import deps
        from domain.models import Package

        deps.repo().put_package(Package(package_id="p", name="P"))

        captured: list[dict] = []
        original = rbac.audit

        def _spy(action, ctx, **fields):
            captured.append({"action": action, **fields})
            return original(action, ctx, **fields)

        monkeypatch.setattr(rbac, "audit", _spy)

        resp = invoke(
            "PUT",
            "/templates/packages/p/availability",
            claims=claims(permissions="templates:admin"),
            body={"tenantAvailability": {"mode": "deny_tenants", "tenantIds": ["t-9"]}},
        )
        assert resp["statusCode"] == 200, resp["body"]
        record = next(r for r in captured if r["action"] == "package_availability_updated")
        assert record["before"]["mode"] == "all_tenants"
        assert record["after"]["mode"] == "deny_tenants"
