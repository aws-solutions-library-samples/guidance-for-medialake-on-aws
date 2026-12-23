"""Prompt-binding validation at pipeline save (PIPE_018 / 019 / 020 / 021, prompts v3).

The pure rule (``domain.prompt_bindings``), the SigV4 gateway's verdict mapping and
binding-row write (``infra.prompts_gateway``), and the route helper that records
and removes bindings.
"""

from __future__ import annotations

import json
from types import SimpleNamespace

import pytest
from domain.models import ExecutionPattern, NodeCategory, NodeConfig
from domain.prompt_bindings import (
    PROMPT_MODEL_FIT,
    PROMPT_NOT_FOUND,
    PROMPT_VARIABLE_MISSING,
    PROMPT_VARIABLE_UNKNOWN,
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
    def test_collects_ref_range_variables_and_model(self):
        [binding] = collect_prompt_bindings(
            [
                _node(
                    "n_1",
                    "analyze-text",
                    {
                        "prompt": {"promptId": "product-shot-description", "range": "^2"},
                        "variables": {"asset_name": "{{nodes.t.output.key}}", "instructions": "x"},
                        "model": {"alias": "default-text"},
                    },
                    alias="describe",
                )
            ]
        )
        assert binding.prompt_ref == "product-shot-description"
        assert binding.range == "^2" and binding.label is None and binding.version is None
        assert binding.variable_names == ("asset_name", "instructions")
        assert binding.model == {"alias": "default-text"}
        assert binding.node_alias == "describe" and binding.parameter == "prompt"

    def test_label_and_exact_version_references(self):
        a, b = collect_prompt_bindings(
            [
                _node("n_1", "analyze-text", {"prompt": {"promptId": "p", "label": "production"}}),
                _node("n_2", "analyze-text", {"prompt": {"promptId": "p", "version": "1.2.0"}}),
            ]
        )
        assert a.label == "production" and b.version == "1.2.0"

    def test_supplied_variables_from_the_manifest_count_as_supplied(self):
        """A node that fills variables itself declares them as ``suppliedVariables``
        ; the catalog client may snake-case the key."""
        definitions = {
            "analyze-image": {"suppliedVariables": [{"name": "image", "type": "image"}]},
            "shot-window-plan": {"supplied_variables": [{"name": "shots", "type": "list"}]},
        }
        n1 = _node("n_1", "analyze-image", {"prompt": {"promptId": "p"}})
        n2 = _node(
            "n_2", "shot-window-plan", {"prompt": {"promptId": "p"}, "variables": {"t": "x"}}
        )
        plain = _node("n_3", "analyze-text", {"prompt": {"promptId": "p"}})
        by_id = {b.instance_id: b for b in collect_prompt_bindings([n1, n2, plain], definitions)}
        assert by_id["n_1"].variable_names == ("image",)
        assert by_id["n_2"].variable_names == ("shots", "t")
        assert by_id["n_3"].variable_names == ()

    def test_every_prompt_reference_parameter_is_collected(self):
        """``agent-task`` binds through ``prompt_reference``, not ``prompt``."""
        definitions = {
            "agent-task": {"parameters": [{"name": "prompt_reference", "type": "prompt_reference"}]}
        }
        [binding] = collect_prompt_bindings(
            [
                _node(
                    "n_1", "agent-task", {"prompt_reference": {"promptId": "brief", "range": "^1"}}
                )
            ],
            definitions,
        )
        assert binding.parameter == "prompt_reference" and binding.prompt_ref == "brief"

    def test_inline_prompt_is_collected_for_validation_only(self):
        [binding] = collect_prompt_bindings(
            [_node("n_1", "generate-text", {"prompt": {"inline": {"body": "Hi {{x}}"}}})]
        )
        assert binding.inline == {"body": "Hi {{x}}"} and binding.prompt_ref == ""

    def test_a_node_that_lists_supplied_variables_supplies_them(self):
        """validate-hour builds its whole variable map; its manifest lists the variables."""
        definitions = {
            "validate-hour": {"supplied_variables": [{"name": "transcript"}, {"name": "x"}]}
        }
        node = _node("n_v", "validate-hour", {"prompt": {"promptId": "p"}})
        (binding,) = collect_prompt_bindings([node], definitions)
        assert binding.supplied_names == {"transcript", "x"}

    def test_slug_key_and_snake_case_are_accepted(self):
        bindings = collect_prompt_bindings(
            [
                _node("n_1", "analyze-text", {"prompt": {"slug": "a"}}),
                _node("n_2", "analyze-text", {"prompt": {"prompt_id": "b"}}),
                _node("n_3", "analyze-text", {"prompt": {"range": "^1"}}),  # no ref → skipped
            ]
        )
        assert [b.prompt_ref for b in bindings] == ["a", "b"]


class TestValidatePromptBindings:
    def _bindings(self):
        base = {
            "prompt": {"promptId": "greeter", "range": "^1"},
            "variables": {"topic": "{{x}}", "typo": "{{y}}"},
        }
        return collect_prompt_bindings([_node("n_1", "analyze-text", base, alias="ask")])

    def test_not_found_is_pipe_018_with_the_prompt_named(self):
        result = validate_prompt_bindings(
            self._bindings(), lambda b: BindingVerdict(found=False, detail="PROMPTS-001 nope")
        )
        [error] = result.errors
        assert error.code == PROMPT_NOT_FOUND
        assert "greeter" in error.message and "PROMPTS-001 nope" in error.message

    def test_unknown_and_missing_variables_are_reported_each(self):
        verdict = BindingVerdict(
            found=True,
            unknown_variables=("typo",),
            missing_required_variables=("n",),
            declared_variables=("topic", "n"),
        )
        result = validate_prompt_bindings(self._bindings(), lambda b: verdict)
        codes = sorted(e.code for e in result.errors)
        assert codes == [PROMPT_VARIABLE_UNKNOWN, PROMPT_VARIABLE_MISSING]
        assert any("'typo'" in e.message and "topic, n" in e.message for e in result.errors)

    def test_model_fit_cannot_run_is_pipe_021(self):
        verdict = BindingVerdict(found=True, fit_verdict="cannot_run", fit_reason="no image input")
        result = validate_prompt_bindings(self._bindings(), lambda b: verdict)
        [error] = result.errors
        assert error.code == PROMPT_MODEL_FIT and "no image input" in error.message

    def test_a_fitting_binding_is_clean(self):
        result = validate_prompt_bindings(
            self._bindings(), lambda b: BindingVerdict(found=True, fit_verdict="works")
        )
        assert result.is_valid


class TestPromptsGateway:
    def _gateway(self, monkeypatch, status, body):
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
                    {
                        "prompt": {"promptId": "greeter", "range": "^1"},
                        "variables": {"topic": "x"},
                        "model": {"alias": "default-text"},
                    },
                )
            ]
        )
        return b

    def test_calls_the_public_route_on_the_users_behalf(self, monkeypatch):
        import infra.prompts_gateway as pg

        gw, captured = self._gateway(
            monkeypatch,
            200,
            {
                "data": {
                    "version": "1.2.0",
                    "unknownVariables": [],
                    "missingRequiredVariables": [],
                    "variables": [{"name": "topic"}, {"name": "shots.frames"}],
                    "fit": {"verdict": "works"},
                    "updateAvailable": True,
                }
            },
        )
        actor = pg.Actor(user_id="u-1", permissions=("prompts:read", "pipelines:update"))
        verdict = gw.validate_binding("t-1", self._binding(), actor=actor)
        assert captured["url"] == "https://api.example.com/v1/prompts/greeter/bindings/validate"
        assert captured["headers"]["X-Source-Service"] == "pipelines-api"
        assert captured["headers"]["X-Tenant-ID"] == "t-1"
        assert captured["headers"]["X-On-Behalf-Of-User"] == "u-1"
        assert captured["headers"]["X-On-Behalf-Of-Permissions"] == "prompts:read,pipelines:update"
        assert captured["payload"] == {
            "variableNames": ["topic"],
            "range": "^1",
            "model": {"alias": "default-text"},
        }
        assert verdict.found and verdict.resolved_version == "1.2.0"
        assert verdict.declared_variables == ("topic",)  # nested item paths are not bindable
        assert verdict.fit_verdict == "works" and verdict.update_available is True

    def test_writes_the_binding_row_when_the_context_is_known(self, monkeypatch):
        import infra.prompts_gateway as pg

        gw, captured = self._gateway(monkeypatch, 200, {"data": {}})
        gw.validate_binding(
            "t-1",
            self._binding(),
            context=pg.BindingContext(pipeline_id="pl-1", pipeline_name="Pipe"),
        )
        assert captured["payload"]["binding"] == {
            "pipelineId": "pl-1",
            "nodeId": "n_1",
            "pipelineName": "Pipe",
            "promptRef": "greeter",
        }

    def test_404_and_409_are_not_found_verdicts_not_outages(self, monkeypatch):
        for status, code in ((404, "PROMPTS-001"), (409, "PROMPTS-028")):
            gw, _ = self._gateway(monkeypatch, status, {"error": {"code": code, "message": "no"}})
            verdict = gw.validate_binding("t-1", self._binding())
            assert verdict.found is False and not verdict.invalid and code in verdict.detail

    @pytest.mark.parametrize("status", [400, 422])
    def test_400_and_422_are_validation_errors_carrying_the_upstream_message(
        self, monkeypatch, status
    ):
        gw, _ = self._gateway(
            monkeypatch, status, {"error": {"code": "BAD_REQUEST", "message": "model.kind: bad"}}
        )
        verdict = gw.validate_binding("t-1", self._binding())
        assert verdict.found is True and verdict.invalid is True
        assert "model.kind: bad" in verdict.detail
        result = validate_prompt_bindings([self._binding()], lambda b: verdict)
        [error] = result.errors
        assert error.code == "PIPE_035"
        assert "model.kind: bad" in error.message
        assert "does not resolve" not in error.message

    @pytest.mark.parametrize(
        "model",
        [
            "default-text",
            "bedrock/amazon.nova-pro-v1:0",
            {"kind": "alias", "aliasId": "default-text"},
            {"kind": "providerModel", "providerId": "bedrock", "providerModelId": "m"},
            {
                "kind": "providerModel",
                "providerId": "bedrock",
                "providerModelId": "m",
                "region": "us-east-1",
            },
        ],
    )
    def test_node_model_shapes_reach_the_prompt_service_as_the_node_carries_them(
        self, monkeypatch, model
    ):
        [binding] = collect_prompt_bindings(
            [_node("n_1", "analyze-text", {"prompt": {"promptId": "greeter"}, "model": model})]
        )
        assert binding.model == model
        gw, captured = self._gateway(monkeypatch, 200, {"data": {}})
        gw.validate_binding("t-1", binding)
        assert captured["payload"]["model"] == model

    @pytest.mark.parametrize("status", [500, 503, 429, 403])
    def test_outages_and_misconfiguration_fail_closed(self, monkeypatch, status):
        gw, _ = self._gateway(monkeypatch, status, {})
        with pytest.raises(CircuitBreakerOpenError):
            gw.validate_binding("t-1", self._binding())

    def test_unconfigured_endpoint_fails_closed(self):
        import infra.prompts_gateway as pg

        with pytest.raises(CircuitBreakerOpenError):
            pg.PromptsGateway(endpoint="").validate_binding("t-1", self._binding())

    def test_remove_bindings_is_best_effort(self, monkeypatch):
        gw, captured = self._gateway(monkeypatch, 200, {"data": {"removed": 2}})
        assert gw.remove_bindings("t-1", "greeter", "pl-1") == 2
        assert captured["url"].endswith("/prompts/greeter/bindings/remove")
        assert captured["payload"] == {"pipelineId": "pl-1"}
        gw, _ = self._gateway(monkeypatch, 503, {})
        assert gw.remove_bindings("t-1", "greeter", "pl-1") == 0


