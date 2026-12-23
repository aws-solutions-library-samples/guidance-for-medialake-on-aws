"""Tests for the plan loader — the one adapter seam preview and the task share.

Two things matter here beyond "it reads the right records": the not-found /
version-not-found distinction (one is non-disclosure, the other is safe detail),
and the **read budget**, which is what actually protects the 3-second preview
target. A wall-clock assertion would be flaky and would not catch the real
regression — a read count that grows with tenant history rather than with the
package's own size.
"""

from __future__ import annotations

import pytest

from templates.domain.errors import (
    InvalidManifestError,
    ReleaseNotFoundError,
    TemplateNotFoundError,
)
from templates.domain.import_plan import MAX_RESOURCES_PER_PACKAGE
from templates.domain.manifests import (
    IntegrationBindingDecl,
    NodeRequirementDecl,
    VariableDecl,
)
from templates.domain.models import (
    InternalTemplate,
    Package,
    PackageRelease,
    ResolvedResource,
    StandaloneResourceRecord,
    StandaloneResourceRoot,
    TemplateVersion,
)
from templates.infra.plan_loader import (
    PLANE_INTERNAL_TEMPLATE,
    PLANE_PACKAGE,
    PLANE_RESOURCE,
    load_plan_source,
)


class CountingRepo:
    """A repository double that records every read, so the budget is assertable."""

    def __init__(self):
        self.calls: list[tuple[str, tuple]] = []
        self.packages: dict[str, Package] = {}
        self.package_releases: dict[tuple[str, str], PackageRelease] = {}
        self.edges: dict[tuple[str, str], list[dict]] = {}
        self.standalone_roots: dict[str, StandaloneResourceRoot] = {}
        self.standalone_releases: dict[tuple[str, str], StandaloneResourceRecord] = {}
        self.internal: dict[str, tuple[str, InternalTemplate]] = {}
        self.template_versions: dict[tuple[str, str, str], TemplateVersion] = {}

    def _record(self, name, *args):
        self.calls.append((name, args))

    @property
    def read_count(self) -> int:
        return len(self.calls)

    def get_package(self, package_id):
        self._record("get_package", package_id)
        return self.packages.get(package_id)

    def get_package_release(self, package_id, version):
        self._record("get_package_release", package_id, version)
        return self.package_releases.get((package_id, version))

    def list_dependency_edges(self, package_id, version):
        self._record("list_dependency_edges", package_id, version)
        return self.edges.get((package_id, version), [])

    def get_standalone_root(self, resource_id):
        self._record("get_standalone_root", resource_id)
        return self.standalone_roots.get(resource_id)

    def get_standalone_release(self, resource_id, version):
        self._record("get_standalone_release", resource_id, version)
        return self.standalone_releases.get((resource_id, version))

    def list_standalone_releases(self, resource_id):
        self._record("list_standalone_releases", resource_id)
        return [r for (rid, _v), r in self.standalone_releases.items() if rid == resource_id]

    def resolve_internal_template(self, template_id, *, tenant_id):
        self._record("resolve_internal_template", template_id, tenant_id)
        return self.internal.get(template_id)

    def get_template_version(self, owner_tenant_id, template_id, version):
        self._record("get_template_version", owner_tenant_id, template_id, version)
        return self.template_versions.get((owner_tenant_id, template_id, version))

    # -- seeding helpers ---------------------------------------------------

    def with_package(self, package_id="pkg-1", version="1.0.0", resources=(), edges=(), nodes=()):
        self.packages[package_id] = Package(package_id=package_id, name="Pkg")
        self.package_releases[(package_id, version)] = PackageRelease(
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
            node_requirements=list(nodes),
        )
        self.edges[(package_id, version)] = list(edges)
        for logical_id, kind in resources:
            rid = f"res-{logical_id}"
            self.standalone_releases[(rid, "2.0.0")] = StandaloneResourceRecord(
                standalone_resource_id=rid,
                resource_version="2.0.0",
                kind=kind,
                variables=[VariableDecl(name=f"{logical_id}_var")],
            )
        return self

    def with_standalone(self, resource_id="res-1", version="1.0.0", kind="prompt"):
        self.standalone_roots[resource_id] = StandaloneResourceRoot(
            standalone_resource_id=resource_id, name="Res", kind=kind
        )
        self.standalone_releases[(resource_id, version)] = StandaloneResourceRecord(
            standalone_resource_id=resource_id,
            resource_version=version,
            kind=kind,
            variables=[VariableDecl(name="tone", default="neutral")],
        )
        return self

    def with_internal(self, template_id="tpl-1", version="1.0.0", owner="t-1", deleted=False):
        self.internal[template_id] = (
            owner,
            InternalTemplate(
                template_id=template_id, name="Tpl", domain="pipeline", is_deleted=deleted
            ),
        )
        self.template_versions[(owner, template_id, version)] = TemplateVersion(
            template_id=template_id,
            version=version,
            domain="pipeline",
            variables={"pipeline_name": {"type": "string", "required": True}},
        )
        return self


