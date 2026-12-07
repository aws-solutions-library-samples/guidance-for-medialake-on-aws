"""Step settings on the wire and PIPE_037.

The request reads ``retryPolicy`` camelCase and refuses keys it does not know; unset
fields stay unset; every bound is PIPE_037 with the field the panel puts it on; reads
keep ``faceOverrides`` keys as saved; an older body (no node ``label``, a
``configuration.label``) still creates.
"""

from __future__ import annotations

import copy

import pytest
from domain.models import (
    ExecutionPattern,
    NodeCategory,
    NodeConfig,
    RetryPolicy,
    StepCompute,
)
from domain.step_settings import CODE, validate_step_settings

from .test_api_routes import (  # noqa: F401 — the `app` fixture
    TENANT_ID,
    _make_event,
    _resolve,
    _sample_create_body,
    app,
)


def _body_with(**node_fields) -> dict:
    body = _sample_create_body()
    body["configuration"]["nodes"][1].update(node_fields)
    return body


def _create(app, **node_fields) -> dict:  # noqa: F811
    return _resolve(app, _make_event("POST", "/pipelines", body=_body_with(**node_fields)))


def _details(result: dict) -> list[dict]:
    return result["body"]["error"]["details"]


class TestTheRequest:
    def test_a_partial_retry_policy_is_stored_with_the_rest_unset(self, app):  # noqa: F811
        import pipelines.api.routes.create_pipeline as cp

        result = _create(app, retryPolicy={"maxAttempts": 5})
        assert result["statusCode"] == 201, result["body"]
        stored = cp._get_repository().get(TENANT_ID, result["body"]["data"]["pipelineId"])
        policy = stored.configuration.nodes[1].retry_policy
        assert (policy.max_attempts, policy.interval_seconds, policy.backoff_rate) == (
            5,
            None,
            None,
        )

    @pytest.mark.parametrize("key", ["retryableErrors", "timeoutSeconds"])
    def test_an_unknown_retry_key_is_a_400_naming_it(self, app, key):  # noqa: F811
        result = _create(app, retryPolicy={key: ["States.ALL"] if key == "retryableErrors" else 30})
        assert result["statusCode"] in (400, 422)
        assert key in str(result["body"])

    def test_a_bound_is_pipe_037_with_its_field(self, app):  # noqa: F811
        result = _create(app, retryPolicy={"maxAttempts": 9})
        assert result["statusCode"] == 400
        [detail] = [d for d in _details(result) if d["code"] == CODE]
        assert detail["field"] == "retryPolicy.maxAttempts"
        assert detail["fieldScope"] == "step"

    def test_update_refuses_a_bound_on_a_changed_step(self, app):  # noqa: F811
        created = _create(app)
        pipeline_id = created["body"]["data"]["pipelineId"]
        config = copy.deepcopy(_sample_create_body()["configuration"])
        config["nodes"][1]["retryPolicy"] = {"maxAttempts": 9}
        result = _resolve(
            app, _make_event("PATCH", f"/pipelines/{pipeline_id}", body={"configuration": config})
        )
        assert result["statusCode"] == 400
        assert any(d["field"] == "retryPolicy.maxAttempts" for d in _details(result))

    def test_an_older_body_creates(self, app):  # noqa: F811
        """No node label, the name in configuration.label: accepted as before."""
        result = _create(app, configuration={"label": "Transcode proxy"})
        assert result["statusCode"] == 201, result["body"]


class TestReadsKeepParameterNames:
    def test_face_overrides_keep_snake_case_keys_on_get(self, app):  # noqa: F811
        created = _create(app, label="Transcode", faceOverrides={"fail_on_error": True})
        assert created["statusCode"] == 201, created["body"]
        pipeline_id = created["body"]["data"]["pipelineId"]
        got = _resolve(app, _make_event("GET", f"/pipelines/{pipeline_id}"))
        node = got["body"]["data"]["configuration"]["nodes"][1]
        assert node["faceOverrides"] == {"fail_on_error": True}
        assert node["label"] == "Transcode"


def _node(**fields) -> NodeConfig:
    return NodeConfig(
        instance_id="n_1",
        node_type="generate-embeddings",
        alias="embed",
        category=NodeCategory.CONTENT_ANALYSIS,
        execution_pattern=ExecutionPattern.LAMBDA,
        version="2.0.0",
        **fields,
    )


_DEFINITION = {
    "generate-embeddings": {
        "execution_pattern": "lambda",
        "category": "content_analysis",
        "compute": {"type": "lambda", "default": {}, "options": []},
        "parameters": [
            {"name": "model", "type": "model_reference"},
            {"name": "fail_on_error", "type": "boolean"},
            {"name": "processor", "type": "group", "children": []},
        ],
    }
}


def _fields(**fields) -> list[str | None]:
    return [e.field for e in validate_step_settings([_node(**fields)], _DEFINITION)]


