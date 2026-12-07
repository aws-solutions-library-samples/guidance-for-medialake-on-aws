"""Bulk version update-availability, governed by the browse verb.

The endpoint's whole value is what it refuses to say: a hidden or
targeting-excluded entry produces no newer-version answer, because the nudge
would disclose a catalog page the tenant cannot browse. The affirmative half —
newest published, non-deprecated, SemVer-ordered — is asserted per plane.

"""

from __future__ import annotations

import deps
import pytest
from domain.lineage import ResourceLineage

from .test_preview_routes import _seed_internal, _seed_package

pytestmark = pytest.mark.usefixtures("templates_backend")

TENANT = "t-1"
READ = "templates:read"
SYSTEM = "SYSTEM"


def _lineage(
    *,
    tenant=TENANT,
    destination="pipelines",
    runtime_id="pipe-1",
    plane="package",
    entry_id="pkg-1",
    version="1.0.0",
):
    deps.imports_repo().put_lineage(
        tenant_id=tenant,
        rows=[
            ResourceLineage(
                destination=destination,
                runtime_resource_id=runtime_id,
                plane=plane,
                entry_id=entry_id,
                entry_version=version,
                resource_logical_id="app",
                job_id="job-1",
            )
        ],
    )


def _seed_release(version: str, *, publication_state: str = "published") -> None:
    """Add one more release to pkg-1 without re-seeding its immutable resources."""
    from domain.models import PackageRelease

    deps.repo().put_package_release(
        PackageRelease(
            package_id="pkg-1",
            package_release_version=version,
            publication_state=publication_state,
            resolved_resources=[],
        )
    )


def _update_availability(invoke, claims, refs, *, tenant=TENANT, permissions=READ):
    return invoke(
        "POST",
        "/templates/update-availability",
        claims=claims(tenant=tenant, permissions=permissions),
        body={"refs": refs},
    )


def _one(invoke, claims, *, runtime_id="pipe-1", **kw):
    resp = _update_availability(
        invoke, claims, [{"destination": "pipelines", "runtime_resource_id": runtime_id}], **kw
    )
    assert resp["statusCode"] == 200, resp["body"]
    items = resp["body"]["data"]["items"]
    assert len(items) == 1
    return items[0]


class TestNewestVisibleVersion:
    def test_a_newer_published_release_reports_update_available(self, invoke, claims) -> None:
        _seed_package(version="1.0.0")
        _seed_release("1.2.0")
        _lineage(version="1.0.0")
        row = _one(invoke, claims)
        assert row["status"] == "update_available"
        assert row["importedVersion"] == "1.0.0"
        assert row["newestVisibleVersion"] == "1.2.0"
        assert row["entry"] == {"plane": "package", "entryId": "pkg-1"}
        # The route to the *remedy*. Until this field existed the chip's only
        # click-through was the catalog, whose one button is a fresh import — which makes
        # a second independent resource and leaves this one stale forever.
        assert row["sourceJobId"] == "job-1"

    def test_a_current_row_carries_no_route_to_an_update(self, invoke, claims) -> None:
        """A route to an action is a disclosure that the action is worth taking — the same
        rule ``newestVisibleVersion`` follows."""
        _seed_package(version="1.2.0")
        _lineage(version="1.2.0")
        row = _one(invoke, claims)
        assert "sourceJobId" not in row

    def test_running_the_newest_version_is_current(self, invoke, claims) -> None:
        _seed_package(version="1.2.0")
        _lineage(version="1.2.0")
        row = _one(invoke, claims)
        assert row["status"] == "current"
        assert "newestVisibleVersion" not in row

    def test_newest_means_semver_order_not_write_order(self, invoke, claims) -> None:
        """A back-port published after 2.0.0 must not read as the newest."""
        _seed_package(version="2.0.0")
        _seed_release("1.1.0")  # written later, semantically older
        _lineage(version="2.0.0")
        assert _one(invoke, claims)["status"] == "current"

    def test_a_deprecated_release_is_never_the_answer(self, invoke, claims) -> None:
        _seed_package(version="1.0.0")
        _seed_release("2.0.0", publication_state="deprecated")
        _lineage(version="1.0.0")
        row = _one(invoke, claims)
        # 2.0.0 exists but is deprecated: nudging toward it would recommend the
        # thing the catalog says to stop building on.
        assert row["status"] == "current"

    def test_internal_template_plane_answers_from_its_versions(self, invoke, claims) -> None:
        _seed_internal(owner=SYSTEM, version="1.0.0")
        from domain.models import TemplateVersion

        deps.repo().put_template_version(
            SYSTEM,
            TemplateVersion(template_id="tpl-1", version="1.4.0", domain="pipeline"),
        )
        _lineage(plane="internal_template", entry_id="tpl-1", version="1.0.0")
        row = _one(invoke, claims)
        assert row["status"] == "update_available"
        assert row["newestVisibleVersion"] == "1.4.0"

    def test_a_deprecated_internal_version_is_excluded(self, invoke, claims) -> None:
        _seed_internal(owner=SYSTEM, version="1.0.0")
        from domain.models import TemplateVersion

        deps.repo().put_template_version(
            SYSTEM,
            TemplateVersion(
                template_id="tpl-1", version="9.0.0", domain="pipeline", is_deprecated=True
            ),
        )
        _lineage(plane="internal_template", entry_id="tpl-1", version="1.0.0")
        assert _one(invoke, claims)["status"] == "current"


