"""Target which tenants can see an external catalog entry.

Targeting is the catalog's only runtime-authored state. Everything else about an
entry comes from a manifest and is regenerated on every re-seed; this is not, which
is why the acceptance criteria single it out as the thing the migration runbook must
export and re-apply, and why the tests below spend as much attention on what must
*survive* a re-publish as on what a write does.

"""

from __future__ import annotations

import deps
import pytest
from domain.models import Package, StandaloneResourceRoot, TenantAvailability

ADMIN = "templates:admin"
READ = "templates:read"
IMPORT = "templates:import,templates:read"


def _seed_package(package_id="p1", **kw):
    package = Package(package_id=package_id, name="Suite", latest_release_version="1.0.0", **kw)
    deps.repo().put_package(package)
    return package


def _set_targeting(invoke, claims, package_id, mode, tenant_ids=(), permissions=ADMIN):
    return invoke(
        "PUT",
        f"/templates/packages/{package_id}/availability",
        claims=claims(permissions=permissions),
        body={"tenant_availability": {"mode": mode, "tenant_ids": list(tenant_ids)}},
    )


# ---------------------------------------------------------------------------
# The three targeting modes
# ---------------------------------------------------------------------------


class TestTargetingModes:
    def test_all_tenants_is_the_default(self, invoke, templates_backend, claims) -> None:
        _seed_package()
        assert deps.repo().get_package("p1").tenant_availability.mode == "all_tenants"

    @pytest.mark.parametrize(
        ("mode", "tenant_ids"),
        [
            ("all_tenants", []),
            ("allow_tenants", ["t-5", "t-6"]),
            ("deny_tenants", ["t-2"]),
        ],
    )
    def test_each_mode_is_accepted_and_persisted(
        self, invoke, templates_backend, search_stub, claims, mode, tenant_ids
    ) -> None:
        _seed_package()
        resp = _set_targeting(invoke, claims, "p1", mode, tenant_ids)
        assert resp["statusCode"] == 200, resp["body"]
        stored = deps.repo().get_package("p1")
        assert stored.tenant_availability.mode == mode
        assert stored.tenant_availability.tenant_ids == tenant_ids

    def test_an_unknown_mode_is_refused(self, invoke, templates_backend, claims) -> None:
        _seed_package()
        resp = _set_targeting(invoke, claims, "p1", "sometimes", ["t-5"])
        assert resp["statusCode"] == 400, resp["body"]

    def test_the_write_touches_only_the_governance_attributes(
        self, invoke, templates_backend, search_stub, claims
    ) -> None:
        """A narrow ``UpdateItem``, not a read-modify-write of the whole root.

        The failure a full ``PutItem`` produces is quiet and bidirectional: a publish
        landing between the route's read and its write is lost, and a targeting
        change made from a stale read reverts the content fields it happens to carry.
        """
        _seed_package(description="Original", tags=["a"])
        # Simulate a concurrent publish landing after the route would have read.
        deps.repo().put_package(
            Package(
                package_id="p1",
                name="Suite v2",
                description="Republished",
                tags=["a", "b"],
                latest_release_version="2.0.0",
            )
        )
        assert _set_targeting(invoke, claims, "p1", "deny_tenants", ["t-2"])["statusCode"] == 200

        stored = deps.repo().get_package("p1")
        assert stored.tenant_availability.mode == "deny_tenants"
        # Content from the concurrent publish is intact.
        assert stored.name == "Suite v2"
        assert stored.description == "Republished"
        assert stored.latest_release_version == "2.0.0"

    def test_targeting_a_nonexistent_entry_creates_no_stub(
        self, invoke, templates_backend, claims
    ) -> None:
        """A governance-only item would satisfy the projector's ``entity_type`` gate
        and land in browse as a nameless entry, so the write is conditional."""
        resp = _set_targeting(invoke, claims, "ghost", "allow_tenants", ["t-5"])
        assert resp["statusCode"] == 404
        assert resp["body"]["error"]["code"] == "TEMPLATE-001"
        assert deps.repo().get_package("ghost") is None

    def test_non_admin_is_refused(self, invoke, templates_backend, claims) -> None:
        _seed_package()
        resp = _set_targeting(invoke, claims, "p1", "deny_tenants", ["t-2"], permissions=READ)
        assert resp["statusCode"] == 403


# ---------------------------------------------------------------------------
# Audited, and reflected in browse
# ---------------------------------------------------------------------------


