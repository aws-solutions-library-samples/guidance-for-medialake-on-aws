"""Tests for catalog browse/discovery routes + tenant visibility (R10).

 (browse, detail, categories, internal list,
TEMPLATE-002) and 10.3/10.5/10.6 (per-tenant availability filter on browse and
exclusion on detail).
"""

from __future__ import annotations

import json

import deps
import pytest
from domain.models import (
    Package,
    PackageRelease,
    ResolvedResource,
    StandaloneResourceRecord,
    StandaloneResourceRoot,
    TenantAvailability,
)

READ = "templates:read"
LIST = "templates:list"


def _seed_package(*, package_id="p1", availability=None) -> None:
    repo = deps.repo()
    repo.put_package(
        Package(
            package_id=package_id,
            name="Sports Review Suite",
            category="review-suite",
            latest_release_version="1.0.0",
            tenant_availability=availability or TenantAvailability(),
        )
    )
    repo.put_package_release(
        PackageRelease(
            package_id=package_id,
            package_release_version="1.0.0",
            resolved_resources=[
                ResolvedResource(
                    resource_logical_id="prompt.review",
                    kind="prompt",
                    standalone_resource_id="review-prompt",
                    resource_version="3.1.2",
                )
            ],
            required_integrations=["slack"],
        )
    )
    repo.put_dependency_edge(package_id, "1.0.0", "pipeline.review", "prompt.review", "references")


# ---------------------------------------------------------------------------
# Browse lists (OpenSearch via search_stub)
# ---------------------------------------------------------------------------


class TestBrowse:
    def test_list_packages_returns_camel_items(self, invoke, search_stub, claims) -> None:
        search_stub.set_hits(
            [{"doc_type": "package", "package_id": "p1", "name": "Suite", "category": "review"}]
        )
        resp = invoke("GET", "/templates/packages", claims=claims(permissions=LIST))
        assert resp["statusCode"] == 200
        items = resp["body"]["data"]["items"]
        assert items[0]["packageId"] == "p1"
        assert "package_id" not in items[0]

    def test_list_packages_injects_tenant_availability_filter(
        self, invoke, search_stub, claims
    ) -> None:
        invoke("GET", "/templates/packages", claims=claims(tenant="t-7", permissions=LIST))
        _, body = search_stub.searches[0]
        serialized = json.dumps(body)
        assert "tenant_availability_mode" in serialized
        assert "all_tenants" in serialized
        assert "t-7" in serialized

    def test_list_internal_unions_the_three_partitions(self, invoke, search_stub, claims) -> None:
        """A catalog read is SYSTEM ∪ PLATFORM ∪ caller.

        The partitions are named explicitly rather than inferred from derived
        ``scope``, so the query states the same union the catalog design does — and so the
        degraded base-table path can be shown to perform the same one.
        """
        invoke("GET", "/templates", claims=claims(tenant="t-7", permissions=LIST))
        _, body = search_stub.searches[0]
        serialized = json.dumps(body)
        # A doc-type `terms` clause, not a `term`: the compiler now takes a set of
        # doc types so the external catalog can be listed as one list.
        assert '"doc_type": ["internal_template"]' in serialized
        assert "SYSTEM" in serialized
        assert "PLATFORM" in serialized
        assert "t-7" in serialized

    def test_resources_filter_by_kind(self, invoke, search_stub, claims) -> None:
        """One facet axis name — ``kind`` — backed by one projection field.

        Previously each route spelled this differently (``resource_kind`` here,
        ``resource_kinds`` on packages, ``domain`` on internal templates), which is
        how a facet count comes to disagree with the rows it counts.
        """
        invoke(
            "GET", "/templates/resources", claims=claims(permissions=LIST), query={"kind": "prompt"}
        )
        _, body = search_stub.searches[0]
        assert {"terms": {"kind": ["prompt"]}} in body["query"]["bool"]["filter"]

    def test_unknown_facet_axis_is_rejected(self, invoke, search_stub, claims) -> None:
        """A typo must be a 400, not a silently unfiltered result set."""
        resp = invoke(
            "GET",
            "/templates/resources",
            claims=claims(permissions=LIST),
            query={"kynd": "prompt"},
        )
        assert resp["statusCode"] == 400
        assert search_stub.searches == []

    def test_reserved_origin_axis_is_refused(self, invoke, search_stub, claims) -> None:
        resp = invoke(
            "GET",
            "/templates/resources",
            claims=claims(permissions=LIST),
            query={"origin": "internal"},
        )
        assert resp["statusCode"] == 400

    def test_page_size_caps_at_100(self, invoke, search_stub, claims) -> None:
        assert (
            invoke(
                "GET",
                "/templates/resources",
                claims=claims(permissions=LIST),
                query={"page_size": "500"},
            )["statusCode"]
            == 400
        )
        ok = invoke(
            "GET",
            "/templates/resources",
            claims=claims(permissions=LIST),
            query={"page_size": "100"},
        )
        assert ok["statusCode"] == 200
        _, body = search_stub.searches[-1]
        assert body["size"] == 100

    def test_default_page_size_is_20(self, invoke, search_stub, claims) -> None:
        invoke("GET", "/templates/resources", claims=claims(permissions=LIST))
        _, body = search_stub.searches[0]
        assert body["size"] == 20

    def test_response_carries_facet_counts_and_sort(self, invoke, search_stub, claims) -> None:
        resp = invoke("GET", "/templates/resources", claims=claims(permissions=LIST))
        summary = resp["body"]["meta"]["summary"]
        # The listing's default is the composite order, packages before resources and
        # alphabetical within each — not `name`, which interleaved the handful of
        # importable packages among seventy-odd individual resources. The summary
        # reports the sort the server ACTUALLY applied, so this is the axis
        # the surface renders its state from.
        assert summary["sort"] == "content_type_name"
        assert summary["degraded"] is False
        assert "kind" in {group["axis"] for group in summary["facets"]}

    def test_facet_axis_names_survive_the_envelope_unchanged(
        self, invoke, search_stub, claims
    ) -> None:
        """``content_type`` on the way in must be ``content_type`` on the way out.

        The envelope camelCases dict *keys*, so the axis is carried as a value.
        Emitting it as a key would answer a ``?content_type=`` query with a
        ``contentType`` group — a rename the frontend query builder would have to
        special-case, which is the drift the closed enum exists to prevent.
        """
        resp = invoke("GET", "/templates/resources", claims=claims(permissions=LIST))
        axes = {group["axis"] for group in resp["body"]["meta"]["summary"]["facets"]}
        assert "content_type" in axes
        assert "required_integration" in axes
        assert "contentType" not in axes

    def test_categories_aggregation(self, invoke, search_stub, claims) -> None:
        search_stub.set_aggregations(
            {"categories": {"buckets": [{"key": "review", "doc_count": 4}]}}
        )
        resp = invoke("GET", "/templates/categories", claims=claims(permissions=LIST))
        assert resp["statusCode"] == 200
        assert resp["body"]["data"]["categories"] == [{"category": "review", "count": 4}]

    def test_browse_requires_list_permission(self, invoke, search_stub, claims) -> None:
        resp = invoke("GET", "/templates/packages", claims=claims(permissions=""))
        assert resp["statusCode"] == 403
        assert resp["body"]["error"]["code"] == "TEMPLATE-003"