class TestBrowseVerbGovernsDisclosure:
    def test_a_hidden_entry_never_produces_a_newer_version_answer(self, invoke, claims) -> None:
        """Hidden = importable by direct reference, absent from browse.

        The detail/import verbs would admit it; update-availability deliberately does not —
        this is the AC that pins the verb choice.
        """
        _seed_package(version="1.0.0", availability_state="hidden")
        _seed_release("3.0.0")
        _lineage(version="1.0.0")
        row = _one(invoke, claims)
        assert row["status"] == "source_unavailable"
        assert "newestVisibleVersion" not in row
        assert "importedVersion" not in row

    def test_a_tenant_retargeted_away_after_importing_learns_nothing(self, invoke, claims) -> None:
        from domain.models import TenantAvailability

        _seed_package(
            version="3.0.0",
            targeting=TenantAvailability(mode="deny_tenants", tenant_ids=[TENANT]),
        )
        _lineage(version="1.0.0")
        row = _one(invoke, claims)
        assert row["status"] == "source_unavailable"
        # No version facts at all: not the newest, not even the comparison basis.
        # ``sourceState`` is admitted precisely because it is NOT a version fact —
        # and here it is the undifferentiated value, which is the whole point:
        # naming targeting as the reason would disclose the governance decision.
        # ``state`` is the cross-resource alias of ``status`` (same value, added so
        # every domain answers one shape) — it is not a version fact and discloses
        # nothing ``status`` did not. The set stays exact on purpose: this is the
        # non-disclosure invariant, and a NEW key here must be a deliberate decision.
        assert set(row) == {
            "destination",
            "runtimeResourceId",
            "status",
            "state",
            "entry",
            "sourceState",
        }
        assert row["sourceState"] == "unavailable"

    def test_an_entry_that_no_longer_resolves_says_so_plainly(self, invoke, claims) -> None:
        # Lineage points at a package that was never (or is no longer) in the
        # catalog. 200 with a plain status — one dead row must not error a page.
        _lineage(entry_id="pkg-gone", version="1.0.0")
        row = _one(invoke, claims)
        assert row["status"] == "source_unavailable"

    def test_another_tenants_lineage_is_invisible(self, invoke, claims) -> None:
        """Lineage reads are tenant-partitioned: t-2 asking about t-1's pipeline
        gets no_lineage, not t-1's provenance."""
        _seed_package(version="1.0.0")
        _lineage(tenant="t-1", version="1.0.0")
        row = _one(invoke, claims, tenant="t-2")
        assert row["status"] == "no_lineage"


