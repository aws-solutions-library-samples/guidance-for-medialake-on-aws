"""Rollback restores the definition; clone validates bindings.

Before: ``POST /pipelines/{id}/rollback`` minted a version row and left the live
configuration untouched, and ``POST /pipelines/{id}/clone`` wrote the copy without the
prompt-binding check create and update run.
"""

from __future__ import annotations

import json
from unittest.mock import patch

import pytest
from moto import mock_aws

from tests.pipelines.test_api_routes import (
    PIPELINES_TABLE,
    TENANT_ID,
    _create_pipelines_table,
    _make_event,
    _MockContext,
    _sample_create_body,
)


@pytest.fixture
def app(monkeypatch):
    monkeypatch.setenv("PIPELINES_TABLE_NAME", PIPELINES_TABLE)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "pipelines")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "PostPipeline")

    with mock_aws():
        _create_pipelines_table()

        from aws_lambda_powertools.event_handler import APIGatewayRestResolver

        import pipelines.api.routes.clone_pipeline as clp
        import pipelines.api.routes.create_pipeline as cp
        import pipelines.api.routes.get_pipeline as gp
        import pipelines.api.routes.manage_versions as mv
        import pipelines.api.routes.update_pipeline as up
        from pipelines.api.routes.clone_pipeline import register_clone_pipeline_route
        from pipelines.api.routes.create_pipeline import register_create_pipeline_route
        from pipelines.api.routes.get_pipeline import register_get_pipeline_route
        from pipelines.api.routes.manage_versions import register_version_routes
        from pipelines.api.routes.update_pipeline import register_update_pipeline_route
        from shared_utilities import register_exception_handlers

        for mod in (clp, cp, gp, mv, up):
            mod._repository = None

        resolver = APIGatewayRestResolver(enable_validation=True)
        register_exception_handlers(resolver)
        register_create_pipeline_route(resolver)
        register_get_pipeline_route(resolver)
        register_update_pipeline_route(resolver)
        register_clone_pipeline_route(resolver)
        register_version_routes(resolver)
        yield resolver

        for mod in (clp, cp, gp, mv, up):
            mod._repository = None


_ROUTE_MODULES = (
    "create_pipeline",
    "get_pipeline",
    "update_pipeline",
    "clone_pipeline",
    "manage_versions",
)


def _resolve(app, event: dict) -> dict:
    patches = [patch("shared_utilities.get_current_context", return_value=_MockContext())]
    patches += [
        patch(f"pipelines.api.routes.{name}.get_current_context", return_value=_MockContext())
        for name in _ROUTE_MODULES
    ]
    patches.append(patch("shared_utilities.events.publish_event"))
    for p in patches:
        p.start()
    try:
        response = app.resolve(event, {})
    finally:
        for p in patches:
            p.stop()
    body = response.get("body", "")
    parsed = (json.loads(body) if isinstance(body, str) else body) if body else {}
    return {"statusCode": response.get("statusCode", 200), "body": parsed}


def _repo():
    import pipelines.api.routes.manage_versions as mv

    return mv._get_repository()


def _renamed(config: dict, alias: str) -> dict:
    changed = json.loads(json.dumps(config))
    changed["nodes"][1]["alias"] = alias
    return changed


class TestRollbackRestoresConfiguration:
    def test_rollback_puts_the_target_definition_back(self, app):
        pipeline_id = _resolve(app, _make_event("POST", "/pipelines", body=_sample_create_body()))[
            "body"
        ]["data"]["pipelineId"]
        base = _sample_create_body()["configuration"]
        # v2 renames the node; v3 renames it again. Rolling back to v2 must restore v2's alias.
        for alias in ("second", "third"):
            result = _resolve(
                app,
                _make_event(
                    "PATCH",
                    f"/pipelines/{pipeline_id}",
                    body={"configuration": _renamed(base, alias)},
                ),
            )
            assert result["statusCode"] == 200, result["body"]
        assert _repo().get(TENANT_ID, pipeline_id).current_version == 3

        result = _resolve(
            app,
            _make_event("POST", f"/pipelines/{pipeline_id}/rollback", body={"target_version": 2}),
        )
        assert result["statusCode"] == 200, result["body"]
        data = result["body"]["data"]
        assert data["newVersion"] == 4
        assert data["rolledBackTo"] == 2
        assert data["configurationRestored"] is True
        assert data["redeployRequired"] is True

        stored = _repo().get(TENANT_ID, pipeline_id)
        assert stored.current_version == 4
        assert stored.configuration.nodes[1].alias == "second"
        # The history row for v4 carries the restored definition.
        row = _repo().get_version(TENANT_ID, pipeline_id, 4)
        snapshot = json.loads(row["snapshot"])
        assert snapshot["configuration"]["nodes"][1]["alias"] == "second"

    def test_rollback_refuses_a_summary_only_snapshot(self, app):
        """A summary-only snapshot (written before the definition was kept) cannot be
        restored; the route says so instead of minting a version that changes nothing."""
        pipeline_id = _resolve(app, _make_event("POST", "/pipelines", body=_sample_create_body()))[
            "body"
        ]["data"]["pipelineId"]
        base = _sample_create_body()["configuration"]
        result = _resolve(
            app,
            _make_event(
                "PATCH", f"/pipelines/{pipeline_id}", body={"configuration": _renamed(base, "two")}
            ),
        )
        assert result["statusCode"] == 200, result["body"]
        # Legacy row for version 1: the summary keys only.
        _repo().create_version(
            tenant_id=TENANT_ID,
            pipeline_id=pipeline_id,
            version=1,
            snapshot={
                "nodes": [
                    {"instance_id": "n1", "node_type": "x", "alias": "one", "category": "flow"}
                ],
                "edges": [],
                "settings": {},
            },
        )

        result = _resolve(
            app,
            _make_event("POST", f"/pipelines/{pipeline_id}/rollback", body={"target_version": 1}),
        )
        assert result["statusCode"] == 400, result["body"]
        assert "can no longer be restored" in result["body"]["error"]["message"]
        stored = _repo().get(TENANT_ID, pipeline_id)
        assert stored.current_version == 2
        assert stored.configuration.nodes[1].alias == "two"


