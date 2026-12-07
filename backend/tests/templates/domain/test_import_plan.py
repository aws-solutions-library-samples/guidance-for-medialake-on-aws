"""Tests for the pure import planner.

The planner is the document a preview shows and the state machine persists once,
so the properties under test are the ones that make those two agree: a stable
creation order, derived requiredness that survives persistence, and a variable
union that fails closed.
"""

from __future__ import annotations

import pytest

from templates.domain.errors import CircularDependencyError, InvalidManifestError
from templates.domain.import_plan import (
    DESTINATION_BY_KIND,
    MAX_RESOURCES_PER_PACKAGE,
    EntryRef,
    PlanResourceInput,
    PlanSource,
    build_plan,
    destination_for_kind,
    initial_resource_states,
)
from templates.domain.import_state import CreateStatus, RollbackStatus
from templates.domain.manifests import (
    IntegrationBindingDecl,
    NodeRequirementDecl,
    VariableDecl,
)


def _resource(logical_id, *, kind="pipeline", version="1.0.0", variables=None, deps=()):
    return PlanResourceInput(
        resource_logical_id=logical_id,
        kind=kind,
        source_resource_id=f"res-{logical_id}",
        resolved_version=version,
        variables=variables,
        dependencies=deps,
    )


def _source(resources, edges=(), node_requirements=()):
    return PlanSource(
        entry=EntryRef(plane="package", entry_id="pkg-1", version="1.0.0"),
        resources=tuple(resources),
        edges=tuple(edges),
        node_requirements=tuple(node_requirements),
    )


class TestCreationOrder:
    def test_independent_resources_share_one_level(self):
        plan = build_plan(_source([_resource("b"), _resource("a")]))
        assert plan.levels == (("a", "b"),)
        assert [r.level for r in plan.resources] == [0, 0]

    def test_a_dependency_pushes_its_dependent_to_a_later_level(self):
        # "app depends on db" ⇒ db must be created first.
        plan = build_plan(
            _source(
                [_resource("app"), _resource("db")],
                edges=[{"from": "app", "to": "db", "type": "depends_on"}],
            )
        )
        assert plan.levels == (("db",), ("app",))
        order = [r.resource_logical_id for r in plan.resources]
        assert order == ["db", "app"]

    def test_resources_are_presented_in_creation_order(self):
        # Level first, then lexicographic inside a level — UJ-1 renders this list
        # as the promise, so its order is part of the contract.
        plan = build_plan(
            _source(
                [_resource("z"), _resource("a"), _resource("m")],
                edges=[{"from": "a", "to": "z", "type": "depends_on"}],
            )
        )
        assert [r.resource_logical_id for r in plan.resources] == ["m", "z", "a"]

    def test_an_inline_dependency_inside_the_plan_orders_it(self):
        # A standalone release carries its dependencies inline on the resource row.
        plan = build_plan(
            _source(
                [_resource("app", deps=({"type": "depends_on", "target": "db"},)), _resource("db")]
            )
        )
        assert plan.levels == (("db",), ("app",))
        assert plan.warnings == ()

    def test_an_inline_dependency_outside_the_plan_is_a_warning_not_an_edge(self):
        # A single-resource import cannot create what it depends on; failing would make
        # every standalone resource with an external reference unimportable, and
        # dropping it silently (what this did before) hid the one fact the importer
        # needs: the resource expects something this job will not bring.
        plan = build_plan(
            _source(
                [
                    _resource(
                        "pipe",
                        deps=(
                            {
                                "type": "references",
                                "target": "content-routing-schema",
                                "version_range": "^2.0.0",
                            },
                            {"type": "depends_on", "target": "analysis-audio-pipeline"},
                        ),
                    )
                ]
            )
        )
        assert plan.levels == (("pipe",),)
        assert [r.depends_on for r in plan.resources] == [()]
        assert len(plan.warnings) == 2
        assert "'content-routing-schema' ^2.0.0" in plan.warnings[0]
        assert "does not include" in plan.warnings[0]
        assert "'analysis-audio-pipeline'" in plan.warnings[1]
        assert plan.to_api_response()["warnings"] == list(plan.warnings)

    def test_the_plan_is_byte_stable_across_runs(self):
        # The plan is written once and re-read by every task. If it
        # reordered between reads, level indices would stop meaning anything.
        source = _source(
            [_resource("c"), _resource("a"), _resource("b")],
            edges=[{"from": "c", "to": "a"}, {"from": "b", "to": "a"}],
        )
        assert build_plan(source).to_api_response() == build_plan(source).to_api_response()

    def test_depends_on_is_recorded_per_resource(self):
        plan = build_plan(
            _source(
                [_resource("app"), _resource("db"), _resource("cache")],
                edges=[
                    {"from": "app", "to": "db", "type": "depends_on"},
                    {"from": "app", "to": "cache", "type": "references"},
                ],
            )
        )
        app = next(r for r in plan.resources if r.resource_logical_id == "app")
        assert app.depends_on == ("cache", "db")

    def test_non_ordering_edges_do_not_constrain_the_order(self):
        # `composes` is informational — its endpoints still get created, but it
        # must not serialize two independent creations.
        plan = build_plan(
            _source(
                [_resource("a"), _resource("b")],
                edges=[{"from": "a", "to": "b", "type": "composes"}],
            )
        )
        assert plan.levels == (("a", "b"),)

    def test_a_cycle_is_refused_at_plan_time(self):
        with pytest.raises(CircularDependencyError):
            build_plan(
                _source(
                    [_resource("a"), _resource("b")],
                    edges=[{"from": "a", "to": "b"}, {"from": "b", "to": "a"}],
                )
            )

    def test_an_edge_pointing_outside_the_plan_is_ignored(self):
        # A standalone import of one resource that references something else is a
        # legitimate import of just that resource; hard-failing would make every
        # cross-referencing resource unimportable on its own.
        plan = build_plan(_source([_resource("only")], edges=[{"from": "only", "to": "elsewhere"}]))
        assert plan.levels == (("only",),)
        assert plan.resources[0].depends_on == ()

    def test_a_malformed_edge_is_refused(self):
        with pytest.raises(InvalidManifestError):
            build_plan(_source([_resource("a")], edges=[{"from": "a"}]))


