"""An import gathers the models of everything it creates, one row per model.

A model can be declared by a package, by a package's pipeline, and by a resource the
plan pulls in as a dependency. The plan merges them per model (the installed version
must satisfy every range), records which resources asked, and works out which models
each resource cannot run without, so a pipeline that calls a pipeline needs that one's
models too.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from templates.domain.import_plan import (
    MODEL_CONFLICT,
    EntryRef,
    PlanResourceInput,
    PlanSource,
    build_plan,
)
from templates.domain.manifests import ModelRequirementDecl, StandaloneResourceSpec
from templates.domain.model_requirements import combine_ranges, merge_model_requirements


def _model(model_id: str, version_range: str = ">=1.0.0 <2.0.0") -> ModelRequirementDecl:
    return ModelRequirementDecl(model_id=model_id, version_range=version_range)


def _resource(logical_id, *, kind="pipeline", models=(), deps=(), pulled_in=False):
    return PlanResourceInput(
        resource_logical_id=logical_id,
        kind=kind,
        source_resource_id=f"res-{logical_id}",
        resolved_version="1.0.0",
        dependencies=tuple({"type": "depends_on", "target": d} for d in deps),
        model_requirements=tuple(models),
        pulled_in=pulled_in,
    )


class _EveryModelInstalls(dict):
    """A dry run that would install every model, unless told otherwise."""

    def get(self, key, default=None):
        return super().get(key, {"action": "install", "version": "1.0.0"})


def _plan(resources, *, plane="package", package_models=(), answers=None):
    source = PlanSource(
        entry=EntryRef(plane=plane, entry_id="entry-1", version="1.0.0"),
        resources=tuple(resources),
        model_requirements=tuple(package_models),
    )
    return build_plan(source, model_answers=_EveryModelInstalls(answers or {}))


def _rows(plan):
    return {m.model_id: m for m in plan.model_requirements}


def _models_of(plan):
    return {r.resource_logical_id: r.models for r in plan.resources}


# -- declaring ---------------------------------------------------------------------


def test_a_standalone_resource_may_declare_models_once_each() -> None:
    body = {"path": "body.json", "content_type": "application/json"}
    spec = StandaloneResourceSpec(
        declared_version="1.0.0", body=body, model_requirements=[_model("m")]
    )
    assert [m.model_id for m in spec.model_requirements] == ["m"]
    with pytest.raises(ValidationError, match="more than once"):
        StandaloneResourceSpec(
            declared_version="1.0.0", body=body, model_requirements=[_model("m"), _model("m")]
        )
    assert StandaloneResourceSpec(declared_version="1.0.0", body=body).model_requirements == []


# -- combining ranges --------------------------------------------------------------


@pytest.mark.parametrize(
    ("ranges", "combined"),
    [
        ([">=1.0.0 <2.0.0"], ">=1.0.0 <2.0.0"),
        ([">=1.0.0 <2.0.0", ">=1.0.0 <2.0.0"], ">=1.0.0 <2.0.0"),
        (["^1.0.0", ">=1.2.0"], ">=1.2.0 <2.0.0"),
        (["^1.2.0", "~1.4.1"], ">=1.4.1 <1.5.0"),
        ([">=1.0.0", "<=1.0.0"], "1.0.0"),
        (["1.3.0", "^1.0.0"], "1.3.0"),
        ([">1.0.0", ">=1.0.0"], ">1.0.0"),
        (["*", ">=2.0.0"], ">=2.0.0"),
        (["^1.0.0", "^2.0.0"], None),
        ([">=1.0.0 <1.0.0"], ">=1.0.0 <1.0.0"),  # one range is kept as written
        ([">1.0.0", "<=1.0.0"], None),
    ],
)
def test_ranges_for_one_model_combine_as_an_and(ranges, combined) -> None:
    assert combine_ranges(ranges) == combined


def test_merging_keeps_one_row_per_model_and_who_asked() -> None:
    (row,) = merge_model_requirements(
        [("a", "m", "^1.0.0"), ("b", "m", ">=1.2.0"), ("c", "m", "^1.0.0")]
    )
    assert row.version_range == ">=1.2.0 <2.0.0"
    assert row.required_by == ("a", "b", "c")
    assert row.declared_by == {"^1.0.0": ("a", "c"), ">=1.2.0": ("b",)}
    assert not row.clashes


# -- gathering ---------------------------------------------------------------------


def test_a_pulled_in_dependency_brings_its_models() -> None:
    plan = _plan(
        [
            _resource("consumer", deps=["producer"]),
            _resource("producer", models=[_model("whisper")], pulled_in=True),
        ],
        plane="resource",
    )
    assert _rows(plan)["whisper"].required_by == ("producer",)
    assert _rows(plan)["whisper"].status == "install"


def test_a_package_list_is_attributed_to_the_pipelines_it_names() -> None:
    plan = _plan(
        [
            _resource("pipe"),
            _resource("schema", kind="schema"),
            _resource("pulled", models=[_model("own")], pulled_in=True),
        ],
        package_models=[_model("pkg-model")],
    )
    assert _rows(plan)["pkg-model"].required_by == ("pipe",)
    models = _models_of(plan)
    assert models["pipe"] == ("pkg-model",)
    assert models["schema"] == ()
    # A package's list is about the pipelines the package names, not what they pull in.
    assert models["pulled"] == ("own",)


def test_a_package_list_with_no_pipeline_is_still_planned() -> None:
    plan = _plan([], package_models=[_model("m")])
    assert _rows(plan)["m"].required_by == ("entry-1",)


def test_a_resource_needs_the_models_of_what_it_depends_on_transitively() -> None:
    plan = _plan(
        [
            _resource("top", deps=["middle"]),
            _resource("middle", kind="pipeline", deps=["bottom"], models=[_model("b")]),
            _resource("bottom", models=[_model("a")]),
            _resource("alone", models=[_model("c")]),
        ],
        plane="resource",
    )
    assert _models_of(plan) == {
        "top": ("a", "b"),
        "middle": ("a", "b"),
        "bottom": ("a",),
        "alone": ("c",),
    }
    # Waiting is inherited; the declaration is not.
    assert _rows(plan)["a"].required_by == ("bottom",)


def test_the_same_model_from_two_resources_is_one_row_with_both_ranges_joined() -> None:
    plan = _plan(
        [
            _resource("a", models=[_model("m", "^1.0.0")]),
            _resource("b", models=[_model("m", ">=1.3.0")], pulled_in=True),
        ],
        answers={"m": {"action": "upgrade", "version": "1.3.0"}},
    )
    (row,) = plan.model_requirements
    assert (row.version_range, row.status, row.required_by) == (
        ">=1.3.0 <2.0.0",
        "upgrade",
        ("a", "b"),
    )
    assert plan.model_blockers == ()


def test_ranges_no_version_can_satisfy_block_the_plan_naming_both_resources() -> None:
    plan = _plan(
        [
            _resource("a", models=[_model("m", "^1.0.0")]),
            _resource("b", models=[_model("m", "^2.0.0")], pulled_in=True),
            _resource("c", models=[_model("fine")]),
        ]
    )
    rows = _rows(plan)
    assert rows["m"].status == MODEL_CONFLICT
    assert rows["fine"].status == "install"
    (blocker,) = plan.model_blockers
    assert blocker["model_id"] == "m"
    assert blocker["ranges"] == [
        {"version_range": "^1.0.0", "required_by": ["a"]},
        {"version_range": "^2.0.0", "required_by": ["b"]},
    ]
    assert "^1.0.0 by a" in blocker["message"] and "^2.0.0 by b" in blocker["message"]
    body = plan.to_api_response()
    assert body["model_blockers"] == [blocker]
    assert body["unmet_model_requirements"] == ["fine"]


def test_the_plan_document_carries_each_resources_models() -> None:
    plan = _plan([_resource("a", models=[_model("m")])], plane="resource")
    (row,) = plan.to_api_response()["resources"]
    assert row["models"] == ["m"]
    assert plan.to_api_response()["model_requirements"][0]["required_by"] == ["a"]


def test_a_plan_with_no_models_reads_as_before() -> None:
    plan = _plan([_resource("a"), _resource("b", deps=["a"])])
    assert plan.model_requirements == () and plan.model_blockers == ()
    assert all(r.models == () for r in plan.resources)