class TestCloneValidatesBindings:
    @staticmethod
    def _binding_body():
        body = _sample_create_body()
        body["configuration"]["nodes"] = [
            {
                "instance_id": "n_a",
                "node_type": "analyze-text",
                "alias": "describe",
                "category": "content_analysis",
                "execution_pattern": "lambda",
                "configuration": {
                    "prompt": {"promptId": "product-shot-description", "range": "^1"},
                    "variables": {"asset_name": "{{x}}"},
                },
            }
        ]
        body["configuration"]["edges"] = []
        return body

    @staticmethod
    def _patch_gateway(monkeypatch, gateway_cls):
        import importlib
        import sys

        for mod_path in ("pipelines.api.routes._prompt_bindings", "routes._prompt_bindings"):
            try:
                importlib.import_module(mod_path)
            except ImportError:
                continue
        for name, mod in list(sys.modules.items()):
            if mod is not None and name.endswith("_prompt_bindings"):
                monkeypatch.setattr(
                    mod, "get_prompts_gateway", lambda: gateway_cls(), raising=False
                )

    @staticmethod
    def _definitions(monkeypatch):
        """A catalog whose analyze-text declares the `prompt` parameter as a binding."""
        import importlib

        definition = {
            "parameters": [
                {"name": "prompt", "type": "prompt_reference"},
                {"name": "variables", "type": "prompt_slots", "promptField": "prompt"},
            ]
        }
        for mod_path in ("pipelines.api.routes._catalog", "routes._catalog"):
            try:
                mod = importlib.import_module(mod_path)
            except ImportError:
                continue
            monkeypatch.setattr(
                mod,
                "resolve_catalog_definitions",
                lambda types, versions=None: (dict.fromkeys(types, definition), set(types)),
            )

    @pytest.mark.real_prompts
    def test_clone_is_refused_when_the_prompt_is_gone(self, app, monkeypatch):
        from domain.prompt_bindings import BindingVerdict

        self._definitions(monkeypatch)
        calls: list[str] = []

        class _Accepting:
            def validate_binding(self, tenant_id, binding, *, actor=None, context=None):
                calls.append("create")
                return BindingVerdict(found=True, declared_variables=("asset_name",))

        self._patch_gateway(monkeypatch, _Accepting)
        created = _resolve(app, _make_event("POST", "/pipelines", body=self._binding_body()))
        assert created["statusCode"] == 201, created["body"]
        pipeline_id = created["body"]["data"]["pipelineId"]

        class _Missing:
            def validate_binding(self, tenant_id, binding, *, actor=None, context=None):
                calls.append("clone")
                return BindingVerdict(found=False, detail="archived")

        self._patch_gateway(monkeypatch, _Missing)
        result = _resolve(
            app, _make_event("POST", f"/pipelines/{pipeline_id}/clone", body={"name": "copy"})
        )
        assert result["statusCode"] == 400, result["body"]
        assert "PIPE_018" in str(result["body"])
        assert "clone" in calls
        # Nothing was written under the new name.
        assert _repo().check_name_unique(TENANT_ID, "copy") is True

    @pytest.mark.real_prompts
    def test_clone_records_its_own_binding_rows(self, app, monkeypatch):
        from domain.prompt_bindings import BindingVerdict

        self._definitions(monkeypatch)
        contexts: list = []

        class _Gateway:
            def validate_binding(self, tenant_id, binding, *, actor=None, context=None):
                if context is not None:
                    contexts.append(context)
                return BindingVerdict(found=True, declared_variables=("asset_name",))

        self._patch_gateway(monkeypatch, _Gateway)
        created = _resolve(app, _make_event("POST", "/pipelines", body=self._binding_body()))
        pipeline_id = created["body"]["data"]["pipelineId"]
        result = _resolve(
            app, _make_event("POST", f"/pipelines/{pipeline_id}/clone", body={"name": "copy"})
        )
        assert result["statusCode"] == 201, result["body"]
        clone_id = result["body"]["data"]["pipelineId"]
        assert [c.pipeline_id for c in contexts] == [pipeline_id, clone_id]
        assert contexts[-1].pipeline_name == "copy"