class TestPipe037:
    def test_valid_settings_pass(self):
        assert (
            _fields(
                label="Embed proxy",
                note="Owned by search.",
                site="home",
                retry_policy=RetryPolicy(max_attempts=5, interval_seconds=60, backoff_rate=1.5),
                compute=StepCompute(type="lambda", profile="VCPU_2", timeout_seconds=300),
                face_overrides={"fail_on_error": True},
            )
            == []
        )

    @pytest.mark.parametrize(
        ("fields", "expected"),
        [
            ({"label": "   "}, "label"),
            ({"label": "x" * 61}, "label"),
            ({"note": "n" * 281}, "note"),
            ({"site": "edge-1"}, "site"),
            ({"retry_policy": RetryPolicy(max_attempts=6)}, "retryPolicy.maxAttempts"),
            ({"retry_policy": RetryPolicy(interval_seconds=0)}, "retryPolicy.intervalSeconds"),
            ({"retry_policy": RetryPolicy(backoff_rate=2.5)}, "retryPolicy.backoffRate"),
            ({"compute": StepCompute(type="fargate")}, "compute.type"),
            ({"compute": StepCompute(type="lambda", profile="HEAVY")}, "compute.profile"),
            ({"compute": StepCompute(type="lambda", vcpu=2)}, "compute.vcpu"),
            (
                {"compute": StepCompute(type="lambda", timeout_seconds=901)},
                "compute.timeoutSeconds",
            ),
            ({"face_overrides": {"processor": True}}, "faceOverrides"),
            ({"face_overrides": {"nope": True}}, "faceOverrides"),
        ],
    )
    def test_each_bound(self, fields, expected):
        assert expected in _fields(**fields)

    def test_a_step_with_no_node_code_takes_no_retry(self):
        definitions = {
            "generate-embeddings": {
                **_DEFINITION["generate-embeddings"],
                "execution_pattern": "eventbridge",
            }
        }
        errors = validate_step_settings(
            [_node(retry_policy=RetryPolicy(max_attempts=2))], definitions
        )
        assert [e.field for e in errors] == ["retryPolicy"]

    def test_fargate_needs_a_valid_pair(self):
        definitions = {
            "generate-embeddings": {
                **_DEFINITION["generate-embeddings"],
                "execution_pattern": "ecs_fargate",
                "compute": {"type": "fargate"},
            }
        }

        def fields(compute):
            return [e.field for e in validate_step_settings([_node(compute=compute)], definitions)]

        assert fields(StepCompute(type="fargate", vcpu=1, memory_mb=4096)) == []
        assert fields(StepCompute(type="fargate", vcpu=1, memory_mb=1000)) == ["compute.vcpu"]
        assert fields(StepCompute(type="fargate", vcpu=4)) == ["compute.vcpu"]
        # A task-token or container deadline may exceed Lambda's 900 s.
        assert fields(StepCompute(type="fargate", timeout_seconds=7200)) == []


class TestStepSettingsHash:
    def _nodes(self, **fields):
        return [_node(**fields)]

    def test_a_retry_time_limit_or_alias_change_changes_it(self):
        from domain.incremental import compute_step_settings_hash
        from domain.models import PipelineSettings

        base = compute_step_settings_hash(self._nodes(), PipelineSettings())
        assert compute_step_settings_hash(self._nodes(), PipelineSettings()) == base
        for fields in (
            {"retry_policy": RetryPolicy(max_attempts=2)},
            {"compute": StepCompute(type="lambda", timeout_seconds=60)},
        ):
            assert compute_step_settings_hash(self._nodes(**fields), PipelineSettings()) != base
        renamed = [_node().model_copy(update={"alias": "embed_2"})]
        assert compute_step_settings_hash(renamed, PipelineSettings()) != base
        assert compute_step_settings_hash(self._nodes(), PipelineSettings(retry_attempts=1)) != base

    def test_a_note_or_pin_does_not(self):
        from domain.incremental import compute_step_settings_hash
        from domain.models import PipelineSettings

        base = compute_step_settings_hash(self._nodes(), PipelineSettings())
        assert (
            compute_step_settings_hash(
                self._nodes(note="x", label="Y", face_overrides={"model": True}), PipelineSettings()
            )
            == base
        )

    def test_has_changes_flags_a_step_settings_change_and_ignores_an_unknown_hash(self):
        from types import SimpleNamespace

        from api.routes.get_pipeline import _compute_has_changes
        from domain.incremental import compute_graph_hash, compute_step_settings_hash
        from domain.models import PipelineSettings

        settings = PipelineSettings()
        deployed = self._nodes()
        manifest = {
            "graph_hash": compute_graph_hash(deployed, []),
            "step_settings_hash": compute_step_settings_hash(deployed, settings),
            "lambdas": {"n_1": {"node_instance_id": "n_1", "config_hash": "", "version": "2.0.0"}},
        }
        from domain.incremental import compute_config_hash

        manifest["lambdas"]["n_1"]["config_hash"] = compute_config_hash({})

        def pipeline(nodes, recorded=None):
            m = dict(manifest)
            if recorded is not None:
                m["step_settings_hash"] = recorded
            return SimpleNamespace(
                resource_manifest=m,
                configuration=SimpleNamespace(nodes=nodes, edges=[], settings=settings),
            )

        assert _compute_has_changes(pipeline(deployed)) is False
        changed = self._nodes(retry_policy=RetryPolicy(max_attempts=1))
        assert _compute_has_changes(pipeline(changed)) is True
        assert _compute_has_changes(pipeline(changed, recorded="")) is False
