"""Prompt-binding validation at pipeline save (PIPE_018 / PIPE_019 / PIPE_020).

The pure rule (``domain.prompt_bindings``), the SigV4 gateway's verdict mapping
(``infra.prompts_gateway``), and the route wiring that refuses a save whose
bindings the Prompt Service rejects.
"""

from __future__ import annotations

import json

import pytest
from domain.models import ExecutionPattern, NodeCategory, NodeConfig
from domain.prompt_bindings import (
    PROMPT_NOT_FOUND,
    PROMPT_SLOT_MISSING,
    PROMPT_SLOT_UNKNOWN,
    BindingVerdict,
    collect_prompt_bindings,
    validate_prompt_bindings,
)

from shared_utilities.exceptions import CircuitBreakerOpenError


def _node(instance_id: str, node_type: str, configuration: dict, alias: str | None = None):
    return NodeConfig(
        instance_id=instance_id,
        node_type=node_type,
        alias=alias or instance_id,
        category=NodeCategory.CONTENT_ANALYSIS,
        execution_pattern=ExecutionPattern.LAMBDA,
        position={"x": 0, "y": 0},
        configuration=configuration,
    )


class TestCollectPromptBindings:
    def test_collects_ref_alias_and_slot_names(self):
        nodes = [
            _node(
                "n_1",
                "analyze-text",
                {
                    "prompt": {"promptId": "product-shot-description", "alias": "latest"},
                    "slots": {"asset_name": "{{nodes.t.output.key}}", "instructions": "x"},
                },
                alias="describe",
            ),
            _node("n_2", "delay", {"seconds": 1}),
        ]
        [binding] = collect_prompt_bindings(nodes)
        assert binding.prompt_ref == "product-shot-description"
        assert binding.prompt_alias == "latest"
        assert binding.slot_names == ("asset_name", "instructions")
        assert binding.node_alias == "describe"

    def test_a_node_that_declares_image_slot_supplies_it_itself(self):
        """The analyze-image contract: the node writes the resolved URL into the
        slot its ``imageSlot`` names (default image_url). Read from the catalog's
        config schema, not from a list of node types."""
        definitions = {"analyze-image": {"config_schema": {"properties": {"imageSlot": {}}}}}
        default = _node("n_1", "analyze-image", {"prompt": {"promptId": "p"}})
        named = _node(
            "n_2", "analyze-image", {"prompt": {"promptId": "p"}, "imageSlot": "frame_url"}
        )
        plain = _node("n_3", "analyze-text", {"prompt": {"promptId": "p"}, "imageSlot": "ignored"})
        by_id = {
            b.instance_id: b for b in collect_prompt_bindings([default, named, plain], definitions)
        }
        assert by_id["n_1"].slot_names == ("image_url",)
        assert by_id["n_2"].slot_names == ("frame_url",)
        assert by_id["n_3"].slot_names == ()  # not declared by its manifest → not injected

    def test_image_slot_is_detected_in_the_snake_cased_catalog_payload(self):
        """``NodesCatalogClient.get_node`` runs ``to_snake_case_dict`` over the whole
        response, so the JSON-Schema property ``imageSlot`` arrives as ``image_slot``.
        Missing this refused every hydrated analyze-image pipeline with PIPE_020."""
        definitions = {
            "analyze-image": {"config_schema": {"properties": {"image_slot": {"type": "string"}}}}
        }
        [binding] = collect_prompt_bindings(
            [_node("n_1", "analyze-image", {"prompt": {"promptId": "image-topic-summary"}})],
            definitions,
        )
        assert binding.slot_names == ("image_url",)

    def test_a_node_that_lists_filled_slots_on_its_prompt_supplies_them(self):
        """validate-hour builds its whole slot map; its prompt property lists the slots."""
        for key in ("filledSlots", "filled_slots"):
            definitions = {
                "validate-hour": {
                    "config_schema": {
                        "properties": {"prompt": {"type": "object", key: ["transcript", "x"]}}
                    }
                }
            }
            node = _node("n_v", "validate-hour", {"prompt": {"promptId": "p"}})
            (binding,) = collect_prompt_bindings([node], definitions)
            assert binding.slot_names == ("transcript", "x")

    def test_slug_key_and_snake_case_are_accepted(self):
        nodes = [
            _node("n_1", "analyze-text", {"prompt": {"slug": "by-slug"}}),
            _node("n_2", "analyze-text", {"prompt": {"prompt_id": "by-snake"}}),
            _node("n_3", "analyze-text", {"prompt": {"alias": "latest"}}),  # no ref → skipped
        ]
        assert [b.prompt_ref for b in collect_prompt_bindings(nodes)] == ["by-slug", "by-snake"]