class TestRouteHelper:
    def _module(self):
        import importlib

        return importlib.import_module("api.routes._prompt_bindings")

    def test_record_bindings_writes_rows_and_publishes_the_event(self, monkeypatch):
        mod = self._module()
        calls: list[dict] = []
        events: list = []

        class FakeGateway:
            def validate_binding(self, tenant_id, binding, *, actor=None, context=None):
                calls.append({"ref": binding.prompt_ref, "actor": actor, "context": context})
                return BindingVerdict(found=True)

        monkeypatch.setattr(mod, "publish_event", lambda e: events.append(e))
        nodes = [
            _node("n_1", "analyze-text", {"prompt": {"promptId": "a", "range": "^1"}}),
            _node("n_2", "generate-text", {"prompt": {"inline": {"body": "x"}}}),
            _node("n_3", "analyze-text", {"prompt": {"promptId": "b", "label": "prod"}}),
        ]
        ctx = SimpleNamespace(user_id="u-1", permissions=["prompts:read"])
        mod.record_bindings(
            "t-1", "pl-1", "Pipe", nodes, None, FakeGateway(), ctx=ctx, user_id="u-1"
        )
        assert [c["ref"] for c in calls] == ["a", "b"]  # the inline prompt is never a row
        assert calls[0]["actor"].user_id == "u-1" and calls[0]["context"].pipeline_id == "pl-1"
        [event] = events
        assert event.detail_type == "PipelinePromptBindingsChanged"
        assert event.pipeline_name == "Pipe" and event.performed_by == "u-1"
        assert event.bindings == [
            {"node_id": "n_1", "prompt_ref": "a", "range": "^1", "label": None, "version": None},
            {"node_id": "n_3", "prompt_ref": "b", "range": None, "label": "prod", "version": None},
        ]

    def test_record_bindings_survives_a_failed_row_write(self, monkeypatch):
        mod = self._module()
        events: list = []

        class Failing:
            def validate_binding(self, *a, **k):
                raise CircuitBreakerOpenError("prompts")

        monkeypatch.setattr(mod, "publish_event", lambda e: events.append(e))
        nodes = [_node("n_1", "analyze-text", {"prompt": {"promptId": "a"}})]
        mod.record_bindings("t-1", "pl-1", "Pipe", nodes, None, Failing())
        assert len(events) == 1  # the event still reconciles

    def test_remove_bindings_drops_each_prompt_once_and_announces_empty(self, monkeypatch):
        mod = self._module()
        removed: list = []
        events: list = []

        class FakeGateway:
            def remove_bindings(self, tenant_id, ref, pipeline_id):
                removed.append((ref, pipeline_id))
                return 1

        monkeypatch.setattr(mod, "publish_event", lambda e: events.append(e))
        nodes = [
            _node("n_1", "analyze-text", {"prompt": {"promptId": "a"}}),
            _node("n_2", "analyze-text", {"prompt": {"promptId": "a"}}),
        ]
        mod.remove_bindings("t-1", "pl-1", nodes, None, FakeGateway(), user_id="u-1")
        assert removed == [("a", "pl-1")]
        assert events[0].bindings == [] and events[0].pipeline_id == "pl-1"

    def test_validate_bindings_dedupes_identical_bindings(self):
        mod = self._module()
        seen: list = []

        class FakeGateway:
            def validate_binding(self, tenant_id, binding, *, actor=None, context=None):
                seen.append(binding.prompt_ref)
                return BindingVerdict(found=True)

        nodes = [
            _node("n_1", "analyze-text", {"prompt": {"promptId": "a"}, "variables": {"t": "x"}}),
            _node("n_2", "analyze-text", {"prompt": {"promptId": "a"}, "variables": {"t": "y"}}),
        ]
        assert mod.validate_bindings("t-1", nodes, None, FakeGateway()).is_valid
        assert seen == ["a"]