# ---------------------------------------------------------------------------
# Detail reads (DynamoDB hydrate)
# ---------------------------------------------------------------------------


class TestDetail:
    def test_get_package_release_detail(self, invoke, templates_backend, claims) -> None:
        _seed_package()
        resp = invoke(
            "GET", "/templates/packages/p1/releases/1.0.0", claims=claims(permissions=READ)
        )
        assert resp["statusCode"] == 200, resp["body"]
        data = resp["body"]["data"]
        assert data["resolvedResources"][0]["resourceLogicalId"] == "prompt.review"
        assert data["dependencyEdges"] == [
            {"from": "pipeline.review", "to": "prompt.review", "type": "references"}
        ]
        assert data["tenantAvailability"]["mode"] == "all_tenants"

    def test_get_package_release_carries_the_referenced_resources_variables(
        self, invoke, templates_backend, claims
    ) -> None:
        """A suite must show what it will ask for, before anyone previews an import.

        A package declares no variables of its own, so the release record has none and
        this read used to serve exactly that: an empty Variables card for every suite,
        no matter what the pipeline it delivers requires. The surface is the union over
        the RESOLVED resources — the same union the import plan computes — so a
        required, default-less variable on a referenced pipeline has to appear here.
        """
        repo = deps.repo()
        _seed_package(package_id="p-vars")
        repo.put_standalone_release(
            StandaloneResourceRecord(
                standalone_resource_id="review-prompt",
                resource_version="3.1.2",
                name="Review Prompt",
                kind="prompt",
                variables=[
                    {
                        "name": "target_bucket_name",
                        "type": "string",
                        "required": True,
                        "description": "Names a bucket in the installer's own account.",
                    },
                    {
                        "name": "prompt_name",
                        "type": "string",
                        "required": False,
                        "default": "Review-Prompt",
                        "substitute_into": "display_name",
                    },
                ],
            )
        )

        resp = invoke(
            "GET", "/templates/packages/p-vars/releases/1.0.0", claims=claims(permissions=READ)
        )
        assert resp["statusCode"] == 200, resp["body"]
        variables = {v["name"]: v for v in resp["body"]["data"]["variables"]}

        assert variables["target_bucket_name"]["required"] is True
        assert variables["target_bucket_name"]["default"] is None
        assert variables["target_bucket_name"]["hasDefault"] is False
        # Attribution matters on a package: the surface spans resources, so "which one
        # asked for this" is the only way to read a name back to a resource.
        assert variables["target_bucket_name"]["declaredBy"] == ["prompt.review"]
        assert variables["prompt_name"]["required"] is False
        assert variables["prompt_name"]["default"] == "Review-Prompt"

    def test_a_package_release_with_no_variables_anywhere_reports_an_empty_surface(
        self, invoke, templates_backend, claims
    ) -> None:
        """Empty must mean "nothing declared", not "never looked" — the two read the
        same on the page, which is why the defect above went unnoticed. ``_seed_package``
        references a release it never writes, so this also covers a dangling ref: the
        read still succeeds rather than losing the whole record.
        """
        _seed_package(package_id="p-novars")
        resp = invoke(
            "GET", "/templates/packages/p-novars/releases/1.0.0", claims=claims(permissions=READ)
        )
        assert resp["statusCode"] == 200, resp["body"]
        assert resp["body"]["data"]["variables"] == []

    def test_a_resource_release_read_reports_derived_requiredness(
        self, invoke, templates_backend, claims
    ) -> None:
        """A no-default variable is required on the resource page too.

        Requiredness is derived (``effective_required``): declared required, **or** no
        default. This read served the stored ``required`` field, which is ``False`` on
        any declaration that did not say otherwise — so a variable an import would park
        on rendered as "Optional" here, while the package read next door called the same
        declaration required. One row, two answers.
        """
        repo = deps.repo()
        repo.put_standalone_root(
            StandaloneResourceRoot(
                standalone_resource_id="needs-a-value", name="Needs A Value", kind="prompt"
            )
        )
        repo.put_standalone_release(
            StandaloneResourceRecord(
                standalone_resource_id="needs-a-value",
                resource_version="1.0.0",
                name="Needs A Value",
                kind="prompt",
                variables=[
                    # Says nothing about requiredness and carries no default.
                    {"name": "target_bucket_name", "type": "string"},
                    {"name": "tone", "type": "string", "default": "neutral"},
                ],
            )
        )

        resp = invoke(
            "GET",
            "/templates/resources/needs-a-value/releases/1.0.0",
            claims=claims(permissions=READ),
        )
        assert resp["statusCode"] == 200, resp["body"]
        variables = {v["name"]: v for v in resp["body"]["data"]["variables"]}

        assert variables["target_bucket_name"]["required"] is True
        assert variables["target_bucket_name"]["hasDefault"] is False
        # A default makes it genuinely optional — the derivation is a disjunction, not a
        # blanket "everything is required".
        assert variables["tone"]["required"] is False
        assert variables["tone"]["default"] == "neutral"

    def test_get_package_release_missing_002(self, invoke, templates_backend, claims) -> None:
        _seed_package()
        resp = invoke(
            "GET", "/templates/packages/p1/releases/9.9.9", claims=claims(permissions=READ)
        )
        assert resp["statusCode"] == 404
        assert resp["body"]["error"]["code"] == "TEMPLATE-002"

    def test_dependencies_endpoint(self, invoke, templates_backend, claims) -> None:
        _seed_package()
        resp = invoke("GET", "/templates/packages/p1/dependencies", claims=claims(permissions=READ))
        assert resp["statusCode"] == 200
        assert resp["body"]["data"]["edges"][0]["type"] == "references"

    def test_deny_tenant_excluded_from_detail(self, invoke, templates_backend, claims) -> None:
        _seed_package(availability=TenantAvailability(mode="deny_tenants", tenant_ids=["t-1"]))
        denied = invoke(
            "GET", "/templates/packages/p1", claims=claims(tenant="t-1", permissions=READ)
        )
        assert denied["statusCode"] == 404  # excluded
        allowed = invoke(
            "GET", "/templates/packages/p1", claims=claims(tenant="t-9", permissions=READ)
        )
        assert allowed["statusCode"] == 200

    def test_allow_tenants_only_lists_listed(self, invoke, templates_backend, claims) -> None:
        _seed_package(
            availability=TenantAvailability(mode="allow_tenants", tenant_ids=["t-allowed"])
        )
        ok = invoke(
            "GET", "/templates/packages/p1", claims=claims(tenant="t-allowed", permissions=READ)
        )
        assert ok["statusCode"] == 200
        no = invoke(
            "GET", "/templates/packages/p1", claims=claims(tenant="t-other", permissions=READ)
        )
        assert no["statusCode"] == 404

    def test_resource_release_detail_and_missing(self, invoke, templates_backend, claims) -> None:
        repo = deps.repo()
        repo.put_standalone_root(
            StandaloneResourceRoot(
                standalone_resource_id="review-prompt",
                name="Review Prompt",
                kind="prompt",
                latest_release_version="3.1.2",
            )
        )
        repo.put_standalone_release(
            StandaloneResourceRecord(
                standalone_resource_id="review-prompt",
                resource_version="3.1.2",
                name="Review Prompt",
                kind="prompt",
            )
        )
        ok = invoke(
            "GET",
            "/templates/resources/review-prompt/releases/3.1.2",
            claims=claims(permissions=READ),
        )
        assert ok["statusCode"] == 200
        assert ok["body"]["data"]["resourceVersion"] == "3.1.2"
        missing = invoke(
            "GET",
            "/templates/resources/review-prompt/releases/9.9.9",
            claims=claims(permissions=READ),
        )
        assert missing["statusCode"] == 404
        assert missing["body"]["error"]["code"] == "TEMPLATE-002"