class TestTargetingIsAudited:
    def test_audit_carries_actor_timestamp_and_before_after(
        self, invoke, templates_backend, search_stub, claims, caplog
    ) -> None:
        import logging

        _seed_package()
        _set_targeting(invoke, claims, "p1", "allow_tenants", ["t-5"])
        with caplog.at_level(logging.INFO):
            _set_targeting(invoke, claims, "p1", "deny_tenants", ["t-9"])

        audits = [
            r
            for r in caplog.records
            if r.getMessage() == "templates.audit"
            and getattr(r, "audit_action", "") == "package_availability_updated"
        ]
        assert audits, "no availability audit record emitted"
        record = audits[-1]
        assert record.actor == "u-1"
        assert record.tenant_id == "t-1"
        assert record.package_id == "p1"
        assert record.before == {"mode": "allow_tenants", "tenant_ids": ["t-5"]}
        assert record.after == {"mode": "deny_tenants", "tenant_ids": ["t-9"]}
        # A timestamp is present on every emitted record — the logger supplies it, so
        # an audit record cannot be written without one.
        assert record.created > 0

    def test_browse_reflects_the_change_without_waiting_for_a_stream(
        self, invoke, templates_backend, search_stub, claims
    ) -> None:
        _seed_package()
        _set_targeting(invoke, claims, "p1", "allow_tenants", ["t-5"])
        _, doc_id, doc = search_stub.indexed[-1]
        assert doc_id == "package:p1"
        assert doc["tenant_availability_mode"] == "allow_tenants"
        assert doc["allow_tenant_ids"] == ["t-5"]
        assert doc["deny_tenant_ids"] == []
        # The content fields are re-projected from the freshly-written root, not from
        # whatever the route happened to hold.
        assert doc["latest_release_version"] == "1.0.0"


# ---------------------------------------------------------------------------
# An excluded tenant gets the not-found of a nonexistent entry
# ---------------------------------------------------------------------------


class TestExclusionIsIndistinguishableFromNonexistence:
    def _release(self, package_id="p1", version="1.0.0"):
        from domain.models import PackageRelease

        deps.repo().put_package_release(
            PackageRelease(
                package_id=package_id,
                package_release_version=version,
                resolved_resources=[],
            )
        )

    @pytest.mark.parametrize(
        ("mode", "ids"), [("allow_tenants", ["t-5"]), ("deny_tenants", ["t-2"])]
    )
    def test_detail_read_is_404_for_an_excluded_tenant(
        self, invoke, templates_backend, search_stub, claims, mode, ids
    ) -> None:
        _seed_package()
        _set_targeting(invoke, claims, "p1", mode, ids)
        resp = invoke(
            "GET", "/templates/packages/p1", claims=claims(tenant="t-2", permissions=READ)
        )
        assert resp["statusCode"] == 404
        # The same code a genuinely absent entry returns — never a 403, which would
        # confirm the entry exists.
        assert resp["body"]["error"]["code"] == "TEMPLATE-001"
        ghost = invoke(
            "GET", "/templates/packages/nope", claims=claims(tenant="t-2", permissions=READ)
        )
        assert ghost["statusCode"] == resp["statusCode"]
        assert ghost["body"]["error"]["code"] == resp["body"]["error"]["code"]

    def test_import_is_404_for_an_excluded_tenant(
        self, invoke, templates_backend, search_stub, claims
    ) -> None:
        _seed_package()
        self._release()
        _set_targeting(invoke, claims, "p1", "deny_tenants", ["t-2"])
        resp = invoke(
            "POST",
            "/templates/packages/p1/releases/1.0.0/preview",
            claims=claims(tenant="t-2", permissions=IMPORT),
            body={},
        )
        assert resp["statusCode"] == 404
        assert resp["body"]["error"]["code"] == "TEMPLATE-001"

    def test_an_included_tenant_still_sees_it(
        self, invoke, templates_backend, search_stub, claims
    ) -> None:
        _seed_package()
        self._release()
        _set_targeting(invoke, claims, "p1", "deny_tenants", ["t-2"])
        resp = invoke(
            "GET", "/templates/packages/p1", claims=claims(tenant="t-3", permissions=READ)
        )
        assert resp["statusCode"] == 200, resp["body"]


# ---------------------------------------------------------------------------
# The state a re-seed cannot regenerate
# ---------------------------------------------------------------------------