def _depend(
    repo, resource_id, version, *, target, ref=None, version_range=None, dep_type="depends_on"
):
    """Add one declared dependency to a seeded release."""
    record = repo.standalone_releases[(resource_id, version)]
    dep = {"type": dep_type, "target": target, "version_range": version_range, "ref": ref}
    repo.standalone_releases[(resource_id, version)] = record.model_copy(
        update={"dependency_targets": [*record.dependency_targets, dep]}
    )


def _load(repo, plane, entry_id, version, tenant="t-1"):
    return load_plan_source(repo, plane=plane, entry_id=entry_id, version=version, tenant_id=tenant)


class TestPackagePlane:
    def test_it_loads_every_resolved_resource_with_its_pinned_version(self):
        repo = CountingRepo().with_package(resources=[("app", "pipeline"), ("p", "prompt")])
        loaded = _load(repo, PLANE_PACKAGE, "pkg-1", "1.0.0")
        assert {r.resource_logical_id for r in loaded.source.resources} == {"app", "p"}
        assert all(r.resolved_version == "2.0.0" for r in loaded.source.resources)

    def test_it_keeps_the_declared_range_beside_the_resolved_version(self):
        repo = CountingRepo().with_package(resources=[("app", "pipeline")])
        loaded = _load(repo, PLANE_PACKAGE, "pkg-1", "1.0.0")
        assert loaded.source.resources[0].declared_version_range == "^2.0.0"

    def test_it_carries_the_referenced_resources_variable_declarations(self):
        # A package embeds no bodies, so its variable surface only exists on the
        # resources it references. Skipping these reads would report a package with
        # required variables as having none.
        repo = CountingRepo().with_package(resources=[("app", "pipeline")])
        loaded = _load(repo, PLANE_PACKAGE, "pkg-1", "1.0.0")
        assert [v.name for v in loaded.source.resources[0].variables] == ["app_var"]

    def test_it_reads_the_edges_from_the_release(self):
        edges = [{"from": "app", "to": "p", "type": "depends_on"}]
        repo = CountingRepo().with_package(
            resources=[("app", "pipeline"), ("p", "prompt")], edges=edges
        )
        loaded = _load(repo, PLANE_PACKAGE, "pkg-1", "1.0.0")
        assert list(loaded.source.edges) == edges

    def test_a_members_dependency_on_another_member_is_an_edge_to_it(self):
        repo = CountingRepo().with_package(resources=[("app", "pipeline"), ("p", "prompt")])
        _depend(repo, "res-app", "2.0.0", target="res-p", ref="p")
        loaded = _load(repo, PLANE_PACKAGE, "pkg-1", "1.0.0")
        assert [r.resource_logical_id for r in loaded.source.resources] == ["app", "p"]
        assert loaded.source.resources[0].dependencies == ({"type": "depends_on", "target": "p"},)

    def test_a_members_dependency_the_package_does_not_ship_is_pulled_in(self):
        repo = (
            CountingRepo()
            .with_package(resources=[("app", "pipeline")])
            .with_standalone(resource_id="res-extra", kind="schema")
        )
        _depend(repo, "res-app", "2.0.0", target="res-extra", ref="schema.extra")
        loaded = _load(repo, PLANE_PACKAGE, "pkg-1", "1.0.0")
        assert [r.resource_logical_id for r in loaded.source.resources] == [
            "app",
            "schema.extra",
        ]

    def test_it_returns_both_root_and_release_for_eligibility(self):
        repo = CountingRepo().with_package(resources=[("app", "pipeline")])
        loaded = _load(repo, PLANE_PACKAGE, "pkg-1", "1.0.0")
        assert loaded.root.package_id == "pkg-1"
        assert loaded.release.package_release_version == "1.0.0"

    def test_node_requirements_travel_to_the_planner(self):
        nodes = [
            NodeRequirementDecl(
                logical_node_ref="n",
                node_type="slack.post",
                version_range="^1",
                integration_bindings=[
                    IntegrationBindingDecl(ref="slack", provider="slack", auth_type="oauth2")
                ],
            )
        ]
        repo = CountingRepo().with_package(resources=[("app", "pipeline")], nodes=nodes)
        loaded = _load(repo, PLANE_PACKAGE, "pkg-1", "1.0.0")
        assert loaded.source.node_requirements[0].logical_node_ref == "n"

    def test_a_missing_package_is_not_found(self):
        with pytest.raises(TemplateNotFoundError):
            _load(CountingRepo(), PLANE_PACKAGE, "nope", "1.0.0")

    def test_a_missing_release_is_release_not_found(self):
        # Different fact, safe to disclose: the caller can already see the entry.
        repo = CountingRepo().with_package(resources=[("app", "pipeline")])
        with pytest.raises(ReleaseNotFoundError):
            _load(repo, PLANE_PACKAGE, "pkg-1", "9.9.9")

    def test_a_release_referencing_a_missing_resource_names_both_ends(self):
        repo = CountingRepo().with_package(resources=[("app", "pipeline")])
        repo.standalone_releases.clear()
        with pytest.raises(ReleaseNotFoundError) as exc:
            _load(repo, PLANE_PACKAGE, "pkg-1", "1.0.0")
        assert "pkg-1" in str(exc.value) and "res-app" in str(exc.value)