class TestDegradedBrowse:
    """When the projection is down the route serves a listing and says what it lost."""

    @staticmethod
    def _break_search(search_stub):
        """Fail at the client, not the gateway — that is where a real outage lands."""
        from opensearchpy.exceptions import OpenSearchException

        def _boom(*_args, **_kwargs):
            raise OpenSearchException("projection unavailable")

        search_stub.search = _boom

    def test_listing_is_served_and_flagged_degraded(
        self, invoke, search_stub, templates_backend, claims
    ) -> None:
        self._break_search(search_stub)
        resp = invoke("GET", "/templates", claims=claims(tenant="t-1", permissions=LIST))
        assert resp["statusCode"] == 200, resp["body"]
        summary = resp["body"]["meta"]["summary"]
        assert summary["degraded"] is True
        assert "free_text_search" in summary["withdrawn"]
        assert "facets" in summary["withdrawn"]
        assert summary["ordering"] == "sort_key_lexicographic"

    def test_search_outage_is_not_surfaced_as_a_500(
        self, invoke, search_stub, templates_backend, claims
    ) -> None:
        """An outage must cost features, not availability of the page."""
        self._break_search(search_stub)
        for path in ("/templates", "/templates/packages", "/templates/resources"):
            assert invoke("GET", path, claims=claims(permissions=LIST))["statusCode"] == 200, (
                f"{path} did not degrade"
            )