class TestValidatePromptBindings:
    def _binding(self, **overrides):
        base = {
            "prompt": {"promptId": "greeter", "alias": "latest"},
            "slots": {"topic": "{{x}}", "typo": "{{y}}"},
        }
        base.update(overrides)
        return collect_prompt_bindings([_node("n_1", "analyze-text", base, alias="ask")])

    def test_not_found_is_pipe_018_with_the_prompt_named(self):
        result = validate_prompt_bindings(
            self._binding(), lambda b: BindingVerdict(found=False, detail="PROMPTS-001 nope")
        )
        [error] = result.errors
        assert error.code == PROMPT_NOT_FOUND
        assert "'greeter'" in error.message and "PROMPTS-001" in error.message

    def test_unknown_and_missing_slots_are_reported_per_slot(self):
        verdict = BindingVerdict(
            found=True,
            unknown_slots=("typo",),
            missing_required_slots=("n",),
            declared_slots=("topic", "n"),
        )
        result = validate_prompt_bindings(self._binding(), lambda b: verdict)
        codes = sorted(e.code for e in result.errors)
        assert codes == [PROMPT_SLOT_UNKNOWN, PROMPT_SLOT_MISSING]
        assert any(
            "'typo'" in e.message and "declared: topic, n" in e.message for e in result.errors
        )
        assert any("'n'" in e.message and "requires" in e.message for e in result.errors)

    def test_a_fitting_binding_is_clean(self):
        result = validate_prompt_bindings(self._binding(), lambda b: BindingVerdict(found=True))
        assert result.is_valid


class TestPromptsGateway:
    """Verdict mapping over the HTTP contract, with the wire stubbed."""

    def _gateway(self, monkeypatch, status: int, body: dict):
        import infra.prompts_gateway as pg

        class _Response:
            status_code = status
            text = json.dumps(body)

        captured = {}

        def _post(url, payload, headers, timeout):
            captured.update(url=url, payload=payload, headers=headers)
            return _Response()

        monkeypatch.setattr(pg, "_signed_post", _post)
        return pg.PromptsGateway(endpoint="https://api.example.com/v1"), captured

    def _binding(self):
        [b] = collect_prompt_bindings(
            [
                _node(
                    "n_1",
                    "analyze-text",
                    {"prompt": {"promptId": "greeter", "alias": "latest"}, "slots": {"topic": "x"}},
                )
            ]
        )
        return b

    def test_calls_the_public_route_as_pipelines_api_with_the_tenant(self, monkeypatch):
        gw, captured = self._gateway(
            monkeypatch,
            200,
            {
                "data": {
                    "unknownSlots": [],
                    "missingRequiredSlots": [],
                    "slots": [{"name": "topic"}],
                }
            },
        )
        verdict = gw.validate_binding("t-1", self._binding())
        assert captured["url"] == "https://api.example.com/v1/prompts/greeter/bindings/validate"
        assert "/internal/" not in captured["url"]
        assert captured["headers"]["X-Source-Service"] == "pipelines-api"
        assert captured["headers"]["X-Tenant-ID"] == "t-1"
        assert captured["payload"] == {"slotNames": ["topic"], "alias": "latest"}
        assert verdict.found and verdict.declared_slots == ("topic",)

    def test_404_and_409_are_verdicts_not_outages(self, monkeypatch):
        gw, _ = self._gateway(monkeypatch, 404, {"error": {"code": "PROMPTS-001", "message": "no"}})
        verdict = gw.validate_binding("t-1", self._binding())
        assert verdict.found is False and "PROMPTS-001" in verdict.detail
        gw, _ = self._gateway(
            monkeypatch, 409, {"error": {"code": "PROMPTS-028", "message": "two"}}
        )
        assert gw.validate_binding("t-1", self._binding()).found is False

    @pytest.mark.parametrize("status", [500, 503, 429, 403])
    def test_outages_and_misconfiguration_fail_closed(self, monkeypatch, status):
        gw, _ = self._gateway(monkeypatch, status, {})
        with pytest.raises(CircuitBreakerOpenError):
            gw.validate_binding("t-1", self._binding())

    def test_unconfigured_endpoint_fails_closed(self):
        import infra.prompts_gateway as pg

        with pytest.raises(CircuitBreakerOpenError):
            pg.PromptsGateway(endpoint="").validate_binding("t-1", self._binding())