class TestPlainAnswers:
    def test_no_lineage_is_a_status_not_an_error(self, invoke, claims) -> None:
        row = _one(invoke, claims, runtime_id="pipe-hand-made")
        assert row["status"] == "no_lineage"
        assert "entry" not in row

    def test_mixed_page_answers_every_ref(self, invoke, claims) -> None:
        _seed_package(version="1.0.0")
        _seed_release("1.2.0")
        _lineage(runtime_id="pipe-old", version="1.0.0")
        _lineage(runtime_id="pipe-new", version="1.2.0")

        resp = _update_availability(
            invoke,
            claims,
            [
                {"destination": "pipelines", "runtime_resource_id": "pipe-old"},
                {"destination": "pipelines", "runtime_resource_id": "pipe-new"},
                {"destination": "pipelines", "runtime_resource_id": "pipe-none"},
                # A duplicate collapses to one row rather than two answers.
                {"destination": "pipelines", "runtime_resource_id": "pipe-old"},
            ],
        )
        assert resp["statusCode"] == 200
        by_id = {row["runtimeResourceId"]: row["status"] for row in resp["body"]["data"]["items"]}
        assert by_id == {
            "pipe-old": "update_available",
            "pipe-new": "current",
            "pipe-none": "no_lineage",
        }

    def test_the_page_cap_is_enforced(self, invoke, claims) -> None:
        refs = [
            {"destination": "pipelines", "runtime_resource_id": f"pipe-{index}"}
            for index in range(101)
        ]
        assert _update_availability(invoke, claims, refs)["statusCode"] == 400

    def test_an_empty_ref_list_is_refused(self, invoke, claims) -> None:
        assert _update_availability(invoke, claims, [])["statusCode"] == 400

    def test_read_permission_is_required(self, invoke, claims) -> None:
        resp = _update_availability(
            invoke,
            claims,
            [{"destination": "pipelines", "runtime_resource_id": "p"}],
            permissions="templates:import",
        )
        assert resp["statusCode"] == 403