class TestReadBudget:
    """The preview's cost must scale with the package, not with the tenant."""

    def test_a_package_costs_three_reads_plus_one_per_resource(self):
        repo = CountingRepo().with_package(
            resources=[("a", "pipeline"), ("b", "prompt"), ("c", "prompt")]
        )
        _load(repo, PLANE_PACKAGE, "pkg-1", "1.0.0")
        assert repo.read_count == 3 + 3

    def test_the_read_count_does_not_grow_with_release_history(self):
        # The loader must never list releases — a package with 500 releases would
        # otherwise cost 500 reads to preview one of them.
        repo = CountingRepo().with_package(resources=[("a", "pipeline")])
        for minor in range(50):
            repo.package_releases[("pkg-1", f"1.{minor}.0")] = repo.package_releases[
                ("pkg-1", "1.0.0")
            ]
        _load(repo, PLANE_PACKAGE, "pkg-1", "1.0.0")
        assert repo.read_count == 4
        assert not any(name.startswith("list_package_releases") for name, _ in repo.calls)

    def test_no_read_is_a_scan_or_an_unbounded_list(self):
        repo = CountingRepo().with_package(resources=[("a", "pipeline")])
        _load(repo, PLANE_PACKAGE, "pkg-1", "1.0.0")
        names = {name for name, _ in repo.calls}
        assert "scan" not in names
        # The one list read is bounded to a single release's edges.
        assert names & {"list_dependency_edges"} == {"list_dependency_edges"}

    def test_a_standalone_import_costs_two_reads(self):
        repo = CountingRepo().with_standalone()
        _load(repo, PLANE_RESOURCE, "res-1", "1.0.0")
        assert repo.read_count == 2

    def test_an_internal_template_import_costs_two_reads(self):
        repo = CountingRepo().with_internal()
        _load(repo, PLANE_INTERNAL_TEMPLATE, "tpl-1", "1.0.0")
        assert repo.read_count == 2