class TestTargetingSurvivesRepublish:
    """real content: no seeder can regenerate targeting, so nothing may reset it.

    A re-publish builds the root from the manifest, and a manifest says nothing about
    who may see the entry. Rebuilding the record wholesale therefore resets targeting
    to its default — and it fails *open*: an entry deliberately withheld from a
    tenant becomes visible to that tenant on the next content ship, from a deployment
    step nobody associates with visibility.
    """

    def test_republishing_a_package_preserves_targeting(self, templates_backend) -> None:
        repo = deps.repo()
        repo.put_package(
            Package(
                package_id="p1",
                name="Suite",
                created_at="2026-01-01T00:00:00Z",
                tenant_availability=TenantAvailability(mode="deny_tenants", tenant_ids=["t-2"]),
                publication_state="draft",
            )
        )
        from infra.publisher import Publisher

        fresh = Package(package_id="p1", name="Suite v2", created_at="2026-07-01T00:00:00Z")
        carried = Publisher._carry_governance(repo.get_package("p1"), fresh)

        assert carried.tenant_availability.mode == "deny_tenants"
        assert carried.tenant_availability.tenant_ids == ["t-2"]
        assert carried.publication_state == "draft"
        # Content is still the manifest's to overwrite.
        assert carried.name == "Suite v2"
        # And a re-publish does not claim to be the first one.
        assert carried.created_at == "2026-01-01T00:00:00Z"

    def test_a_first_publish_has_nothing_to_carry(self, templates_backend) -> None:
        from infra.publisher import Publisher

        fresh = Package(package_id="new", name="New")
        assert Publisher._carry_governance(None, fresh) is fresh

    def test_republishing_a_standalone_resource_preserves_targeting(
        self, templates_backend
    ) -> None:
        from infra.publisher import Publisher

        existing = StandaloneResourceRoot(
            standalone_resource_id="r1",
            name="Prompt",
            kind="prompt",
            tenant_availability=TenantAvailability(mode="allow_tenants", tenant_ids=["t-5"]),
            availability_state="hidden",
        )
        fresh = StandaloneResourceRoot(standalone_resource_id="r1", name="Prompt v2", kind="prompt")
        carried = Publisher._carry_governance(existing, fresh)
        assert carried.tenant_availability.tenant_ids == ["t-5"]
        assert carried.availability_state == "hidden"
        assert carried.name == "Prompt v2"


class TestTargetingExport:
    """The runbook needs one call that answers "what did the admins decide?"."""

    def test_export_returns_only_non_default_rows(
        self, invoke, templates_backend, search_stub, claims
    ) -> None:
        repo = deps.repo()
        _seed_package("p-open")  # left at all_tenants
        _seed_package("p-allow")
        deps.repo().put_standalone_root(
            StandaloneResourceRoot(standalone_resource_id="r-deny", name="P", kind="prompt")
        )
        _set_targeting(invoke, claims, "p-allow", "allow_tenants", ["t-5"])
        invoke(
            "PUT",
            "/templates/resources/r-deny/availability",
            claims=claims(permissions=ADMIN),
            body={"tenant_availability": {"mode": "deny_tenants", "tenant_ids": ["t-2"]}},
        )

        exported = repo.export_tenant_availability()
        by_id = {row["entry_id"]: row for row in exported}
        # The default is recoverable from a re-seed, so exporting it would pad the
        # artifact with no-ops and make an empty export indistinguishable from a
        # failed one.
        assert "p-open" not in by_id
        assert by_id["p-allow"]["entity_type"] == "Package"
        assert by_id["p-allow"]["tenant_availability"] == {
            "mode": "allow_tenants",
            "tenant_ids": ["t-5"],
        }
        assert by_id["r-deny"]["entity_type"] == "StandaloneResourceRoot"
        assert by_id["r-deny"]["tenant_availability"] == {
            "mode": "deny_tenants",
            "tenant_ids": ["t-2"],
        }

    def test_the_export_route_requires_admin(
        self, invoke, templates_backend, search_stub, claims
    ) -> None:
        _seed_package("p-allow")
        _set_targeting(invoke, claims, "p-allow", "allow_tenants", ["t-5"])

        denied = invoke("GET", "/templates/availability", claims=claims(permissions=READ))
        assert denied["statusCode"] == 403

        allowed = invoke("GET", "/templates/availability", claims=claims(permissions=ADMIN))
        assert allowed["statusCode"] == 200, allowed["body"]
        data = allowed["body"]["data"]
        assert data["count"] == 1
        assert data["items"][0]["entryId"] == "p-allow"

    def test_an_export_round_trip_restores_targeting_after_a_reseed(
        self, invoke, templates_backend, search_stub, claims
    ) -> None:
        """The whole point of the seam, end to end.

        Export, wipe the root the way a re-key would, re-seed it from its manifest
        content, then re-apply. Without the export step the last line is unanswerable
        — nothing else in the system remembers.
        """
        repo = deps.repo()
        _seed_package("p1")
        _set_targeting(invoke, claims, "p1", "allow_tenants", ["t-5"])
        exported = repo.export_tenant_availability()
        assert exported

        # A re-seed rebuilds the root from the manifest, which carries no targeting.
        repo.put_package(Package(package_id="p1", name="Suite", latest_release_version="1.0.0"))
        assert repo.get_package("p1").tenant_availability.mode == "all_tenants"

        for row in exported:
            invoke(
                "PUT",
                f"/templates/packages/{row['entry_id']}/availability",
                claims=claims(permissions=ADMIN),
                body={"tenant_availability": row["tenant_availability"]},
            )
        restored = repo.get_package("p1").tenant_availability
        assert restored.mode == "allow_tenants"
        assert restored.tenant_ids == ["t-5"]