class TestOneListCatalog:
    """The external catalog is browsed as one list, not per-type routes."""

    def test_catalog_lists_packages_and_resources_together(
        self, invoke, search_stub, claims
    ) -> None:
        search_stub.set_hits(
            [
                {"doc_type": "package", "package_id": "p1", "name": "Suite"},
                {"doc_type": "resource", "standalone_resource_id": "r1", "name": "Prompt"},
            ]
        )
        resp = invoke("GET", "/templates/catalog", claims=claims(permissions=LIST))
        assert resp["statusCode"] == 200
        assert {i["docType"] for i in resp["body"]["data"]["items"]} == {"package", "resource"}

    def test_content_type_is_a_facet_on_that_one_list(self, invoke, search_stub, claims) -> None:
        """The axis is only meaningful over a listing that spans both types.

        Per-type endpoints would make every ``content_type`` count report its own
        type and nothing else, which is a facet that can never inform a choice.
        """
        invoke(
            "GET",
            "/templates/catalog",
            claims=claims(permissions=LIST),
            query={"content_type": "package"},
        )
        _, body = search_stub.searches[0]
        assert {"terms": {"doc_type": ["package"]}} in body["query"]["bool"]["filter"]
        assert "content_type" in body["aggs"]

    def test_the_one_list_still_applies_availability_targeting(
        self, invoke, search_stub, claims
    ) -> None:
        invoke("GET", "/templates/catalog", claims=claims(tenant="t-7", permissions=LIST))
        _, body = search_stub.searches[0]
        serialized = json.dumps(body)
        assert "tenant_availability_mode" in serialized
        assert "t-7" in serialized

    def test_degraded_catalog_serves_both_content_types(
        self, invoke, search_stub, claims, templates_backend
    ) -> None:
        """A degradation that drops half the content types is a scope reduction.

        Degradation may cost features, never visibility — so the
        fallback reads both root shapes, not just packages.
        """
        from opensearchpy.exceptions import OpenSearchException

        def _boom(index, body):  # noqa: ARG001
            raise OpenSearchException("down")

        search_stub.search = _boom

        resp = invoke("GET", "/templates/catalog", claims=claims(tenant="t-7", permissions=LIST))
        assert resp["statusCode"] == 200
        summary = resp["body"]["meta"]["summary"]
        assert summary["degraded"] is True
        # Totals are withdrawn rather than guessed from the page length.
        assert "total_count" in summary["withdrawn"]
        assert summary.get("total") is None


class TestResultCounts:
    """The count line reads "N of TOTAL · filtered from UNFILTERED", server-derived."""

    def test_unnarrowed_listing_reports_one_total_without_a_second_round_trip(
        self, invoke, search_stub, claims
    ) -> None:
        search_stub.set_hits([{"doc_type": "package", "package_id": "p1", "name": "Suite"}])
        search_stub.set_total(8)

        resp = invoke("GET", "/templates/catalog", claims=claims(permissions=LIST))
        summary = resp["body"]["meta"]["summary"]

        assert summary["total"] == 8
        assert summary["unfilteredTotal"] == 8
        # One search: unnarrowed, the matched count *is* the unfiltered total.
        assert len(search_stub.searches) == 1

    def test_a_narrowed_listing_reports_both_totals(self, invoke, search_stub, claims) -> None:
        search_stub.set_hits([{"doc_type": "package", "package_id": "p1", "name": "Suite"}])
        search_stub.set_total(2)

        resp = invoke(
            "GET",
            "/templates/catalog",
            claims=claims(permissions=LIST),
            query={"category": "review"},
        )
        summary = resp["body"]["meta"]["summary"]

        assert summary["total"] == 2
        assert summary["unfilteredTotal"] == 2  # the stub answers both the same
        # Two searches: the second is the unfiltered denominator.
        assert len(search_stub.searches) == 2
        _, unfiltered_body = search_stub.searches[1]
        assert unfiltered_body["size"] == 0
        assert "category" not in json.dumps(unfiltered_body["query"]["bool"]["filter"])

    def test_a_free_text_query_also_asks_for_the_denominator(
        self, invoke, search_stub, claims
    ) -> None:
        invoke("GET", "/templates/catalog", claims=claims(permissions=LIST), query={"q": "review"})
        assert len(search_stub.searches) == 2


