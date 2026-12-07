"""Cross-resource references resolve to the ids destinations actually minted.

A package's resources point at each other, and the target's id does not exist
until the import creates it — a prompt id is a service-generated ULID, so no
author can write it down. The manifest names the sibling by plan logical id and
the engine rebinds.

The load-bearing property here is the **discriminator**: three reference systems
share these bodies (``${var}`` template variables, ``{{var}}`` / ``{{a.b.c}}``
destination render-time syntax, and ``{{ref:some.logical.id}}`` cross-resource
references), and confusing a destination's own syntax for a reference would either
bake a per-execution value into a prompt or refuse every working pipeline.

"""

from __future__ import annotations

import sys
from pathlib import Path

import pytest

_src = str(Path(__file__).resolve().parents[3] / "src" / "templates")
if _src not in sys.path:
    sys.path.insert(0, _src)

from domain.errors import InvalidManifestError  # noqa: E402
from domain.resource_refs import (  # noqa: E402
    UnresolvedResourceReferenceError,
    blocking_dependencies,
    resolve_resource_refs,
    resource_ref_names,
    validate_resource_refs_declared,
)

_IDS = {
    "prompt.review.system": "01JQ8ZK3MW9TXVYB2N4P6R8SQD",
    "schema.review.output": "sch-abc123",
}


class TestThePrefixDiscriminator:
    def test_a_prefixed_reference_is_a_resource_reference(self):
        assert resource_ref_names("{{ref:prompt.review.system}}") == {"prompt.review.system"}

    def test_an_unprefixed_variable_is_the_destinations_own_and_left_alone(self):
        """`{{max_words}}` is a Prompts render-time variable supplied per execution.

        Substituting it would bake one value into a prompt designed to take one per
        call — the exact damage the prefix exists to prevent.
        """
        body = {"templateBody": "at most {{max_words}} words"}
        assert resource_ref_names(body) == set()
        assert resolve_resource_refs(body, _IDS) == body

    def test_a_pipeline_node_output_path_is_left_alone(self):
        """The regression that forced the prefix.

        This module first used *dottedness* as the discriminator, reasoning that a
        destination render variable is a bare identifier and so can never contain a
        dot. True of Prompts and Agents; false of pipeline node configuration, which
        is nothing but dotted paths. That rule claimed every
        ``{{nodes.x.output.y}}`` as a cross-resource reference — so every package
        containing a working pipeline would have been refused at publish, and any
        that slipped through would have failed the pipeline at import.
        """
        body = {
            "nodes": [
                {
                    "instanceId": "n_analyze",
                    "configuration": {
                        "assetId": "{{nodes.agent_trigger.output.asset_id}}",
                        "slots": {"name": "{{nodes.manual_trigger.output.asset.key}}"},
                    },
                }
            ]
        }
        assert resource_ref_names(body) == set()
        assert resolve_resource_refs(body, _IDS) == body

    def test_all_three_systems_in_one_body_are_separated(self):
        body = {
            "promptRef": "{{ref:prompt.review.system}}",
            "text": "at most {{max_words}} words",
            "assetId": "{{nodes.manual_trigger.output.asset_id}}",
        }
        out = resolve_resource_refs(body, _IDS)
        assert out["promptRef"] == _IDS["prompt.review.system"]
        assert out["text"] == "at most {{max_words}} words"
        assert out["assetId"] == "{{nodes.manual_trigger.output.asset_id}}"

    def test_an_undotted_logical_id_is_still_a_reference(self):
        """The prefix, not the dot, decides — so a single-segment id works."""
        assert resource_ref_names("{{ref:main}}") == {"main"}
        assert resolve_resource_refs("{{ref:main}}", {"main": "rt-1"}) == "rt-1"


