"""The node settings panel's manifest keys parse and refuse as the contract says.

``summary`` and ``sections`` on the version; ``help``, ``section``,
``required_when``, ``applies_when``, ``not_applicable_reason``, ``derived``,
``model_capability`` and ``decides_failure`` on a parameter; ``fires_when`` on a port.
Every key is optional (released manifests lack them); presence and the cross-key rules
the model does not check are gates G24–G27.
"""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from nodes.domain.handles import Handle
from nodes.domain.models import NodeVersionDefinition
from shared_utilities.parameters import Parameter

_BASE = {
    "node_id": "generate-embeddings",
    "version": "2.0.0",
    "runtime": "python3.13",
    "category": "content_analysis",
    "title": "Generate Embeddings",
    "execution_pattern": "lambda",
    "compute": {"type": "lambda", "profile": "VCPU_1", "timeout_seconds": 120},
}


def _param(**extra) -> dict:
    return {
        "name": "modality",
        "type": "select",
        "label": "Modality",
        "options": [{"value": "text", "label": "Text"}],
        **extra,
    }


class TestVersionKeys:
    def test_summary_and_sections_parse(self) -> None:
        nvd = NodeVersionDefinition.model_validate(
            {
                **_BASE,
                "summary": "Turns an asset into vectors.",
                "sections": [{"id": "input", "title": "What to embed"}],
            }
        )
        assert nvd.summary == "Turns an asset into vectors."
        assert nvd.sections[0].id == "input"

    @pytest.mark.parametrize(
        "section", [{"id": "Input", "title": "x"}, {"id": "input", "title": ""}, {"id": "input"}]
    )
    def test_a_malformed_section_is_refused(self, section: dict) -> None:
        with pytest.raises(ValidationError):
            NodeVersionDefinition.model_validate({**_BASE, "sections": [section]})

    @pytest.mark.parametrize("key", ["translations", "readme_translations"])
    def test_seeder_computed_text_is_refused_in_the_manifest(self, key: str) -> None:
        with pytest.raises(ValidationError, match="seeder-computed"):
            NodeVersionDefinition.model_validate({**_BASE, key: {}})


class TestParameterKeys:
    def test_every_key_parses(self) -> None:
        p = Parameter.model_validate(
            _param(
                help="What the vectors represent.",
                section="input",
                required_when={"field": "model.kind", "equals": "providerModel"},
                applies_when={"not": {"field": "modality", "in": ["video", "audio"]}},
                not_applicable_reason="Video and audio only",
                derived={
                    "rules": [
                        {
                            "when": {"field": "modality", "equals": "text"},
                            "value": "sync",
                            "reason": "Inline",
                        }
                    ],
                    "otherwise": {"value": "async", "reason": "A job"},
                    "shown_under": "modality",
                },
                model_capability={"field": "model", "key": "families"},
            )
        )
        dumped = p.model_dump(mode="json", exclude_none=True)
        # The stored row says `in` and `not`, never the Python names.
        assert dumped["applies_when"] == {"not": {"field": "modality", "in": ["video", "audio"]}}
        assert dumped["derived"]["shown_under"] == "modality"

    def test_decides_failure_applies_to_a_boolean_only(self) -> None:
        sentences = {
            "when_true": "Fails on a 4xx or 5xx.",
            "when_false": "Succeeds whatever the status.",
        }
        boolean = Parameter.model_validate(
            {
                "name": "fail_on_error",
                "type": "boolean",
                "label": "Fail on error",
                "decides_failure": sentences,
            }
        )
        assert boolean.decides_failure.when_true == "Fails on a 4xx or 5xx."
        with pytest.raises(ValidationError, match="boolean only"):
            Parameter.model_validate(_param(decides_failure=sentences))

    def test_required_when_is_refused_with_required_true(self) -> None:
        with pytest.raises(ValidationError, match="required_when"):
            Parameter.model_validate(
                _param(required=True, required_when={"field": "a", "equals": 1})
            )

    def test_not_applicable_reason_needs_applies_when(self) -> None:
        with pytest.raises(ValidationError, match="needs applies_when"):
            Parameter.model_validate(_param(not_applicable_reason="Only for Text"))

    def test_a_malformed_condition_is_refused(self) -> None:
        with pytest.raises(ValidationError):
            Parameter.model_validate(_param(applies_when={"field": "modality"}))

    @pytest.mark.parametrize("key", ["section", "derived", "model_capability", "decides_failure"])
    def test_top_level_keys_are_refused_on_a_group_child(self, key: str) -> None:
        value = {
            "section": "input",
            "derived": {"rules": [], "otherwise": {"value": "a", "reason": "r"}},
            "model_capability": {"field": "model", "key": "families"},
            "decides_failure": {"when_true": "a", "when_false": "b"},
        }[key]
        child = {"name": "mode", "type": "boolean", "label": "Mode", key: value}
        with pytest.raises(ValidationError, match="top-level parameters only"):
            Parameter.model_validate(
                {"name": "processor", "type": "group", "label": "P", "children": [child]}
            )

    def test_a_group_child_may_carry_its_own_conditions(self) -> None:
        child = {
            "name": "duration",
            "type": "number",
            "label": "Duration",
            "help": "Seconds per chunk.",
            "required_when": {"field": "mode", "equals": "fixed"},
        }
        group = Parameter.model_validate(
            {"name": "processor", "type": "group", "label": "P", "children": [child]}
        )
        assert group.children[0].required_when is not None


class TestPortKeys:
    def test_fires_when_parses_on_a_port(self) -> None:
        handle = Handle.model_validate(
            {
                "name": "embeddings",
                "kinds": ["data"],
                "label": "Embeddings",
                "fires_when": {"field": "execution", "equals": "sync"},
            }
        )
        assert handle.model_dump(mode="json", exclude_none=True)["fires_when"] == {
            "field": "execution",
            "equals": "sync",
        }