class TestEntryDetail:
    """The detail read answers what it creates AND whether it can run.

    The eligibility block is the load-bearing part: the design puts the decision on the
    server, so a client rendering it cannot disagree with the import route that
    will actually enforce it.
    """

    def test_package_root_detail_carries_eligibility_and_a_release_list(
        self, invoke, templates_backend, claims
    ) -> None:
        _seed_package()
        resp = invoke("GET", "/templates/packages/p1", claims=claims(permissions=READ))
        assert resp["statusCode"] == 200
        data = resp["body"]["data"]

        assert data["eligibility"]["importable"] is True
        assert data["eligibility"]["outcome"] == "importable"
        # The version picker's source. Without it the surface can only ever show
        # `latestReleaseVersion` and the version history has nowhere to come from.
        assert [r["version"] for r in data["releases"]] == ["1.0.0"]

    def test_releases_are_ordered_newest_first_by_version_not_by_string(
        self, invoke, templates_backend, claims
    ) -> None:
        """Lexicographic ordering puts 1.10.0 before 1.9.0 — which reads as a rollback."""
        _seed_package()
        repo = deps.repo()
        for version in ("1.9.0", "1.10.0"):
            repo.put_package_release(
                PackageRelease(package_id="p1", package_release_version=version)
            )

        resp = invoke("GET", "/templates/packages/p1", claims=claims(permissions=READ))
        assert [r["version"] for r in resp["body"]["data"]["releases"]] == [
            "1.10.0",
            "1.9.0",
            "1.0.0",
        ]

    def test_release_detail_exposes_declared_range_beside_resolved_version(
        self, invoke, templates_backend, claims
    ) -> None:
        """The surface needs both halves of the resolution, not just the outcome.

        With only the resolved version a reader cannot tell a pinned dependency
        from a range that happened to resolve there.
        """
        repo = deps.repo()
        repo.put_package(Package(package_id="p2", name="Suite", latest_release_version="1.0.0"))
        repo.put_package_release(
            PackageRelease(
                package_id="p2",
                package_release_version="1.0.0",
                resolved_resources=[
                    ResolvedResource(
                        resource_logical_id="prompt.review",
                        kind="prompt",
                        standalone_resource_id="review-prompt",
                        resource_version="3.1.2",
                        declared_version_range="^3.1.0",
                    )
                ],
                manifest_checksum_sha256="abc123",
                source_commit_sha="deadbeef",
                released_at="2026-07-28T00:00:00Z",
            )
        )

        resp = invoke(
            "GET", "/templates/packages/p2/releases/1.0.0", claims=claims(permissions=READ)
        )
        resource = resp["body"]["data"]["resolvedResources"][0]
        assert resource["declaredVersionRange"] == "^3.1.0"
        assert resource["resourceVersion"] == "3.1.2"

    def test_release_detail_carries_the_full_provenance_triple(
        self, invoke, templates_backend, claims
    ) -> None:
        repo = deps.repo()
        repo.put_package(Package(package_id="p3", name="Suite", latest_release_version="1.0.0"))
        repo.put_package_release(
            PackageRelease(
                package_id="p3",
                package_release_version="1.0.0",
                source_commit_sha="deadbeef",
                released_at="2026-07-28T00:00:00Z",
                manifest_checksum_sha256="abc123",
            )
        )
        data = invoke(
            "GET", "/templates/packages/p3/releases/1.0.0", claims=claims(permissions=READ)
        )["body"]["data"]

        assert data["sourceCommitSha"] == "deadbeef"
        assert data["releasedAt"] == "2026-07-28T00:00:00Z"
        assert data["manifestChecksumSha256"] == "abc123"

    def test_release_eligibility_names_the_blocking_gate_in_actionable_terms(
        self, invoke, templates_backend, claims, monkeypatch
    ) -> None:
        monkeypatch.setenv("AWS_REGION", "us-east-1")
        repo = deps.repo()
        repo.put_package(Package(package_id="p4", name="Suite", latest_release_version="1.0.0"))
        repo.put_package_release(
            PackageRelease(
                package_id="p4",
                package_release_version="1.0.0",
                allowed_regions=["eu-west-1"],
            )
        )

        eligibility = invoke(
            "GET", "/templates/packages/p4/releases/1.0.0", claims=claims(permissions=READ)
        )["body"]["data"]["eligibility"]

        assert eligibility["importable"] is False
        assert eligibility["outcome"] == "blocked"
        assert eligibility["gate"] == "region"
        # Actionable: names the region it is in and the regions it needs.
        assert "us-east-1" in eligibility["reason"]
        assert "eu-west-1" in eligibility["reason"]

    def test_release_eligibility_composes_root_targeting_with_release_environment(
        self, invoke, templates_backend, claims, monkeypatch
    ) -> None:
        """Neither record alone answers it.

        A release carries no targeting, so evaluating the release alone would let
        an excluded tenant through; a root carries no `min_platform_version`, so
        evaluating the root alone would never fire a version gate.
        """
        monkeypatch.setenv("PLATFORM_VERSION", "1.0.0")
        repo = deps.repo()
        repo.put_package(Package(package_id="p5", name="Suite", latest_release_version="1.0.0"))
        repo.put_package_release(
            PackageRelease(
                package_id="p5",
                package_release_version="1.0.0",
                min_platform_version="9.0.0",
            )
        )

        eligibility = invoke(
            "GET", "/templates/packages/p5/releases/1.0.0", claims=claims(permissions=READ)
        )["body"]["data"]["eligibility"]
        assert eligibility["gate"] == "min_platform_version"

    def test_standalone_resource_root_is_readable_as_its_own_entry(
        self, invoke, templates_backend, claims
    ) -> None:
        """A resource referenced by a package is reachable as its own entry."""
        repo = deps.repo()
        repo.put_standalone_root(
            StandaloneResourceRoot(
                standalone_resource_id="review-prompt",
                name="Review Prompt",
                kind="prompt",
                latest_release_version="3.1.2",
            )
        )
        repo.put_standalone_release(
            StandaloneResourceRecord(
                standalone_resource_id="review-prompt",
                resource_version="3.1.2",
                kind="prompt",
                checksum_sha256="feedface",
                released_at="2026-07-28T00:00:00Z",
            )
        )

        resp = invoke("GET", "/templates/resources/review-prompt", claims=claims(permissions=READ))
        assert resp["statusCode"] == 200
        data = resp["body"]["data"]
        assert data["name"] == "Review Prompt"
        assert data["eligibility"]["importable"] is True
        assert [r["version"] for r in data["releases"]] == ["3.1.2"]

    def test_an_excluded_tenant_gets_not_found_for_a_resource_root(
        self, invoke, templates_backend, claims
    ) -> None:
        """Exclusion discloses nothing — 404, never 403."""
        deps.repo().put_standalone_root(
            StandaloneResourceRoot(
                standalone_resource_id="secret-prompt",
                name="Secret",
                kind="prompt",
                tenant_availability=TenantAvailability(mode="deny_tenants", tenant_ids=["t-1"]),
            )
        )
        resp = invoke(
            "GET",
            "/templates/resources/secret-prompt",
            claims=claims(tenant="t-1", permissions=READ),
        )
        assert resp["statusCode"] == 404


