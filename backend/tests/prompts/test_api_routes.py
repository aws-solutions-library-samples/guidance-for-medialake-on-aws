"""API route tests — the resolver, the envelopes, the status codes and auth.

These run the real boundary: Powertools' resolver, ``parse_request_body``, the shared
response helpers and the registered exception handlers, against a moto-backed
service. Only ``get_current_context`` and ``create_service`` are patched.

The load-bearing assertion is the casing one: a prompt embeds user-authored JSON
Schemas, and every payload must travel via an explicit response model so an author's
``max_tokens`` property never becomes ``maxTokens``.
"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest
import yaml

from ._harness import LEAKY_KEYS, TEST_TENANT_ID, TEST_USER_ID, USER_SCHEMA, make_service

ALL_PERMISSIONS = {
    "prompts:read",
    "prompts:create",
    "prompts:update",
    "prompts:delete",
    "prompts:publish",
    "prompts:execute",
}


@pytest.fixture
def api(ddb_resource, monkeypatch):
    import handler as handler_module
    from routes import (
        bindings,
        compile,
        draft,
        labels,
        prompts,
        transfer,
        update_availability,
        usage,
        versions,
    )

    ctx = SimpleNamespace(
        tenant_id=TEST_TENANT_ID,
        user_id=TEST_USER_ID,
        permissions=set(ALL_PERMISSIONS),
        is_admin=False,
        is_service=False,
        principal_id=TEST_USER_ID,
        acting_service="",
    )
    services: dict[str, Any] = {}

    def _make_service(tenant_id):
        if tenant_id not in services:
            services[tenant_id] = make_service(ddb_resource, tenant_id, flags={"voice_library"})
        return services[tenant_id]

    def _make_executions_repo():
        from infra.executions_repository import ExecutionsRepository

        return ExecutionsRepository("test-prompt-executions-table", dynamodb_resource=ddb_resource)

    for module in (
        prompts,
        draft,
        versions,
        labels,
        compile,
        bindings,
        usage,
        transfer,
        update_availability,
    ):
        monkeypatch.setattr(module, "get_current_context", lambda: ctx)
        monkeypatch.setattr(module, "create_service", _make_service)
        if hasattr(module, "create_executions_repo"):
            monkeypatch.setattr(module, "create_executions_repo", _make_executions_repo)
    return SimpleNamespace(app=handler_module.app, ctx=ctx, services=services)


def _event(method, path, *, body=None, headers=None, query=None, raw_body=None):
    return {
        "httpMethod": method,
        "path": path,
        "resource": path,
        "headers": headers or {},
        "multiValueHeaders": {},
        "queryStringParameters": query,
        "multiValueQueryStringParameters": None,
        "pathParameters": None,
        "stageVariables": None,
        "body": raw_body
        if raw_body is not None
        else (json.dumps(body) if body is not None else None),
        "isBase64Encoded": False,
        "requestContext": {
            "resourcePath": path,
            "httpMethod": method,
            "requestId": "req-1",
            "stage": "v1",
            "identity": {"sourceIp": "127.0.0.1"},
        },
    }


_LAMBDA_CTX = SimpleNamespace(
    aws_request_id="req-1",
    function_name="test",
    memory_limit_in_mb=512,
    invoked_function_arn="arn:aws:lambda:us-east-1:123456789012:function:test",
    get_remaining_time_in_millis=lambda: 30000,
)


def _call(api, method, path, *, body=None, headers=None, query=None, raw_body=None):
    resp = api.app.resolve(
        _event(method, path, body=body, headers=headers, query=query, raw_body=raw_body),
        _LAMBDA_CTX,
    )
    raw = resp["body"]
    try:
        return resp["statusCode"], json.loads(raw)
    except ValueError:
        return resp["statusCode"], raw


def _draft(**over) -> dict[str, Any]:
    base: dict[str, Any] = {"body": "Summarize {{topic}}", "variables": [{"name": "topic"}]}
    base.update(over)
    return base


def _create(api, name="My Prompt", draft=None, **extra) -> str:
    body: dict[str, Any] = {"name": name, **extra}
    body["draft"] = draft if draft is not None else _draft()
    status, payload = _call(api, "POST", "/prompts", body=body)
    assert status == 201, payload
    return payload["data"]["promptId"]


def _publish(api, prompt_id, **body) -> dict[str, Any]:
    status, payload = _call(api, "POST", f"/prompts/{prompt_id}/versions", body=body)
    assert status == 201, payload
    return payload["data"]


class TestCatalog:
    def test_create_get_list_patch(self, api):
        pid = _create(api, "Shot Prompt", tags=["a"])
        status, payload = _call(api, "GET", f"/prompts/{pid}")
        data = payload["data"]
        assert status == 200
        assert (
            data["slug"] == "shot-prompt"
            and data["promptType"] == "standard"
            and data["archived"] is False
        )
        assert data["derived"]["inputModalities"] == ["text"] and data["labels"] == {}
        status, payload = _call(api, "GET", "/prompts/shot-prompt")
        assert status == 200 and payload["data"]["promptId"] == pid
        status, payload = _call(
            api, "GET", "/prompts", query={"q": "shot", "promptType": "standard"}
        )
        assert status == 200 and [p["promptId"] for p in payload["data"]["items"]] == [pid]
        status, payload = _call(api, "PATCH", f"/prompts/{pid}", body={"description": "d"})
        assert status == 200 and payload["data"]["description"] == "d"

    def test_segmentation_create(self, api):
        pid = _create(
            api,
            "Seg",
            promptType="segmentation",
            draft={
                "promptType": "segmentation",
                "definitions": [
                    {
                        "id": "story",
                        "coverage": "partition",
                        "fields": [
                            {"name": "headline", "type": "string", "description": "h"},
                            {"name": "b", "type": "number", "description": "n"},
                        ],
                    }
                ],
                "segmentDuration": {"min": 5, "max": 300},
            },
        )
        status, payload = _call(api, "GET", f"/prompts/{pid}/draft")
        d = payload["data"]
        assert d["promptType"] == "segmentation"
        assert [f["name"] for f in d["definitions"][0]["fields"]] == ["headline", "b"]
        assert d["segmentDuration"] == {"min": 5.0, "max": 300.0}

    def test_archive_restore_and_delete_is_gone(self, api):
        pid = _create(api)
        status, _ = _call(api, "DELETE", f"/prompts/{pid}")
        assert status == 404
        status, payload = _call(api, "POST", f"/prompts/{pid}/archive")
        assert status == 200 and payload["data"]["archived"] is True
        status, payload = _call(api, "GET", "/prompts", query={"archived": "true"})
        assert [p["promptId"] for p in payload["data"]["items"]] == [pid]
        status, payload = _call(api, "POST", f"/prompts/{pid}/restore")
        assert status == 200 and payload["data"]["archived"] is False

    def test_duplicate(self, api):
        pid = _create(api)
        status, payload = _call(api, "POST", f"/prompts/{pid}/duplicate", body={"name": "Copy"})
        assert status == 201 and payload["data"]["slug"] == "copy"

    def test_variants_rejected(self, api):
        status, payload = _call(
            api, "POST", "/prompts", body={"name": "V", "draft": _draft(variants={"x": "y"})}
        )
        assert status == 400 and payload["error"]["code"] == "PROMPTS-031"

    def test_source_template_fields_only_from_templates(self, api):
        pid = _create(api, "T", sourceTemplateId="tpl", sourceTemplateVersion="1.0.0")
        _, payload = _call(api, "GET", f"/prompts/{pid}")
        assert "sourceTemplateVersion" not in payload["data"]
        api.ctx.is_service = True
        api.ctx.principal_id = "templates-service"
        pid2 = _create(api, "T2", sourceTemplateId="tpl", sourceTemplateVersion="1.0.0")
        _, payload = _call(api, "GET", f"/prompts/{pid2}")
        assert payload["data"]["sourceTemplateVersion"] == "1.0.0"


class TestDraft:
    def test_put_returns_validation_and_detected_variables(self, api):
        pid = _create(api)
        status, payload = _call(
            api, "PUT", f"/prompts/{pid}/draft", body=_draft(body="{{topic}} {{media photo}}")
        )
        assert status == 200
        validation = payload["data"]["validation"]
        assert validation["valid"] is False
        assert [v["name"] for v in validation["detectedVariables"]] == ["photo", "topic"]
        assert (
            validation["errors"][0]["code"] == "PROMPTS-006"
            and validation["errors"][0]["line"] == 1
        )

    def test_optimistic_lock(self, api):
        pid = _create(api)
        _, payload = _call(api, "GET", f"/prompts/{pid}/draft")
        stamp = payload["data"]["updatedAt"]
        status, _ = _call(
            api,
            "PUT",
            f"/prompts/{pid}/draft",
            body=_draft(),
            headers={"If-Unmodified-Since-Version": stamp},
        )
        assert status == 200
        status, payload = _call(
            api,
            "PUT",
            f"/prompts/{pid}/draft",
            body=_draft(),
            headers={"If-Unmodified-Since-Version": stamp},
        )
        assert status == 409

    def test_schema_keys_survive_the_round_trip(self, api):
        pid = _create(
            api,
            draft=_draft(
                body="{{topic}}{{outputSchema}}", produces="json", output={"schema": USER_SCHEMA}
            ),
        )
        status, payload = _call(api, "GET", f"/prompts/{pid}/draft")
        raw = json.dumps(payload)
        assert status == 200 and payload["data"]["output"]["schema"] == USER_SCHEMA
        assert not any(k in raw for k in LEAKY_KEYS)
        status, payload = _call(
            api, "POST", f"/prompts/{pid}/draft/compile", body={"variables": {"topic": "x"}}
        )
        assert status == 200
        assert payload["data"]["output"]["resolvedSchema"] == USER_SCHEMA
        assert not any(k in json.dumps(payload["data"]["output"]) for k in LEAKY_KEYS)

    def test_library_variable_requires_flag(self, api):
        pid = _create(
            api,
            draft=_draft(
                body="{{voice v}}{{topic}}",
                variables=[{"name": "topic"}, {"name": "v", "type": "voice"}],
            ),
        )
        _, payload = _call(api, "POST", f"/prompts/{pid}/draft/validate")
        assert payload["data"]["valid"] is True  # voice_library is on in the fixture
        # A style entry has no body token: it is attached by purpose.
        pid2 = _create(
            api,
            "Style",
            draft=_draft(variables=[{"name": "topic"}, {"name": "s", "type": "style"}]),
        )
        _, payload = _call(api, "POST", f"/prompts/{pid2}/draft/validate")
        assert (
            payload["data"]["valid"] is False
            and "style library" in payload["data"]["errors"][0]["message"]
        )


class TestVersions:
    def test_publish_preview_and_publish(self, api):
        pid = _create(api)
        status, payload = _call(api, "POST", f"/prompts/{pid}/versions/preview")
        assert status == 200 and payload["data"] == {
            "bump": "major",
            "nextVersion": "1.0.0",
            "changes": [],
            "bindingsOnOlderMajors": [],
            "labels": {},
        }
        v = _publish(api, pid, releaseNotes="first", moveLabels=["production"])
        assert v["version"] == "1.0.0" and v["bump"] == "major" and v["contentDigest"]
        _call(api, "PUT", f"/prompts/{pid}/draft", body=_draft(body="Sum {{topic}}"))
        _, payload = _call(api, "POST", f"/prompts/{pid}/versions/preview")
        assert payload["data"]["bump"] == "patch" and payload["data"]["nextVersion"] == "1.0.1"
        status, payload = _call(api, "POST", f"/prompts/{pid}/versions", body={"bump": "minor"})
        assert status == 201 and payload["data"]["version"] == "1.1.0"
        status, payload = _call(api, "GET", f"/prompts/{pid}/versions")
        assert [v["version"] for v in payload["data"]["items"]] == ["1.1.0", "1.0.0"]
        status, payload = _call(api, "GET", "/prompts/my-prompt/versions/1.0.0")
        assert status == 200 and payload["data"]["releaseNotes"] == "first"

    def test_too_small_bump_is_422(self, api):
        pid = _create(api)
        _publish(api, pid)
        _call(
            api,
            "PUT",
            f"/prompts/{pid}/draft",
            body=_draft(variables=[{"name": "topic", "type": "number"}]),
        )
        status, payload = _call(api, "POST", f"/prompts/{pid}/versions", body={"bump": "patch"})
        assert status == 422 and payload["error"]["code"] == "PROMPTS-035"

    def test_import_only_version_is_forbidden_for_users(self, api):
        pid = _create(api)
        status, payload = _call(api, "POST", f"/prompts/{pid}/versions", body={"version": "2.0.0"})
        assert status == 403 and payload["error"]["code"] == "PROMPTS-039"

    def test_deprecate_route_is_gone(self, api):
        pid = _create(api)
        _publish(api, pid)
        status, _ = _call(api, "POST", f"/prompts/{pid}/versions/1.0.0/deprecate", body={})
        assert status == 404


class TestLabels:
    def test_labels_lifecycle_and_latest_read_only(self, api):
        pid = _create(api)
        _publish(api, pid)
        status, payload = _call(
            api, "PUT", f"/prompts/{pid}/labels/production", body={"version": "1.0.0"}
        )
        assert status == 200 and payload["data"]["labels"]["production"] == "1.0.0"
        status, payload = _call(api, "GET", "/prompts/my-prompt/labels")
        assert payload["data"]["labels"] == {"latest": "1.0.0", "production": "1.0.0"}
        status, payload = _call(
            api, "PUT", f"/prompts/{pid}/labels/latest", body={"version": "1.0.0"}
        )
        assert status == 409 and payload["error"]["code"] == "PROMPTS-034"
        status, _ = _call(api, "DELETE", f"/prompts/{pid}/labels/production")
        assert status == 200
        status, _ = _call(api, "GET", f"/prompts/{pid}/aliases")
        assert status == 404


class TestCompile:
    def test_compile_by_range_label_version(self, api):
        pid = _create(api)
        _publish(api, pid, moveLabels=["prod"])
        for ref in ({}, {"range": "^1"}, {"label": "prod"}, {"version": "1.0.0"}):
            status, payload = _call(
                api,
                "POST",
                "/prompts/my-prompt/compile",
                body={**ref, "variables": {"topic": "cats"}},
            )
            assert status == 200, payload
            data = payload["data"]
            assert data["version"] == "1.0.0" and data["slug"] == "my-prompt"
            assert data["ir"]["messages"][0]["parts"][0] == {
                "type": "text",
                "text": "Summarize ",
                "cacheBoundary": True,
            }
            assert data["ir"]["messages"][0]["parts"][1]["text"] == "cats"
        status, payload = _call(
            api, "POST", f"/prompts/{pid}/compile", body={"range": "^1", "label": "prod"}
        )
        assert status == 400

    def test_resolve_names_the_exact_version_without_rendering(self, api):
        """Pinning: an execution resolves each binding once and pins the version."""
        pid = _create(api)
        _publish(api, pid, moveLabels=["prod"])
        for query, against in (
            ({}, "latest"),
            ({"range": "^1"}, "range"),
            ({"label": "prod"}, "label"),
            ({"version": "1.0.0"}, "version"),
        ):
            status, payload = _call(api, "GET", "/prompts/my-prompt/resolve", query=query)
            assert status == 200, payload
            data = payload["data"]
            assert data["promptId"] == pid and data["version"] == "1.0.0"
            assert data["resolvedAgainst"] == against
            assert data["contentDigest"].startswith("sha256:")
            assert "ir" not in data
        status, _ = _call(
            api, "GET", f"/prompts/{pid}/resolve", query={"range": "^1", "label": "prod"}
        )
        assert status == 400
        status, _ = _call(api, "GET", f"/prompts/{pid}/resolve", query={"range": "^9"})
        assert status == 404

    def test_followers_of_an_alias(self, api):
        """An alias change fit-checks the prompts recommending it and the nodes on it."""
        pid = _create(
            api,
            draft=_draft(recommended={"model": {"alias": "default-text"}}),
        )
        _publish(api, pid)
        other = _create(
            api, name="Other", draft=_draft(recommended={"model": {"alias": "default-vision"}})
        )
        _publish(api, other)
        status, _ = _call(
            api,
            "POST",
            f"/prompts/{pid}/bindings/validate",
            body={
                "variableNames": ["topic"],
                "model": {"alias": "default-text"},
                "binding": {"pipelineId": "pipe-1", "nodeId": "n1", "pipelineName": "P"},
            },
        )
        assert status == 200
        status, payload = _call(api, "GET", "/prompts/followers", query={"alias": "default-text"})
        assert status == 200, payload
        data = payload["data"]
        assert [p["promptId"] for p in data["prompts"]] == [pid]
        assert [(b["pipelineId"], b["nodeId"], b["model"]) for b in data["bindings"]] == [
            ("pipe-1", "n1", {"alias": "default-text"})
        ]
        status, payload = _call(api, "GET", "/prompts/followers", query={"alias": "nobody"})
        assert payload["data"] == {"alias": "nobody", "prompts": [], "bindings": []}
        status, _ = _call(api, "GET", "/prompts/followers")
        assert status == 400

    def test_media_part_in_ir(self, api):
        pid = _create(
            api,
            draft=_draft(
                body="{{topic}} {{media photo}}",
                variables=[
                    {"name": "topic"},
                    {"name": "photo", "type": "image", "purpose": "subject"},
                ],
            ),
        )
        _publish(api, pid)
        _, payload = _call(
            api,
            "POST",
            f"/prompts/{pid}/compile",
            body={"variables": {"topic": "t", "photo": {"assetId": "a1"}}},
        )
        part = payload["data"]["ir"]["messages"][0]["parts"][-1]
        assert part == {
            "type": "image",
            "name": "photo",
            "purpose": "subject",
            "ref": {"kind": "asset", "assetId": "a1", "accepts": "proxy"},
        }
        assert payload["data"]["needs"]["mediaByPurpose"] == {"subject": 1}

    def test_draft_compile_needs_a_person(self, api):
        pid = _create(api)
        status, payload = _call(
            api,
            "POST",
            f"/prompts/{pid}/compile",
            body={"draft": True, "variables": {"topic": "x"}},
        )
        assert status == 200 and payload["data"]["draft"] is True
        api.ctx.user_id = ""
        status, _ = _call(
            api,
            "POST",
            f"/prompts/{pid}/compile",
            body={"draft": True, "variables": {"topic": "x"}},
        )
        assert status == 401

    def test_inline_compile(self, api):
        status, payload = _call(
            api,
            "POST",
            "/prompts/inline/compile",
            body={"inline": _draft(body="Inline {{topic}}"), "variables": {"topic": "x"}},
        )
        assert status == 200 and payload["data"]["ir"]["messages"][0]["parts"][-1]["text"] == "x"

    def test_missing_required_value_is_400(self, api):
        pid = _create(api)
        _publish(api, pid)
        status, payload = _call(api, "POST", f"/prompts/{pid}/compile", body={"variables": {}})
        assert status == 400 and payload["error"]["code"] == "PROMPTS-007"

    def test_archived_prompt_is_409(self, api):
        pid = _create(api)
        _publish(api, pid)
        _call(api, "POST", f"/prompts/{pid}/archive")
        status, payload = _call(
            api, "POST", f"/prompts/{pid}/compile", body={"variables": {"topic": "x"}}
        )
        assert status == 409 and payload["error"]["code"] == "PROMPTS-009"

    def test_tenantless_service_call_rejected(self, api):
        api.ctx.tenant_id = "system"
        status, _ = _call(api, "POST", "/prompts/x/compile", body={})
        assert status == 401


class TestBindings:
    def test_validate_writes_the_row_and_archive_reads_it(self, api):
        pid = _create(api)
        _publish(api, pid)
        body = {
            "range": "^1",
            "variableNames": ["topic"],
            "binding": {"pipelineId": "p1", "nodeId": "n1", "pipelineName": "Pipe"},
        }
        status, payload = _call(api, "POST", "/prompts/my-prompt/bindings/validate", body=body)
        assert (
            status == 200
            and payload["data"]["valid"] is True
            and payload["data"]["version"] == "1.0.0"
        )
        status, payload = _call(api, "GET", f"/prompts/{pid}/bindings")
        assert [b["promptRef"] for b in payload["data"]["items"]] == ["my-prompt"]
        status, payload = _call(api, "POST", f"/prompts/{pid}/archive")
        assert status == 409 and payload["error"]["code"] == "PROMPTS-004"
        status, payload = _call(
            api, "POST", f"/prompts/{pid}/bindings/remove", body={"pipelineId": "p1"}
        )
        assert status == 200 and payload["data"]["removed"] == 1
        status, _ = _call(api, "POST", f"/prompts/{pid}/archive")
        assert status == 200

    @pytest.mark.parametrize(
        ("model", "stored"),
        [
            ("default-text", {"alias": "default-text"}),
            ("bedrock/m1", {"provider_id": "bedrock", "model_id": "m1"}),
            ({"kind": "alias", "aliasId": "default-text"}, {"alias": "default-text"}),
            (
                {"kind": "providerModel", "providerId": "bedrock", "providerModelId": "m1"},
                {"provider_id": "bedrock", "model_id": "m1"},
            ),
            (
                {
                    "kind": "providerModel",
                    "providerId": "bedrock",
                    "providerModelId": "m1",
                    "region": "us-east-1",
                },
                {"provider_id": "bedrock", "model_id": "m1", "region": "us-east-1"},
            ),
        ],
    )
    def test_validate_accepts_every_standard_model_reference_shape(self, api, model, stored):
        pid = _create(api)
        _publish(api, pid)
        body = {
            "range": "^1",
            "variableNames": ["topic"],
            "model": model,
            "binding": {"pipelineId": "p1", "nodeId": "n1"},
        }
        status, payload = _call(api, "POST", f"/prompts/{pid}/bindings/validate", body=body)
        assert status == 200, payload
        [binding] = api.services[TEST_TENANT_ID].repository.list_bindings(pid)
        assert binding.model == stored

    def test_followers_of_alias_sees_every_normalised_shape(self, api):
        pid = _create(api)
        _publish(api, pid)
        for node, model in (
            ("n1", "default-text"),
            ("n2", {"kind": "alias", "aliasId": "default-text"}),
            ("n3", {"kind": "providerModel", "providerId": "b", "providerModelId": "m"}),
        ):
            body = {
                "variableNames": ["topic"],
                "model": model,
                "binding": {"pipelineId": "p1", "nodeId": node},
            }
            assert _call(api, "POST", f"/prompts/{pid}/bindings/validate", body=body)[0] == 200
        _, followers = api.services[TEST_TENANT_ID].followers_of_alias("default-text")
        assert sorted(b.node_id for b in followers) == ["n1", "n2"]

    def test_binding_write_needs_a_person(self, api):
        pid = _create(api)
        api.ctx.user_id = ""
        body = {"variableNames": ["topic"], "binding": {"pipelineId": "p1", "nodeId": "n1"}}
        status, _ = _call(api, "POST", f"/prompts/{pid}/bindings/validate", body=body)
        assert status == 401
        status, _ = _call(
            api, "POST", f"/prompts/{pid}/bindings/validate", body={"variableNames": ["topic"]}
        )
        assert status == 200

    def test_unpublished_prompt_validates_against_the_draft(self, api):
        pid = _create(api)
        _, payload = _call(
            api, "POST", f"/prompts/{pid}/bindings/validate", body={"variableNames": ["nope"]}
        )
        d = payload["data"]
        assert (
            d["resolvedAgainst"] == "draft"
            and d["unknownVariables"] == ["nope"]
            and d["missingRequiredVariables"] == ["topic"]
        )


class TestExecutions:
    def test_record_apply_execution_service_only(self, api):
        pid = _create(api)
        _publish(api, pid)
        body = {
            "source": "chat",
            "version": "1.0.0",
            "promptTokens": 10,
            "completionTokens": 5,
            "modelId": "m",
            "variables": {"topic": "x"},
        }
        status, _ = _call(api, "POST", f"/prompts/{pid}/executions", body=body)
        assert status == 403
        api.ctx.is_service = True
        status, payload = _call(api, "POST", f"/prompts/{pid}/executions", body=body)
        assert status == 201 and payload["data"]["created"] is True
        exec_id = payload["data"]["executionId"]
        status, payload = _call(api, "GET", f"/prompts/{pid}/executions/{exec_id}")
        assert status == 200
        assert (
            payload["data"]["source"] == "chat"
            and payload["data"]["variables"] == {"topic": "x"}
            and payload["data"]["applied"] is True
        )
        api.ctx.user_id = ""
        status, _ = _call(api, "POST", f"/prompts/{pid}/executions", body=body)
        assert status == 401

    def test_unknown_execution_404_names_retention(self, api):
        pid = _create(api)
        status, payload = _call(api, "GET", f"/prompts/{pid}/executions/nope")
        assert status == 404 and payload["error"]["code"] == "PROMPTS-029"


class TestTransfer:
    def test_export_and_import_round_trip(self, api):
        pid = _create(
            api,
            "Round Trip",
            draft=_draft(
                body="{{topic}}{{outputSchema}}", produces="json", output={"schema": USER_SCHEMA}
            ),
        )
        _publish(api, pid)
        status, body = _call(api, "GET", f"/prompts/{pid}/export", query={"version": "1.0.0"})
        assert status == 200
        document = yaml.safe_load(body)
        assert (
            document["slug"] == "round-trip"
            and document["draft"]["output"]["schema"] == USER_SCHEMA
        )
        assert document["draft"]["variables"] == [
            {"name": "topic", "type": "text", "required": True, "description": ""}
        ]
        document["slug"] = "imported"
        document["name"] = "Imported"
        status, payload = _call(api, "POST", "/prompts/import", raw_body=yaml.safe_dump(document))
        assert status == 201 and payload["data"]["slug"] == "imported"
        _, payload = _call(api, "GET", "/prompts/imported/draft")
        assert payload["data"]["output"]["schema"] == USER_SCHEMA

    def test_import_rejects_bad_yaml(self, api):
        status, _ = _call(api, "POST", "/prompts/import", raw_body="draft: [")
        assert status == 400


class TestUpdateAvailability:
    def test_bulk_answers_keyed_by_reference(self, api):
        pid = _create(api)
        _publish(api, pid)
        _call(
            api,
            "PUT",
            f"/prompts/{pid}/draft",
            body=_draft(variables=[{"name": "topic", "type": "number"}]),
        )
        _publish(api, pid)
        refs = [
            {"promptId": pid, "range": "^1"},
            {"promptId": "my-prompt", "version": "2.0.0"},
            {"promptId": "missing"},
        ]
        status, payload = _call(api, "POST", "/prompts/update-availability", body={"refs": refs})
        assert status == 200
        rows = {r["ref"]: r for r in payload["data"]["items"]}
        assert (
            rows[f"{pid}@^1"]["state"] == "update_available"
            and rows[f"{pid}@^1"]["hasBreakingChanges"] is True
        )
        assert rows["my-prompt@2.0.0"]["state"] == "current"
        assert rows["missing@latest"]["state"] == "no_lineage"

    def test_more_than_a_page_of_refs_is_refused(self, api):
        """One page per call; an unbounded list is a 400, not a slow scan."""
        refs = [{"promptId": f"p-{i}"} for i in range(101)]
        status, _ = _call(api, "POST", "/prompts/update-availability", body={"refs": refs})
        assert status in (400, 422)

    def test_a_failed_read_is_not_reported_as_no_lineage(self, api, monkeypatch):
        """Only a prompt that does not exist answers
        ``no_lineage``; a store read that fails propagates."""
        from domain import services as services_mod

        def _boom(self, ref):
            raise RuntimeError("table unavailable")

        monkeypatch.setattr(services_mod.PromptService, "resolve_prompt_id", _boom)
        # The test resolver has no catch-all handler, so the error reaches us whole;
        # in Lambda the shared handler turns it into a 500.
        with pytest.raises(RuntimeError, match="table unavailable"):
            _call(api, "POST", "/prompts/update-availability", body={"refs": [{"promptId": "x"}]})


class TestAuth:
    def test_missing_permission_is_403(self, api):
        api.ctx.permissions = {"prompts:read"}
        status, _ = _call(api, "POST", "/prompts", body={"name": "x"})
        assert status == 403

    def test_other_tenant_cannot_see(self, api):
        pid = _create(api)
        api.ctx.tenant_id = "t-other"
        status, _ = _call(api, "GET", f"/prompts/{pid}")
        assert status == 404