class TestResolution:
    def test_a_whole_value_reference_becomes_the_runtime_id(self):
        assert resolve_resource_refs("{{ref:schema.review.output}}", _IDS) == "sch-abc123"

    def test_whitespace_inside_the_braces_is_tolerated(self):
        assert resolve_resource_refs("{{ref: schema.review.output }}", _IDS) == "sch-abc123"

    def test_an_embedded_reference_interpolates(self):
        assert (
            resolve_resource_refs("prompt://{{ref:schema.review.output}}/v1", _IDS)
            == "prompt://sch-abc123/v1"
        )

    def test_references_are_resolved_at_every_depth(self):
        body = {
            "nodes": [
                {"id": "review", "config": {"promptRef": "{{ref:prompt.review.system}}"}},
                {"id": "noop"},
            ]
        }
        out = resolve_resource_refs(body, _IDS)
        assert out["nodes"][0]["config"]["promptRef"] == _IDS["prompt.review.system"]
        assert out["nodes"][1] == {"id": "noop"}

    def test_a_body_with_no_references_is_returned_untouched(self):
        body = {"name": "x", "n": 1, "flag": True, "nothing": None}
        assert resolve_resource_refs(body, {}) == body

    def test_non_string_leaves_are_preserved(self):
        body = {"n": 1, "f": 1.5, "b": False, "none": None, "ref": "{{ref:schema.review.output}}"}
        out = resolve_resource_refs(body, _IDS)
        assert out["n"] == 1 and out["f"] == 1.5 and out["b"] is False and out["none"] is None


class TestUnresolvedIsAFailure:
    def test_an_unknown_reference_refuses_the_create(self):
        """A pipeline created with a literal `{{prompt.review.system}}` in a node
        config is broken in a way nothing downstream reports: it deploys, it runs,
        and it fails at execution against an id that is not an id."""
        with pytest.raises(UnresolvedResourceReferenceError) as exc:
            resolve_resource_refs({"promptRef": "{{ref:prompt.missing}}"}, _IDS)
        assert "prompt.missing" in str(exc.value)

    def test_a_reference_to_a_resource_with_no_id_yet_refuses(self):
        """Present in the plan but not yet created — which means the manifest failed
        to declare the dependency, so the planner ordered it after its consumer."""
        with pytest.raises(UnresolvedResourceReferenceError):
            resolve_resource_refs("{{ref:prompt.review.system}}", {"prompt.review.system": ""})

    def test_the_error_names_every_missing_reference_not_just_the_first(self):
        with pytest.raises(UnresolvedResourceReferenceError) as exc:
            resolve_resource_refs(
                {"a": "{{ref:one.missing}}", "b": "{{ref:two.missing}}"},
                {},
            )
        message = str(exc.value)
        assert "one.missing" in message and "two.missing" in message

    def test_it_is_a_manifest_error_so_the_create_path_records_template_017(self):
        # The create path catches Exception and reads `error_code` off it; inheriting
        # from InvalidManifestError is what gives it one rather than a bare 500.
        assert issubclass(UnresolvedResourceReferenceError, InvalidManifestError)


class TestThePublishTimeGate:
    def test_a_reference_to_a_declared_sibling_passes(self):
        validate_resource_refs_declared(
            {"promptRef": "{{ref:prompt.review.system}}"},
            ["prompt.review.system", "schema.review.output"],
        )

    def test_a_typo_is_refused_while_the_author_is_still_present(self):
        with pytest.raises(InvalidManifestError) as exc:
            validate_resource_refs_declared(
                {"promptRef": "{{ref:prompt.review.sytsem}}"},
                ["prompt.review.system"],
            )
        assert "prompt.review.sytsem" in str(exc.value)

    def test_a_body_with_no_references_passes_with_no_declarations(self):
        validate_resource_refs_declared({"name": "x"}, [])

    def test_a_destination_render_time_variable_is_not_treated_as_a_reference(self):
        # Otherwise every shipped prompt would be refused for using its own syntax.
        validate_resource_refs_declared({"text": "{{max_words}}"}, [])

    def test_a_pipeline_node_output_path_is_not_treated_as_a_reference(self):
        """Otherwise every package containing a working pipeline would be refused —
        real pipeline node configuration is made of dotted paths."""
        validate_resource_refs_declared(
            {"configuration": {"assetId": "{{nodes.manual_trigger.output.asset_id}}"}}, []
        )