# ---------------------------------------------------------------------------
# Marking entries the tenant has already imported
# ---------------------------------------------------------------------------


def _mark_imported(*, tenant="t-1", plane="package", entry_id="p1", runtime_ids=("pipe-1",)):
    """Seed the installation the way an install's finalize would."""
    from domain.installations import Installation

    deps.installations_repo().put_installation(
        tenant,
        Installation(
            plane=plane,
            entry_id=entry_id,
            version="1.0.0",
            state="installed",
            resources={f"r{i}": f"pipeline:r{i}" for i, _ in enumerate(runtime_ids)},
            runtime_ids={f"r{i}": rid for i, rid in enumerate(runtime_ids)},
            destinations={f"r{i}": "pipelines" for i, _ in enumerate(runtime_ids)},
            last_job_id="job-1",
            installed_at="2026-07-29T00:00:00Z",
            first_installed_at="2026-07-29T00:00:00Z",
        ),
    )


class TestImportedMarking:
    """The page's own entry ids, resolved as one bounded batch read."""

    def test_an_imported_entry_is_marked_on_the_listing(
        self, invoke, search_stub, templates_backend, claims
    ) -> None:
        _mark_imported(entry_id="p1")
        search_stub.set_hits(
            [
                {"doc_type": "package", "package_id": "p1", "name": "Mine"},
                {"doc_type": "package", "package_id": "p2", "name": "Not mine"},
            ]
        )
        resp = invoke("GET", "/templates/catalog", claims=claims(tenant="t-1", permissions=LIST))
        items = {item["packageId"]: item for item in resp["body"]["data"]["items"]}
        assert items["p1"]["imported"] is True
        assert items["p2"]["imported"] is False

    def test_an_unimported_entry_is_false_rather_than_absent(
        self, invoke, search_stub, templates_backend, claims
    ) -> None:
        # `false` means asked-and-no; absent means nobody asked. Collapsing the two
        # would make a failed lookup render as a confident "you do not have this".
        search_stub.set_hits([{"doc_type": "package", "package_id": "p2", "name": "x"}])
        resp = invoke("GET", "/templates/catalog", claims=claims(tenant="t-1", permissions=LIST))
        assert resp["body"]["data"]["items"][0]["imported"] is False

    def test_the_marking_is_per_tenant(
        self, invoke, search_stub, templates_backend, claims
    ) -> None:
        _mark_imported(tenant="t-1", entry_id="p1")
        search_stub.set_hits([{"doc_type": "package", "package_id": "p1", "name": "Mine"}])
        resp = invoke("GET", "/templates/catalog", claims=claims(tenant="t-2", permissions=LIST))
        assert resp["body"]["data"]["items"][0]["imported"] is False

    def test_the_row_carries_a_path_to_the_live_resources(
        self, invoke, search_stub, templates_backend, claims
    ) -> None:
        _mark_imported(entry_id="p1", runtime_ids=("pipe-1", "pipe-2"))
        search_stub.set_hits([{"doc_type": "package", "package_id": "p1", "name": "Mine"}])
        resp = invoke("GET", "/templates/catalog", claims=claims(tenant="t-1", permissions=LIST))
        record = resp["body"]["data"]["items"][0]["importedEntry"]
        assert record["lastJobId"] == "job-1"
        assert record["liveResourceCount"] == 2
        assert record["destinations"] == ["pipelines"]

    def test_runtime_ids_never_reach_the_listing(
        self, invoke, search_stub, templates_backend, claims
    ) -> None:
        # Up to 100 entries × up to 100 ids, to render one badge.
        _mark_imported(entry_id="p1", runtime_ids=("pipe-1", "pipe-2"))
        search_stub.set_hits([{"doc_type": "package", "package_id": "p1", "name": "Mine"}])
        resp = invoke("GET", "/templates/catalog", claims=claims(tenant="t-1", permissions=LIST))
        assert "pipe-1" not in json.dumps(resp["body"])

    def test_a_resource_row_resolves_on_its_own_id_field(
        self, invoke, search_stub, templates_backend, claims
    ) -> None:
        _mark_imported(plane="resource", entry_id="r1")
        search_stub.set_hits(
            [{"doc_type": "resource", "standalone_resource_id": "r1", "name": "Prompt"}]
        )
        resp = invoke("GET", "/templates/catalog", claims=claims(tenant="t-1", permissions=LIST))
        assert resp["body"]["data"]["items"][0]["imported"] is True

    def test_planes_are_not_conflated(self, invoke, search_stub, templates_backend, claims) -> None:
        # The slug case: the shipped library uses human-readable ids, so a package and
        # a standalone resource can legitimately share one. An unqualified key would
        # mark the wrong row and look completely correct doing it.
        _mark_imported(plane="resource", entry_id="shared-slug")
        search_stub.set_hits(
            [
                {"doc_type": "package", "package_id": "shared-slug", "name": "Pkg"},
                {
                    "doc_type": "resource",
                    "standalone_resource_id": "shared-slug",
                    "name": "Res",
                },
            ]
        )
        resp = invoke("GET", "/templates/catalog", claims=claims(tenant="t-1", permissions=LIST))
        items = resp["body"]["data"]["items"]
        by_type = {item["docType"]: item for item in items}
        assert by_type["resource"]["imported"] is True
        assert by_type["package"]["imported"] is False

    def test_an_entry_whose_resources_were_all_deleted_is_not_marked(
        self, invoke, search_stub, templates_backend, claims
    ) -> None:
        # The state follows the liveness the lineage owner recorded, not the raw
        # job history — the job still says it created a pipeline.
        _mark_imported(entry_id="p1", runtime_ids=())
        search_stub.set_hits([{"doc_type": "package", "package_id": "p1", "name": "Mine"}])
        resp = invoke("GET", "/templates/catalog", claims=claims(tenant="t-1", permissions=LIST))
        item = resp["body"]["data"]["items"][0]
        assert item["imported"] is False
        # The history is still there — it is the answer to "where did the pipeline I
        # deleted come from".
        assert item["importedEntry"]["lastJobId"] == "job-1"

    def test_the_degraded_listing_answers_nothing_rather_than_guessing(
        self, invoke, search_stub, templates_backend, claims
    ) -> None:
        # Absent, not false. The degraded path issues no imports read at all, and
        # saying "not imported" there would be a claim nobody checked.
        _mark_imported(entry_id="p1")
        TestDegradedBrowse._break_search(search_stub)
        resp = invoke("GET", "/templates/catalog", claims=claims(tenant="t-1", permissions=LIST))
        assert resp["statusCode"] == 200
        for item in resp["body"]["data"]["items"]:
            assert "imported" not in item

    def test_an_imports_table_failure_costs_the_badge_and_nothing_else(
        self, invoke, search_stub, templates_backend, claims, monkeypatch
    ) -> None:
        # This read is the catalog's only dependency on the imports table. A badge is a
        # convenience and the catalog is the product, so the failure has to cost the
        # marking rather than the page — the same trade the degraded listing makes with
        # the search projection.
        monkeypatch.setattr(
            type(deps.installations_repo()),
            "installations_for",
            lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("table unavailable")),
        )
        search_stub.set_hits([{"doc_type": "package", "package_id": "p1", "name": "Mine"}])
        resp = invoke("GET", "/templates/catalog", claims=claims(tenant="t-1", permissions=LIST))
        assert resp["statusCode"] == 200
        item = resp["body"]["data"]["items"][0]
        assert item["packageId"] == "p1"
        assert "imported" not in item