class TestStandalonePlane:
    def test_it_plans_exactly_one_resource_keyed_by_its_own_id(self):
        # The same key a package would use for it, so lineage and idempotency keys
        # have one shape across both planes.
        repo = CountingRepo().with_standalone(resource_id="res-9")
        loaded = _load(repo, PLANE_RESOURCE, "res-9", "1.0.0")
        assert [r.resource_logical_id for r in loaded.source.resources] == ["res-9"]

    def test_a_dependency_is_pulled_in_under_the_name_the_body_uses(self):
        repo = CountingRepo().with_standalone().with_standalone(resource_id="other")
        _depend(repo, "res-1", "1.0.0", target="other", ref="prompt.other")
        loaded = _load(repo, PLANE_RESOURCE, "res-1", "1.0.0")
        root, pulled = loaded.source.resources
        assert root.dependencies == ({"type": "depends_on", "target": "prompt.other"},)
        assert (pulled.resource_logical_id, pulled.source_resource_id) == ("prompt.other", "other")
        assert pulled.resolved_version == "1.0.0"

    def test_without_a_ref_the_dependency_is_named_by_its_target(self):
        repo = CountingRepo().with_standalone().with_standalone(resource_id="other")
        _depend(repo, "res-1", "1.0.0", target="other")
        loaded = _load(repo, PLANE_RESOURCE, "res-1", "1.0.0")
        assert [r.resource_logical_id for r in loaded.source.resources] == ["res-1", "other"]

    def test_the_newest_release_in_the_declared_range_is_chosen(self):
        repo = CountingRepo().with_standalone()
        for version in ("1.0.0", "1.4.0", "2.0.0"):
            repo.with_standalone(resource_id="other", version=version)
        _depend(repo, "res-1", "1.0.0", target="other", version_range="^1.0.0")
        pulled = _load(repo, PLANE_RESOURCE, "res-1", "1.0.0").source.resources[1]
        assert (pulled.resolved_version, pulled.declared_version_range) == ("1.4.0", "^1.0.0")

    def test_without_a_range_the_newest_release_is_chosen(self):
        repo = CountingRepo().with_standalone()
        for version in ("1.9.0", "1.10.0"):
            repo.with_standalone(resource_id="other", version=version)
        _depend(repo, "res-1", "1.0.0", target="other")
        assert _load(repo, PLANE_RESOURCE, "res-1", "1.0.0").source.resources[
            1
        ].resolved_version == ("1.10.0")

    def test_dependencies_are_pulled_in_transitively_and_once(self):
        repo = (
            CountingRepo()
            .with_standalone()
            .with_standalone(resource_id="a")
            .with_standalone(resource_id="b")
        )
        _depend(repo, "res-1", "1.0.0", target="a", ref="x.a")
        _depend(repo, "res-1", "1.0.0", target="b", ref="x.b")
        _depend(repo, "a", "1.0.0", target="b", ref="x.b")
        loaded = _load(repo, PLANE_RESOURCE, "res-1", "1.0.0")
        assert [r.resource_logical_id for r in loaded.source.resources] == ["res-1", "x.a", "x.b"]
        assert loaded.source.resources[1].dependencies == ({"type": "depends_on", "target": "x.b"},)

    def test_one_name_for_two_resources_is_refused(self):
        repo = (
            CountingRepo()
            .with_standalone()
            .with_standalone(resource_id="a")
            .with_standalone(resource_id="b")
        )
        _depend(repo, "res-1", "1.0.0", target="a", ref="same")
        _depend(repo, "res-1", "1.0.0", target="b", ref="same")
        with pytest.raises(InvalidManifestError):
            _load(repo, PLANE_RESOURCE, "res-1", "1.0.0")

    def test_a_dependency_with_no_release_is_release_not_found(self):
        repo = CountingRepo().with_standalone()
        _depend(repo, "res-1", "1.0.0", target="missing")
        with pytest.raises(ReleaseNotFoundError):
            _load(repo, PLANE_RESOURCE, "res-1", "1.0.0")

    def test_a_non_ordering_dependency_is_not_pulled_in(self):
        repo = CountingRepo().with_standalone().with_standalone(resource_id="other")
        _depend(repo, "res-1", "1.0.0", target="other", dep_type="compatible_with")
        assert [
            r.resource_logical_id
            for r in _load(repo, PLANE_RESOURCE, "res-1", "1.0.0").source.resources
        ] == ["res-1"]

    def test_a_pulled_in_resources_node_requirements_reach_the_plan(self):
        repo = (
            CountingRepo().with_standalone().with_standalone(resource_id="other", kind="pipeline")
        )
        requirement = NodeRequirementDecl(
            logical_node_ref="n_x", node_type="n", version_range="^1.0.0"
        )
        repo.standalone_releases[("other", "1.0.0")] = repo.standalone_releases[
            ("other", "1.0.0")
        ].model_copy(update={"node_requirements": [requirement]})
        _depend(repo, "res-1", "1.0.0", target="other")
        loaded = _load(repo, PLANE_RESOURCE, "res-1", "1.0.0")
        assert list(loaded.source.node_requirements) == [requirement]

    def test_the_plan_ceiling_covers_pulled_in_resources(self):
        repo = CountingRepo().with_standalone()
        for n in range(MAX_RESOURCES_PER_PACKAGE):
            repo.with_standalone(resource_id=f"d{n}")
            _depend(repo, "res-1", "1.0.0", target=f"d{n}")
        with pytest.raises(InvalidManifestError):
            _load(repo, PLANE_RESOURCE, "res-1", "1.0.0")

    def test_a_missing_root_is_not_found(self):
        with pytest.raises(TemplateNotFoundError):
            _load(CountingRepo(), PLANE_RESOURCE, "nope", "1.0.0")

    def test_a_missing_version_is_release_not_found(self):
        repo = CountingRepo().with_standalone()
        with pytest.raises(ReleaseNotFoundError):
            _load(repo, PLANE_RESOURCE, "res-1", "9.9.9")