class TestBlockingDependencies:
    """Telling a cascade apart from a manifest fault.

    Both arrive as an unresolvable reference and they are not the same fact. Reporting a
    cascade as `TEMPLATE-004` told users to "declare a `depends_on`" on a manifest that
    already declared it — for example when a `sports-review-suite` re-import
    failed its prompt on a name collision and the pipeline consuming that prompt was
    blamed for it.
    """

    UNATTEMPTED = frozenset({"failed", "skipped"})

    def test_a_failed_dependency_is_a_cascade(self):
        assert blocking_dependencies(
            ["prompt.review.system"],
            resource_statuses={"prompt.review.system": "failed"},
            unattempted_statuses=self.UNATTEMPTED,
        ) == ("prompt.review.system",)

    def test_a_dependency_skipped_by_its_own_cascade_is_also_one(self):
        # Cascades chain: A fails, B is skipped, C references B.
        assert blocking_dependencies(
            ["b"],
            resource_statuses={"a": "failed", "b": "skipped"},
            unattempted_statuses=self.UNATTEMPTED,
        ) == ("b",)

    def test_a_name_the_package_does_not_declare_is_a_manifest_fault(self):
        # Not in the plan at all — an authoring error, and it keeps TEMPLATE-004.
        assert (
            blocking_dependencies(
                ["prompt.typo"],
                resource_statuses={"prompt.review.system": "created"},
                unattempted_statuses=self.UNATTEMPTED,
            )
            == ()
        )

    def test_a_pending_dependency_is_a_manifest_fault(self):
        # Still pending when its consumer ran means the planner ordered them wrongly,
        # which happens precisely when the dependency was never declared. That IS the
        # author's problem and must keep its instruction.
        assert (
            blocking_dependencies(
                ["prompt.review.system"],
                resource_statuses={"prompt.review.system": "pending"},
                unattempted_statuses=self.UNATTEMPTED,
            )
            == ()
        )

    def test_a_created_dependency_is_never_blocking(self):
        # It landed; if the reference still would not resolve, that is not about status.
        assert (
            blocking_dependencies(
                ["prompt.review.system"],
                resource_statuses={"prompt.review.system": "created"},
                unattempted_statuses=self.UNATTEMPTED,
            )
            == ()
        )

    def test_a_mixed_set_reports_only_the_cascading_names(self):
        assert blocking_dependencies(
            ["prompt.review.system", "prompt.typo", "schema.review.output"],
            resource_statuses={
                "prompt.review.system": "failed",
                "schema.review.output": "created",
            },
            unattempted_statuses=self.UNATTEMPTED,
        ) == ("prompt.review.system",)

    def test_the_answer_is_sorted(self):
        assert blocking_dependencies(
            ["z.res", "a.res"],
            resource_statuses={"z.res": "failed", "a.res": "failed"},
            unattempted_statuses=self.UNATTEMPTED,
        ) == ("a.res", "z.res")


class TestUnresolvedReferenceCarriesItsNames:
    def test_the_error_carries_the_missing_names(self):
        # Without this the caller has to parse the message to classify the failure.
        with pytest.raises(UnresolvedResourceReferenceError) as caught:
            resolve_resource_refs({"promptId": "{{ref:prompt.review.system}}"}, {})
        assert caught.value.missing == ("prompt.review.system",)

    def test_the_names_are_sorted_and_deduplicated(self):
        body = {"a": "{{ref:z.one}}", "b": "{{ref:a.two}}", "c": "{{ref:z.one}}"}
        with pytest.raises(UnresolvedResourceReferenceError) as caught:
            resolve_resource_refs(body, {})
        assert caught.value.missing == ("a.two", "z.one")

    def test_it_still_reads_as_a_manifest_error(self):
        # The default classification is unchanged: only a caller that can prove a cascade
        # overrides it.
        with pytest.raises(UnresolvedResourceReferenceError) as caught:
            resolve_resource_refs({"promptId": "{{ref:prompt.review.system}}"}, {})
        assert caught.value.error_code == "TEMPLATE-004"