class TestImportedMarkingIsNotAJobJoin:
    """Never a client-side join over a page of jobs, never a search projection."""

    def test_the_listing_does_not_query_the_job_partition(
        self, invoke, search_stub, templates_backend, claims, monkeypatch
    ) -> None:
        _mark_imported(entry_id="p1")
        repo = deps.imports_repo()
        monkeypatch.setattr(
            type(repo).__mro__[0],
            "list_jobs",
            lambda *_a, **_k: pytest.fail("the catalog must not list jobs"),
        )
        search_stub.set_hits([{"doc_type": "package", "package_id": "p1", "name": "Mine"}])
        resp = invoke("GET", "/templates/catalog", claims=claims(tenant="t-1", permissions=LIST))
        assert resp["body"]["data"]["items"][0]["imported"] is True

    def test_the_imported_fact_is_not_read_from_the_projection(
        self, invoke, search_stub, templates_backend, claims
    ) -> None:
        # A browse doc claiming to be imported must not be believed: the index is
        # shared across tenants, so a per-tenant fact in it would leak *and* be as
        # stale as the projector's lag.
        search_stub.set_hits(
            [{"doc_type": "package", "package_id": "p1", "name": "Mine", "imported": True}]
        )
        resp = invoke("GET", "/templates/catalog", claims=claims(tenant="t-1", permissions=LIST))
        assert resp["body"]["data"]["items"][0]["imported"] is False


class TestImportedOnEntryDetail:
    def test_the_root_read_carries_the_import_record(
        self, invoke, templates_backend, claims
    ) -> None:
        _seed_package(package_id="p1")
        _mark_imported(entry_id="p1", runtime_ids=("pipe-1",))
        resp = invoke("GET", "/templates/packages/p1", claims=claims(permissions=READ))
        data = resp["body"]["data"]
        assert data["imported"] is True
        assert data["importedEntry"]["lastJobId"] == "job-1"

    def test_a_never_imported_entry_says_so_explicitly(
        self, invoke, templates_backend, claims
    ) -> None:
        _seed_package(package_id="p1")
        resp = invoke("GET", "/templates/packages/p1", claims=claims(permissions=READ))
        data = resp["body"]["data"]
        assert data["imported"] is False
        assert data["importedEntry"] == {"imported": False}

    def test_the_release_read_does_not_answer_the_entry_level_question(
        self, invoke, templates_backend, claims
    ) -> None:
        # The fact is per entry, not per release. Two reads answering one question
        # ends with one of them asked about a version the tenant never imported and
        # answering about a version they did.
        _seed_package(package_id="p1")
        _mark_imported(entry_id="p1")
        resp = invoke(
            "GET", "/templates/packages/p1/releases/1.0.0", claims=claims(permissions=READ)
        )
        assert "importedEntry" not in resp["body"]["data"]