class TestInternalTemplatePlane:
    def test_it_resolves_across_the_partitions_the_caller_may_see(self):
        repo = CountingRepo().with_internal(owner="PLATFORM")
        loaded = _load(repo, PLANE_INTERNAL_TEMPLATE, "tpl-1", "1.0.0")
        assert loaded.source.entry.owner_tenant_id == "PLATFORM"
        assert repo.calls[0][0] == "resolve_internal_template"

    def test_the_version_read_uses_the_resolved_partition_not_the_caller(self):
        # Reading the caller's own partition for a SYSTEM-seeded template would
        # make every shipped template's versions unreadable.
        repo = CountingRepo().with_internal(owner="SYSTEM")
        _load(repo, PLANE_INTERNAL_TEMPLATE, "tpl-1", "1.0.0", tenant="t-1")
        version_call = next(c for c in repo.calls if c[0] == "get_template_version")
        assert version_call[1][0] == "SYSTEM"

    def test_a_soft_deleted_template_is_not_found(self):
        repo = CountingRepo().with_internal(deleted=True)
        with pytest.raises(TemplateNotFoundError):
            _load(repo, PLANE_INTERNAL_TEMPLATE, "tpl-1", "1.0.0")

    def test_the_name_keyed_variable_map_is_passed_through_unnormalized(self):
        # Normalization belongs to the planner so both manifest shapes meet the
        # same normalizer; the loader must not pre-flatten one of them.
        repo = CountingRepo().with_internal()
        loaded = _load(repo, PLANE_INTERNAL_TEMPLATE, "tpl-1", "1.0.0")
        assert isinstance(loaded.source.resources[0].variables, dict)

    def test_a_missing_template_is_not_found(self):
        with pytest.raises(TemplateNotFoundError):
            _load(CountingRepo(), PLANE_INTERNAL_TEMPLATE, "nope", "1.0.0")

    def test_a_missing_version_is_release_not_found(self):
        repo = CountingRepo().with_internal()
        with pytest.raises(ReleaseNotFoundError):
            _load(repo, PLANE_INTERNAL_TEMPLATE, "tpl-1", "9.9.9")


class TestUnknownPlane:
    def test_an_unknown_plane_is_not_found_rather_than_a_crash(self):
        with pytest.raises(TemplateNotFoundError):
            _load(CountingRepo(), "spaceship", "x", "1.0.0")


class TestModelRequirements:
    """Each release's own model list travels on its plan input, pulled-in ones too."""

    @staticmethod
    def _with_models(repo, resource_id, version, *model_ids):
        from templates.domain.manifests import ModelRequirementDecl

        record = repo.standalone_releases[(resource_id, version)]
        repo.standalone_releases[(resource_id, version)] = record.model_copy(
            update={
                "model_requirements": [
                    ModelRequirementDecl(model_id=m, version_range=">=1.0.0 <2.0.0")
                    for m in model_ids
                ]
            }
        )

    def test_a_standalone_entry_and_what_it_pulls_in_carry_their_own_models(self):
        repo = (
            CountingRepo()
            .with_standalone(kind="pipeline")
            .with_standalone(resource_id="other", kind="pipeline")
        )
        _depend(repo, "res-1", "1.0.0", target="other")
        self._with_models(repo, "res-1", "1.0.0", "own")
        self._with_models(repo, "other", "1.0.0", "theirs")
        entry, pulled = _load(repo, PLANE_RESOURCE, "res-1", "1.0.0").source.resources
        assert [m.model_id for m in entry.model_requirements] == ["own"]
        assert (entry.pulled_in, pulled.pulled_in) == (False, True)
        assert [m.model_id for m in pulled.model_requirements] == ["theirs"]

    def test_a_package_member_carries_its_own_models(self):
        repo = CountingRepo().with_package(resources=[("a", "pipeline")])
        self._with_models(repo, "res-a", "2.0.0", "m")
        (member,) = _load(repo, PLANE_PACKAGE, "pkg-1", "1.0.0").source.resources
        assert [m.model_id for m in member.model_requirements] == ["m"]
        assert member.pulled_in is False

    def test_a_raw_stored_requirement_is_read_as_a_declaration(self):
        repo = CountingRepo().with_standalone(kind="pipeline")
        record = repo.standalone_releases[("res-1", "1.0.0")]
        repo.standalone_releases[("res-1", "1.0.0")] = record.model_construct(
            **{
                **dict(record),
                "model_requirements": [{"model_id": "m", "version_range": "^1.0.0"}],
            }
        )
        (entry,) = _load(repo, PLANE_RESOURCE, "res-1", "1.0.0").source.resources
        assert entry.model_requirements[0].version_range == "^1.0.0"