class TestCeiling:
    def test_a_package_above_the_resource_ceiling_is_refused(self):
        oversized = [_resource(f"r{i:03d}") for i in range(MAX_RESOURCES_PER_PACKAGE + 1)]
        with pytest.raises(InvalidManifestError) as exc:
            build_plan(_source(oversized))
        assert str(MAX_RESOURCES_PER_PACKAGE) in str(exc.value)

    def test_exactly_the_ceiling_is_allowed(self):
        at_limit = [_resource(f"r{i:03d}") for i in range(MAX_RESOURCES_PER_PACKAGE)]
        plan = build_plan(_source(at_limit))
        assert len(plan.resources) == MAX_RESOURCES_PER_PACKAGE


class TestDestinations:
    def test_every_resource_kind_has_a_destination(self):
        from templates.domain.manifests import ResourceKind

        for kind in ResourceKind:
            assert destination_for_kind(kind.value) in set(DESTINATION_BY_KIND.values())

    def test_an_unmapped_kind_is_refused_rather_than_guessed(self):
        with pytest.raises(InvalidManifestError):
            build_plan(_source([_resource("a", kind="quantum_widget")]))

    def test_the_destination_is_carried_on_the_plan(self):
        plan = build_plan(_source([_resource("p", kind="prompt")]))
        assert plan.resources[0].destination == "prompts"