class TestResourceReleaseBody:
    """``GET /templates/resources/{id}/releases/{v}/body`` — the authored document.

    Every other release read serves the body's S3 *key*, which no cross-domain
    caller can dereference. This route exists so the entity-views drift diff can
    compare shipped content against what a tenant is running.

    """

    BODY = {
        "schemaVersion": "1.0.0",
        "entityTypeId": "person",
        "scope": "platform",
        # A deliberately snake_case authored key: the body is CONTENT, and the
        # response must not rewrite it (that is what ``preserve_keys`` buys).
        "sections": [{"id": "hero", "component": "hero_banner", "bindings": ["name"]}],
    }

    def _seed(
        self,
        *,
        resource_id="person-entity-view",
        version="1.0.0",
        body=None,
        content_type="application/json",
        snapshot_key="bodies/person-entity-view/1.0.0/body.json",
        publication_state="published",
        targeting=None,
    ):
        repo = deps.repo()
        repo.put_standalone_root(
            StandaloneResourceRoot(
                standalone_resource_id=resource_id,
                name="Person Entity View",
                kind="entity-view",
                publication_state=publication_state,
                latest_release_version=version,
                **({"tenant_availability": targeting} if targeting else {}),
            )
        )
        repo.put_standalone_release(
            StandaloneResourceRecord(
                standalone_resource_id=resource_id,
                resource_version=version,
                name="Person Entity View",
                kind="entity-view",
                snapshot_s3_key=snapshot_key,
                content_type=content_type,
                checksum_sha256="abc123",
            )
        )
        if snapshot_key and body is not None:
            deps.artifact_store().put_json(snapshot_key, body)

    def test_returns_the_body_inline(self, invoke, templates_backend, claims) -> None:
        self._seed(body=self.BODY)
        resp = invoke(
            "GET",
            "/templates/resources/person-entity-view/releases/1.0.0/body",
            claims=claims(permissions=READ),
        )
        assert resp["statusCode"] == 200
        data = resp["body"]["data"]
        assert data["resourceVersion"] == "1.0.0"
        assert data["contentType"] == "application/json"
        assert data["checksumSha256"] == "abc123"
        assert data["body"] == self.BODY

    def test_authored_keys_are_never_case_converted(
        self, invoke, templates_backend, claims
    ) -> None:
        """The one property a differ depends on: if the envelope camelCased the
        body's keys, every key would read as changed against the tenant's copy."""
        self._seed(body={"snake_case_key": 1, "alreadyCamel": 2, "UPPER": 3})
        resp = invoke(
            "GET",
            "/templates/resources/person-entity-view/releases/1.0.0/body",
            claims=claims(permissions=READ),
        )
        assert set(resp["body"]["data"]["body"]) == {"snake_case_key", "alreadyCamel", "UPPER"}

    def test_a_text_body_returns_a_string(self, invoke, templates_backend, claims) -> None:
        """One decoder with the import task: a markdown prompt body is text."""
        self._seed(
            body=None,
            content_type="text/markdown",
            snapshot_key="bodies/p/1.0.0/body.txt",
        )
        deps.artifact_store().put_bytes(
            "bodies/p/1.0.0/body.txt", b"# Heading\n", content_type="text/markdown"
        )
        resp = invoke(
            "GET",
            "/templates/resources/person-entity-view/releases/1.0.0/body",
            claims=claims(permissions=READ),
        )
        assert resp["statusCode"] == 200
        assert resp["body"]["data"]["body"] == "# Heading\n"

    def test_a_missing_release_is_not_found(self, invoke, templates_backend, claims) -> None:
        self._seed(body=self.BODY)
        resp = invoke(
            "GET",
            "/templates/resources/person-entity-view/releases/9.9.9/body",
            claims=claims(permissions=READ),
        )
        assert resp["statusCode"] == 404
        assert resp["body"]["error"]["code"] == "TEMPLATE-002"

    def test_a_release_without_a_snapshot_is_not_found(
        self, invoke, templates_backend, claims
    ) -> None:
        """Not a 200 carrying ``null``: a differ reading a null body would render
        "the upstream release is empty" and invite adopting nothing over real work."""
        self._seed(body=None, snapshot_key="")
        resp = invoke(
            "GET",
            "/templates/resources/person-entity-view/releases/1.0.0/body",
            claims=claims(permissions=READ),
        )
        assert resp["statusCode"] == 404
        assert resp["body"]["error"]["code"] == "TEMPLATE-002"

    def test_an_invisible_entry_is_not_found_not_forbidden(
        self, invoke, templates_backend, claims
    ) -> None:
        """The release read's gate exactly — the body must not become the one read
        that leaks an entry the browse/detail verbs refuse."""
        from domain.models import TenantAvailability

        self._seed(
            body=self.BODY,
            targeting=TenantAvailability(mode="deny_tenants", tenant_ids=["t-1"]),
        )
        resp = invoke(
            "GET",
            "/templates/resources/person-entity-view/releases/1.0.0/body",
            claims=claims(tenant="t-1", permissions=READ),
        )
        assert resp["statusCode"] == 404
        assert resp["body"]["error"]["code"] == "TEMPLATE-001"

    def test_read_permission_is_required(self, invoke, templates_backend, claims) -> None:
        self._seed(body=self.BODY)
        resp = invoke(
            "GET",
            "/templates/resources/person-entity-view/releases/1.0.0/body",
            claims=claims(permissions="templates:import"),
        )
        assert resp["statusCode"] == 403