class TestSourceStateDisclosure:
    """``sourceState`` — why an unavailable source stopped resolving (3.8).

    One distinction, and only one: a **deprecation** is a lifecycle transition of
    content this tenant already holds, so withholding it is the option with a cost
    (they keep building on an abandoned source while the platform knew). Every
    other reason is a governance decision about *visibility*, and naming it would
    disclose exactly what the browse verb refused — so they all collapse into one
    undifferentiated answer.
    """

    def test_a_deprecated_source_says_deprecated(self, invoke, claims) -> None:
        _seed_package(version="1.0.0", publication_state="deprecated")
        _lineage(version="1.0.0")
        row = _one(invoke, claims)
        assert row["status"] == "source_unavailable"
        assert row["sourceState"] == "deprecated"

    def test_a_deprecated_source_still_carries_no_version_facts(self, invoke, claims) -> None:
        """Knowing the source was retired must not become knowing what replaced it."""
        _seed_package(version="1.0.0", publication_state="deprecated")
        _seed_release("5.0.0")
        _lineage(version="1.0.0")
        row = _one(invoke, claims)
        assert "newestVisibleVersion" not in row
        assert "importedVersion" not in row

    def test_a_hidden_source_does_not_claim_deprecation(self, invoke, claims) -> None:
        _seed_package(version="1.0.0", availability_state="hidden")
        _lineage(version="1.0.0")
        assert _one(invoke, claims)["sourceState"] == "unavailable"

    def test_a_disabled_source_does_not_claim_deprecation(self, invoke, claims) -> None:
        _seed_package(version="1.0.0", availability_state="disabled")
        _lineage(version="1.0.0")
        assert _one(invoke, claims)["sourceState"] == "unavailable"

    def test_a_source_that_never_existed_is_undifferentiated(self, invoke, claims) -> None:
        _lineage(entry_id="pkg-gone", version="1.0.0")
        assert _one(invoke, claims)["sourceState"] == "unavailable"

    def test_a_withdrawn_internal_template_is_undifferentiated(self, invoke, claims) -> None:
        """Internal templates have no root ``publication_state``: withdrawal is the
        soft delete, and there is no deprecated-but-present state to name."""
        _seed_internal(owner=SYSTEM, version="1.0.0")
        deps.repo().soft_delete_internal_template(SYSTEM, "tpl-1", actor="admin")
        _lineage(plane="internal_template", entry_id="tpl-1", version="1.0.0")
        row = _one(invoke, claims)
        assert row["status"] == "source_unavailable"
        assert row["sourceState"] == "unavailable"

    def test_a_deprecated_standalone_resource_root_says_deprecated(self, invoke, claims) -> None:
        """The resource plane carries the entity-view seeds, so it is the plane 3.8
        actually reads — asserted separately from the package plane rather than
        assumed to share a code path."""
        from domain.models import StandaloneResourceRoot

        deps.repo().put_standalone_root(
            StandaloneResourceRoot(
                standalone_resource_id="person-entity-view",
                name="Person Entity View",
                kind="entity-view",
                publication_state="deprecated",
            )
        )
        _lineage(
            destination="entity-views",
            runtime_id="person",
            plane="resource",
            entry_id="person-entity-view",
            version="1.0.0",
        )
        resp = _update_availability(
            invoke, claims, [{"destination": "entity-views", "runtime_resource_id": "person"}]
        )
        row = resp["body"]["data"]["items"][0]
        assert row["status"] == "source_unavailable"
        assert row["sourceState"] == "deprecated"

    def test_a_resolving_source_carries_no_source_state(self, invoke, claims) -> None:
        """``sourceState`` describes an UNAVAILABLE source. On a row that resolved
        it would be a second, redundant way to say ``status`` — and a consumer
        switching on it would render "unavailable" for a healthy view."""
        _seed_package(version="1.0.0")
        _seed_release("1.2.0")
        _lineage(version="1.0.0")
        assert "sourceState" not in _one(invoke, claims)

    def test_no_lineage_carries_no_source_state(self, invoke, claims) -> None:
        assert "sourceState" not in _one(invoke, claims, runtime_id="pipe-hand-made")


class TestSharedContractShape:
    """Templates must answer the SAME field names as nodes/prompts/schemas/agents.

    The standardisation's one claim is that every domain answers one shape. Templates
    predates it and kept ``status``/``importedVersion``/``newestVisibleVersion``, so a
    consumer could not treat the five uniformly. The shared names are added
    additively — the legacy ones stay for the entities gateway and existing clients.
    """

    def test_current_carries_state_and_current_version(self, invoke, claims) -> None:
        _seed_package(version="1.0.0")
        _lineage(version="1.0.0")
        row = _one(invoke, claims)
        assert row["status"] == "current"
        assert row["state"] == "current"
        assert row["currentVersion"] == "1.0.0"
        # Nothing newer, so no target and no remedy on the shared shape either.
        assert "latestVersion" not in row
        assert "remedy" not in row

    def test_update_available_carries_latest_version_and_a_template_update_remedy(
        self, invoke, claims
    ) -> None:
        _seed_package(version="2.0.0")
        _lineage(version="1.0.0")
        row = _one(invoke, claims)
        assert row["state"] == "update_available"
        assert row["currentVersion"] == "1.0.0"
        assert row["latestVersion"] == "2.0.0"
        assert row["remedy"]["kind"] == "template_update"
        # The route to the remedy is the source job, same as the legacy field.
        assert row["remedy"]["sourceJobId"] == row["sourceJobId"]

    def test_no_lineage_carries_state_but_no_version_facts(self, invoke, claims) -> None:
        row = _one(invoke, claims)
        assert row["status"] == "no_lineage"
        assert row["state"] == "no_lineage"
        assert "currentVersion" not in row
        assert "latestVersion" not in row
        assert "remedy" not in row