class TestVariableRequiredness:
    """Requiredness is derived, and there is no optional-with-no-default."""

    def test_a_variable_with_no_required_field_and_no_default_is_required(self):
        # The resource-manifest shape has no `required` key at all. Reading its
        # Pydantic default (False) as "optional" would make every variable in the
        # external catalog optional.
        plan = build_plan(_source([_resource("a", variables=[{"name": "pipeline_name"}])]))
        assert plan.variables[0].required is True
        assert plan.missing_variables == ("pipeline_name",)

    def test_a_variable_with_a_default_is_not_required(self):
        plan = build_plan(
            _source([_resource("a", variables=[{"name": "region", "default": "us-east-1"}])])
        )
        assert plan.variables[0].required is False
        assert plan.variables[0].has_default is True
        assert plan.missing_variables == ()

    def test_declared_required_with_a_default_is_still_required_but_satisfied(self):
        plan = build_plan(
            _source([_resource("a", variables=[{"name": "x", "required": True, "default": "d"}])])
        )
        var = plan.variables[0]
        assert var.required is True
        assert var.satisfied is True
        assert plan.missing_variables == ()

    def test_declared_optional_with_no_default_is_still_required(self):
        # The class the design says must not exist: optional with no default has no
        # defined substitution semantics.
        plan = build_plan(_source([_resource("a", variables=[{"name": "x", "required": False}])]))
        assert plan.variables[0].required is True

    def test_requiredness_survives_the_persistence_round_trip(self):
        # The publisher stores variables with model_dump(exclude_none=True), which
        # materializes `required: False` and drops a None default. So the
        # "was required declared?" signal is gone by the time a plan reads it, and
        # a rule keyed on model_fields_set would silently invert here.
        declared = VariableDecl(name="pipeline_name")
        persisted = declared.model_dump(mode="json", exclude_none=True)
        assert persisted["required"] is False and "default" not in persisted

        plan = build_plan(_source([_resource("a", variables=[persisted])]))
        assert plan.variables[0].required is True


class TestVariableSurface:
    def test_the_name_keyed_map_shape_normalizes_the_same_way(self):
        plan = build_plan(
            _source(
                [
                    _resource(
                        "tpl",
                        variables={"channel": {"type": "string", "required": True}},
                    )
                ]
            )
        )
        assert [v.name for v in plan.variables] == ["channel"]
        assert plan.variables[0].required is True

    def test_a_bare_map_value_is_read_as_a_default(self):
        plan = build_plan(_source([_resource("tpl", variables={"channel": "#general"})]))
        assert plan.variables[0].default == "#general"
        assert plan.variables[0].required is False

    def test_variable_names_are_never_case_transformed(self):
        # User-authored keys: the camelCase mapper is not injective over them
        # (slack_channel_id_2 does not round-trip), so they travel verbatim.
        plan = build_plan(_source([_resource("a", variables=[{"name": "slack_channel_id_2"}])]))
        assert plan.variables[0].name == "slack_channel_id_2"

    def test_a_supplied_value_clears_the_missing_flag(self):
        plan = build_plan(
            _source([_resource("a", variables=[{"name": "pipeline_name"}])]),
            supplied_variables={"pipeline_name": "demo"},
        )
        assert plan.variables[0].supplied is True
        assert plan.missing_variables == ()

    def test_a_package_variable_surface_is_the_union_over_its_resources(self):
        plan = build_plan(
            _source(
                [
                    _resource("a", variables=[{"name": "one", "default": 1}]),
                    _resource("b", variables=[{"name": "two", "default": 2}]),
                ]
            )
        )
        assert {v.name for v in plan.variables} == {"one", "two"}

    def test_a_name_declared_twice_merges_and_records_both_declarers(self):
        plan = build_plan(
            _source(
                [
                    _resource("a", variables=[{"name": "shared", "default": "d"}]),
                    _resource("b", variables=[{"name": "shared", "default": "d"}]),
                ]
            )
        )
        assert len(plan.variables) == 1
        assert plan.variables[0].declared_by == ("a", "b")

    def test_merging_widens_requiredness_rather_than_narrowing_it(self):
        # Fail closed: if either resource needs it, the import needs it. Taking
        # the optional reading would let creation proceed and substitute nothing
        # into the resource that required it.
        plan = build_plan(
            _source(
                [
                    _resource("a", variables=[{"name": "shared", "default": "d"}]),
                    _resource("b", variables=[{"name": "shared"}]),
                ]
            )
        )
        assert plan.variables[0].required is True

    def test_a_conflicting_type_is_reported_rather_than_silently_resolved(self):
        plan = build_plan(
            _source(
                [
                    _resource("a", variables=[{"name": "n", "type": "string", "default": ""}]),
                    _resource("b", variables=[{"name": "n", "type": "number", "default": 0}]),
                ]
            )
        )
        assert any("conflict" in w or "declared as" in w for w in plan.warnings)

    def test_no_variables_is_an_empty_surface_not_a_failure(self):
        plan = build_plan(_source([_resource("a")]))
        assert plan.variables == ()
        assert plan.would_park is False


class TestBindings:
    def _requirement(self, node="slack-post", bindings=(("slack", True),)):
        return NodeRequirementDecl(
            logical_node_ref=node,
            node_type="slack.post",
            version_range="^1.0.0",
            integration_bindings=[
                IntegrationBindingDecl(
                    ref=ref,
                    provider="slack",
                    auth_type="oauth2",
                    required=required,
                    required_scopes=["chat:write"],
                )
                for ref, required in bindings
            ],
        )

    def test_one_row_per_node_and_binding(self):
        plan = build_plan(
            _source(
                [_resource("a")],
                node_requirements=[
                    self._requirement(bindings=(("slack", True), ("slack_alt", False)))
                ],
            )
        )
        assert [b.ref for b in plan.bindings] == ["slack", "slack_alt"]

    def test_a_required_binding_is_unresolved_until_epic_three_matches_it(self):
        plan = build_plan(_source([_resource("a")], node_requirements=[self._requirement()]))
        assert plan.bindings[0].resolved is False
        assert plan.unresolved_bindings == ("slack",)
        assert plan.would_park is True

    def test_an_optional_binding_never_parks_the_job(self):
        plan = build_plan(
            _source(
                [_resource("a")],
                node_requirements=[self._requirement(bindings=(("slack", False),))],
            )
        )
        assert plan.unresolved_bindings == ()
        assert plan.would_park is False

    def test_scopes_and_auth_type_are_carried_for_the_binding_step(self):
        plan = build_plan(_source([_resource("a")], node_requirements=[self._requirement()]))
        binding = plan.bindings[0]
        assert binding.provider == "slack"
        assert binding.auth_type == "oauth2"
        assert binding.required_scopes == ("chat:write",)


class TestWouldPark:
    def test_a_missing_required_variable_parks(self):
        plan = build_plan(_source([_resource("a", variables=[{"name": "needed"}])]))
        assert plan.would_park is True

    def test_a_fully_satisfied_plan_does_not_park(self):
        plan = build_plan(
            _source([_resource("a", variables=[{"name": "needed"}])]),
            supplied_variables={"needed": "v"},
        )
        assert plan.would_park is False


class TestInitialResourceStates:
    def test_every_row_starts_pending_on_both_axes(self):
        plan = build_plan(_source([_resource("a"), _resource("b")]))
        states = initial_resource_states(plan)
        assert set(states) == {"a", "b"}
        for entry in states.values():
            assert entry["create_status"] == CreateStatus.PENDING.value
            assert entry["rollback_status"] == RollbackStatus.NONE.value

    def test_the_full_per_resource_shape_is_present_up_front(self):
        # The obligation: later changes extend this shape, never reshape it.
        plan = build_plan(_source([_resource("a")]))
        entry = initial_resource_states(plan)["a"]
        assert set(entry) == {
            "create_status",
            "rollback_status",
            "runtime_resource_id",
            "possibly_created",
            # A third axis, orthogonal to both statuses: activation is not
            # idempotent at every destination, so whether it has run must be on
            # the record rather than inferred from `created`.
            "activated",
            "error_code",
            "error_message",
        }

    def test_it_is_keyed_by_resource_logical_id(self):
        # The one spelling — also the rollback lineage key and the idempotency-key
        # component.
        plan = build_plan(_source([_resource("the-logical-id")]))
        assert list(initial_resource_states(plan)) == ["the-logical-id"]


class TestApiResponse:
    def test_the_plan_serializes_without_python_objects(self):
        import json

        plan = build_plan(
            _source(
                [_resource("a", variables=[{"name": "v", "default": {"nested": True}}])],
                node_requirements=[
                    NodeRequirementDecl(
                        logical_node_ref="n",
                        node_type="t",
                        version_range="^1",
                        integration_bindings=[
                            IntegrationBindingDecl(ref="r", provider="p", auth_type="a")
                        ],
                    )
                ],
            )
        )
        # Raises TypeError if any dataclass or enum leaked into the payload.
        json.dumps(plan.to_api_response())

    def test_the_entry_reference_carries_the_plane(self):
        plan = build_plan(_source([_resource("a")]))
        assert plan.to_api_response()["entry"]["plane"] == "package"
