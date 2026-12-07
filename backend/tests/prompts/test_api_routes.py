"""API route tests — the resolver, the envelopes, the status codes, and auth.

These tests run the *real* boundary: Powertools' resolver, ``parse_request_body``,
the shared response helpers, and the registered exception handlers, against a
moto-backed service. Only ``get_current_context`` and ``create_service`` are
patched, because those are the two seams the Lambda environment supplies.

The load-bearing assertion in this file is the casing one. A prompt embeds
user-authored JSON Schemas, and the recursive snake→camel converter cannot tell an
author's property name from a field name — so every payload here must travel via
an explicit response model. A test that only checks ``status == 200`` would not
notice a schema whose ``max_tokens`` property silently became ``maxTokens`` and
stopped validating.

"""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest

TEST_TENANT_ID = "t-test"
TEST_USER_ID = "u-test"

ALL_PERMISSIONS = {
    "prompts:read",
    "prompts:create",
    "prompts:update",
    "prompts:delete",
    "prompts:publish",
    "prompts:execute",
}

# A schema whose property names would be mangled by recursive case conversion.
# Every one of these keys must survive verbatim: they are the author's field
# names, and a renamed property means the schema no longer validates the model's
# output.
USER_SCHEMA: dict[str, Any] = {
    "type": "object",
    "required": ["shot_list", "max_tokens"],
    "properties": {
        "shot_list": {"type": "array", "items": {"type": "string"}},
        "max_tokens": {"type": "integer"},
        "camera_angle": {"type": "string", "enum": ["wide_shot", "close_up"]},
    },
}

_LEAKY_KEYS = ("shotList", "maxTokens", "cameraAngle")


class FakeSchemaGateway:
    """Returns the caller's schema so a resolved payload is recognizable."""

    def resolve(self, *, block_id: str, major: int) -> dict[str, Any]:
        return USER_SCHEMA


class FakePipelines:
    def __init__(self, referencing: list[str] | None = None) -> None:
        self.referencing = referencing or []

    def references_prompt(self, tenant_id: str, prompt_id: str) -> list[str]:
        return self.referencing


@pytest.fixture
def api(ddb_resource, monkeypatch):
    """The handler app wired to a moto-backed service, plus the mutable context.

    Every route module imports ``get_current_context`` and ``create_service``
    directly from ``deps``, so each module's own binding has to be patched — a
    single patch on ``deps`` would leave the already-imported names untouched.
    """
    import handler as handler_module
    from domain.services import PromptService
    from infra.repositories import PromptRepository
    from routes import aliases as aliases_route
    from routes import bindings as bindings_route
    from routes import compile as compile_route
    from routes import draft as draft_route
    from routes import prompts as prompts_route
    from routes import usage as usage_route
    from routes import versions as versions_route

    state = SimpleNamespace(pipelines=FakePipelines())

    def _make_service(tenant_id):
        repo = PromptRepository("test-prompts-table", tenant_id, dynamodb_resource=ddb_resource)
        return PromptService(
            repo,
            schema_gateway=FakeSchemaGateway(),
            pipelines_gateway=state.pipelines,
        )

    ctx = SimpleNamespace(
        tenant_id=TEST_TENANT_ID,
        user_id=TEST_USER_ID,
        permissions=set(ALL_PERMISSIONS),
        is_admin=False,
    )

    def _make_executions_repo():
        from infra.executions_repository import ExecutionsRepository

        return ExecutionsRepository("test-prompt-executions-table", dynamodb_resource=ddb_resource)

    for module in (
        prompts_route,
        draft_route,
        versions_route,
        aliases_route,
        compile_route,
        bindings_route,
        usage_route,
    ):
        monkeypatch.setattr(module, "get_current_context", lambda: ctx)
        monkeypatch.setattr(module, "create_service", _make_service)
        if hasattr(module, "create_executions_repo"):
            monkeypatch.setattr(module, "create_executions_repo", _make_executions_repo)

    return SimpleNamespace(app=handler_module.app, ctx=ctx, state=state)


def _event(method, path, *, body=None, headers=None, query=None):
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
        "body": json.dumps(body) if body is not None else None,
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


def _call(api, method, path, *, body=None, headers=None, query=None):
    resp = api.app.resolve(
        _event(method, path, body=body, headers=headers, query=query), _LAMBDA_CTX
    )
    return resp["statusCode"], json.loads(resp["body"])


# ---------------------------------------------------------------------------
# Fixtures for content shapes
# ---------------------------------------------------------------------------


def _draft_body(**overrides) -> dict[str, Any]:
    """A minimal valid v2 draft in wire (camelCase) form."""
    base: dict[str, Any] = {
        # ``category`` and ``modalityIo`` are required on the wire — the body is a
        # full replace, so the request model has no default for either.
        "category": "chat",
        "modalityIo": {"input": ["text"], "output": ["text"]},
        "segments": [
            {"segmentId": "s1", "role": "user", "templateBody": "Summarize {{topic}}"},
        ],
        "slots": [{"name": "topic", "required": True}],
    }
    base.update(overrides)
    return base


def _create(api, name="My Prompt", draft=None) -> str:
    body: dict[str, Any] = {"name": name}
    if draft is not None:
        body["draft"] = draft
    status, payload = _call(api, "POST", "/prompts", body=body)
    assert status == 201, payload
    return payload["data"]["promptId"]


def _publish(api, prompt_id, release_notes="v1") -> dict[str, Any]:
    status, payload = _call(
        api, "POST", f"/prompts/{prompt_id}/versions", body={"release_notes": release_notes}
    )
    assert status == 201, payload
    return payload["data"]


# ---------------------------------------------------------------------------
# Catalog routes
# ---------------------------------------------------------------------------


class TestCreate:
    def test_returns_201_with_camelcase_envelope(self, api):
        status, body = _call(api, "POST", "/prompts", body={"name": "Test Prompt"})
        assert status == 201
        assert set(body) >= {"data", "meta"}
        assert body["data"]["name"] == "Test Prompt"
        assert body["data"]["promptId"]

    def test_no_structural_or_tenant_leakage(self, api):
        _, body = _call(api, "POST", "/prompts", body={"name": "Test Prompt"})
        for leaked in ("PK", "SK", "GSI1PK", "entity_type", "tenant_id", "tenantId"):
            assert leaked not in body["data"]

    def test_new_prompt_is_a_draft_with_no_version(self, api):
        _, body = _call(api, "POST", "/prompts", body={"name": "Test Prompt"})
        assert body["data"]["status"] == "draft"
        assert "latestPublishedVersion" not in body["data"]  # exclude_none

    def test_accepts_a_full_draft_inline(self, api):
        _, body = _call(
            api, "POST", "/prompts", body={"name": "With Draft", "draft": _draft_body()}
        )
        assert body["data"]["category"] == "chat"

    def test_missing_name_is_a_400(self, api):
        status, body = _call(api, "POST", "/prompts", body={})
        assert status == 400
        assert "name" in json.dumps(body)

    def test_unknown_field_is_rejected(self, api):
        """``extra="forbid"`` — a typo'd field must not be silently dropped."""
        status, _ = _call(api, "POST", "/prompts", body={"name": "X", "modelType": "bedrock"})
        assert status == 400

    def test_duplicate_name_is_409(self, api):
        _create(api, "Dupe")
        status, body = _call(api, "POST", "/prompts", body={"name": "Dupe"})
        assert status == 409
        assert body["error"]["code"] == "PROMPTS-005"

    def test_malformed_json_is_400(self, api):
        event = _event("POST", "/prompts")
        event["body"] = "{not json"
        resp = api.app.resolve(event, _LAMBDA_CTX)
        assert resp["statusCode"] == 400


class TestSlugReferences:
    """``{promptRef}`` on the read and compile routes is an id or a slug."""

    def test_create_accepts_an_authored_slug_and_echoes_it(self, api):
        status, payload = _call(
            api,
            "POST",
            "/prompts",
            body={"name": "Product Shot", "slug": "product-shot-description"},
        )
        assert status == 201, payload
        assert payload["data"]["slug"] == "product-shot-description"

    def test_create_derives_a_slug_when_none_is_given(self, api):
        status, payload = _call(api, "POST", "/prompts", body={"name": "Speaker Name Extraction"})
        assert status == 201, payload
        assert payload["data"]["slug"] == "speaker-name-extraction"

    def test_malformed_authored_slug_is_a_request_error(self, api):
        status, payload = _call(api, "POST", "/prompts", body={"name": "X", "slug": "Not Valid"})
        assert status == 400, payload

    def test_duplicate_authored_slug_is_a_conflict_with_its_own_code(self, api):
        _call(api, "POST", "/prompts", body={"name": "One", "slug": "shared"})
        status, payload = _call(api, "POST", "/prompts", body={"name": "Two", "slug": "shared"})
        assert status == 409, payload
        assert payload["error"]["code"] == "PROMPTS-026"

    def test_get_by_slug_returns_the_same_prompt_as_get_by_id(self, api):
        prompt_id = _create(api, name="Greeter")
        _, by_id = _call(api, "GET", f"/prompts/{prompt_id}")
        status, by_slug = _call(api, "GET", "/prompts/greeter")
        assert status == 200, by_slug
        assert by_slug["data"]["promptId"] == prompt_id
        assert by_slug["data"] == by_id["data"]

    def test_compile_by_slug_is_the_compile_by_id(self, api):
        prompt_id = _create(api, name="Greeter", draft=_draft_body())
        _publish(api, prompt_id)
        status, payload = _call(
            api, "POST", "/prompts/greeter/compile", body={"slots": {"topic": "Ada"}}
        )
        assert status == 200, payload
        assert payload["data"]["promptId"] == prompt_id
        assert payload["data"]["version"] == 1

    def test_every_read_route_accepts_the_slug(self, api):
        """Reads accept an id or a slug; lifecycle writes stay id-addressed. A slug
        that works on some reads and not others is the inconsistency this pins."""
        prompt_id = _create(api, name="Greeter", draft=_draft_body())
        _publish(api, prompt_id)
        for path in (
            "",
            "/draft",
            "/versions",
            "/versions/1",
            "/aliases",
            "/usage",
            "/executions",
        ):
            status, payload = _call(api, "GET", f"/prompts/greeter{path}")
            assert status == 200, (path, payload)

    def test_unknown_slug_is_404_with_the_not_found_code(self, api):
        status, payload = _call(api, "GET", "/prompts/nobody-here")
        assert status == 404, payload
        assert payload["error"]["code"] == "PROMPTS-001"


class TestValidateBindings:
    def test_validates_by_slug_and_returns_the_declaration(self, api):
        prompt_id = _create(api, name="Greeter", draft=_draft_body())
        _publish(api, prompt_id)
        status, payload = _call(
            api,
            "POST",
            "/prompts/greeter/bindings/validate",
            body={"slotNames": ["topic", "nope"]},
        )
        assert status == 200, payload
        data = payload["data"]
        assert data["promptId"] == prompt_id
        assert data["slug"] == "greeter"
        assert data["resolvedAgainst"] == "version"
        assert data["unknownSlots"] == ["nope"]
        assert data["valid"] is False
        assert [s["name"] for s in data["slots"]]

    def test_is_a_read_not_an_execute(self, api):
        """Gated by prompts:read in the authorizer table; here the handler itself
        must not demand prompts:execute either."""
        prompt_id = _create(api, name="Greeter", draft=_draft_body())
        api.ctx.permissions = {"prompts:read"}
        status, payload = _call(
            api, "POST", f"/prompts/{prompt_id}/bindings/validate", body={"slotNames": []}
        )
        assert status == 200, payload
        assert payload["data"]["resolvedAgainst"] == "draft"


class TestList:
    def test_paginated_envelope(self, api):
        _create(api, "P1")
        status, body = _call(api, "GET", "/prompts", query={"pageSize": "10"})
        assert status == 200
        assert "items" in body["data"]
        assert body["data"]["pagination"]["pageSize"] == 10

    def test_items_are_camelcase(self, api):
        _create(api, "P1")
        _, body = _call(api, "GET", "/prompts")
        item = body["data"]["items"][0]
        assert "promptId" in item
        assert "modalityIo" in item
        assert "prompt_id" not in item

    def test_q_filters_by_name(self, api):
        _create(api, "Alpha")
        _create(api, "Beta")
        _, body = _call(api, "GET", "/prompts", query={"q": "alph"})
        assert [i["name"] for i in body["data"]["items"]] == ["Alpha"]

    def test_input_modality_facet(self, api):
        _create(
            api, "Video", draft=_draft_body(modalityIo={"input": ["video"], "output": ["json"]})
        )
        _create(api, "Plain")
        _, body = _call(api, "GET", "/prompts", query={"inputModality": "video"})
        assert [i["name"] for i in body["data"]["items"]] == ["Video"]

    def test_output_modality_facet(self, api):
        _create(api, "Json", draft=_draft_body(modalityIo={"input": ["text"], "output": ["json"]}))
        _create(api, "Plain")
        _, body = _call(api, "GET", "/prompts", query={"outputModality": "json"})
        assert [i["name"] for i in body["data"]["items"]] == ["Json"]

    def test_capability_facet(self, api):
        _create(
            api,
            "Roled",
            draft=_draft_body(
                segments=[
                    {"segmentId": "sys", "role": "system", "templateBody": "You are terse"},
                    {"segmentId": "s1", "role": "user", "templateBody": "Hi", "order": 1},
                ],
                slots=[],
            ),
        )
        _create(api, "Plain")
        _, body = _call(api, "GET", "/prompts", query={"capability": "needsRoles"})
        assert [i["name"] for i in body["data"]["items"]] == ["Roled"]

    def test_unknown_capability_facet_is_rejected_not_silently_empty(self, api):
        """An empty list would read as "nothing matches", hiding the typo."""
        _create(api, "P1")
        status, body = _call(api, "GET", "/prompts", query={"capability": "needs_roles"})
        assert status == 400
        assert body["error"]["field"] == "capability"

    def test_tags_filter_requires_every_tag(self, api):
        _call(api, "POST", "/prompts", body={"name": "Both", "tags": ["a", "b"]})
        _call(api, "POST", "/prompts", body={"name": "One", "tags": ["a"]})
        _, body = _call(api, "GET", "/prompts", query={"tags": "a,b"})
        assert [i["name"] for i in body["data"]["items"]] == ["Both"]

    def test_owner_me_resolves_to_the_caller(self, api):
        _create(api, "Mine")
        _, body = _call(api, "GET", "/prompts", query={"owner": "me"})
        assert [i["name"] for i in body["data"]["items"]] == ["Mine"]
        _, other = _call(api, "GET", "/prompts", query={"owner": "someone-else"})
        assert other["data"]["items"] == []

    def test_archived_are_hidden_until_asked_for(self, api):
        prompt_id = _create(api, "Gone")
        _call(api, "DELETE", f"/prompts/{prompt_id}")
        _, body = _call(api, "GET", "/prompts")
        assert body["data"]["items"] == []
        _, archived = _call(api, "GET", "/prompts", query={"status": "archived"})
        assert [i["name"] for i in archived["data"]["items"]] == ["Gone"]

    def test_sort_by_name(self, api):
        _create(api, "Zeta")
        _create(api, "Alpha")
        _, body = _call(api, "GET", "/prompts", query={"sort": "name"})
        assert [i["name"] for i in body["data"]["items"]] == ["Alpha", "Zeta"]

    def test_pagination_walks_every_item_once(self, api):
        for i in range(5):
            _create(api, f"P{i}")
        seen: list[str] = []
        cursor = None
        while True:
            query = {"pageSize": "2"}
            if cursor:
                query["cursor"] = cursor
            _, body = _call(api, "GET", "/prompts", query=query)
            seen.extend(i["name"] for i in body["data"]["items"])
            cursor = body["data"]["pagination"].get("nextCursor")
            if not cursor:
                break
        assert sorted(seen) == ["P0", "P1", "P2", "P3", "P4"]

    def test_page_size_over_the_cap_is_rejected(self, api):
        status, _ = _call(api, "GET", "/prompts", query={"pageSize": "500"})
        assert status == 422


class TestGetUpdateArchive:
    def test_get_returns_the_prompt(self, api):
        prompt_id = _create(api)
        status, body = _call(api, "GET", f"/prompts/{prompt_id}")
        assert status == 200
        assert body["data"]["promptId"] == prompt_id

    def test_missing_prompt_is_404_prompts_001(self, api):
        status, body = _call(api, "GET", "/prompts/does-not-exist")
        assert status == 404
        assert body["error"]["code"] == "PROMPTS-001"

    def test_patch_updates_description(self, api):
        prompt_id = _create(api)
        status, body = _call(
            api, "PATCH", f"/prompts/{prompt_id}", body={"description": "now described"}
        )
        assert status == 200
        assert body["data"]["description"] == "now described"

    def test_patch_rename_reslugs(self, api):
        prompt_id = _create(api, "Old Name")
        _, body = _call(api, "PATCH", f"/prompts/{prompt_id}", body={"name": "New Name"})
        assert body["data"]["name"] == "New Name"
        assert body["data"]["slug"] == "new-name"

    def test_patch_cannot_set_content(self, api):
        """Content belongs to the draft, which has its own optimistic lock."""
        prompt_id = _create(api)
        status, _ = _call(api, "PATCH", f"/prompts/{prompt_id}", body={"segments": []})
        assert status == 400

    def test_delete_archives_and_schedules_purge(self, api):
        prompt_id = _create(api)
        status, body = _call(api, "DELETE", f"/prompts/{prompt_id}")
        assert status == 200
        assert body["data"]["status"] == "archived"
        assert body["data"]["scheduledPurgeAt"]

    def test_referenced_prompt_cannot_be_archived(self, api):
        prompt_id = _create(api)
        api.state.pipelines = FakePipelines(["pl-1"])
        status, body = _call(api, "DELETE", f"/prompts/{prompt_id}")
        assert status == 409
        assert body["error"]["code"] == "PROMPTS-004"

    def test_restore_returns_to_draft(self, api):
        prompt_id = _create(api)
        _call(api, "DELETE", f"/prompts/{prompt_id}")
        status, body = _call(api, "POST", f"/prompts/{prompt_id}/restore")
        assert status == 200
        assert body["data"]["status"] == "draft"
        assert "scheduledPurgeAt" not in body["data"]

    def test_duplicate_returns_201_with_a_new_id(self, api):
        prompt_id = _create(api, "Original", draft=_draft_body())
        status, body = _call(api, "POST", f"/prompts/{prompt_id}/duplicate", body={"name": "Copy"})
        assert status == 201
        assert body["data"]["name"] == "Copy"
        assert body["data"]["promptId"] != prompt_id


# ---------------------------------------------------------------------------
# Draft routes
# ---------------------------------------------------------------------------


class TestDraft:
    def test_get_draft(self, api):
        prompt_id = _create(api, draft=_draft_body())
        status, body = _call(api, "GET", f"/prompts/{prompt_id}/draft")
        assert status == 200
        assert body["data"]["segments"][0]["segmentId"] == "s1"
        assert body["data"]["slots"][0]["name"] == "topic"

    def test_put_draft_returns_draft_and_validation(self, api):
        prompt_id = _create(api)
        status, body = _call(api, "PUT", f"/prompts/{prompt_id}/draft", body=_draft_body())
        assert status == 200
        assert body["data"]["draft"]["segments"][0]["templateBody"] == "Summarize {{topic}}"
        assert body["data"]["validation"]["valid"] is True

    @pytest.mark.parametrize("omitted", ["category", "modalityIo"])
    def test_omitting_a_derived_facet_input_is_a_400(self, api, omitted):
        """A full replace has no safe default for either facet.

        A defaulted ``category`` would silently re-file a video prompt as ``chat``;
        a defaulted ``modalityIo`` would empty the modality lists that the derived
        capabilities are read from, downgrading them so the capability gate admits
        a destination that cannot run the prompt. Neither is inferable, so both are
        required.
        """
        prompt_id = _create(api)
        body = _draft_body()
        del body[omitted]
        status, payload = _call(api, "PUT", f"/prompts/{prompt_id}/draft", body=body)
        assert status == 400
        assert omitted in json.dumps(payload)

    def test_undefined_slot_is_reported_but_the_draft_still_saves(self, api):
        prompt_id = _create(api)
        status, body = _call(
            api,
            "PUT",
            f"/prompts/{prompt_id}/draft",
            body=_draft_body(segments=[{"segmentId": "s1", "templateBody": "{{ghost}}"}], slots=[]),
        )
        assert status == 200
        assert body["data"]["validation"]["valid"] is False
        assert "ghost" in json.dumps(body["data"]["validation"]["errors"])

    def test_segment_body_whitespace_is_preserved(self, api):
        """A body is authored content; the inherited strip would eat indentation."""
        prompt_id = _create(api)
        body_text = "  indented\n"
        _, body = _call(
            api,
            "PUT",
            f"/prompts/{prompt_id}/draft",
            body=_draft_body(segments=[{"segmentId": "s1", "templateBody": body_text}], slots=[]),
        )
        assert body["data"]["draft"]["segments"][0]["templateBody"] == body_text

    def test_stale_lock_header_is_409(self, api):
        prompt_id = _create(api, draft=_draft_body())
        status, body = _call(
            api,
            "PUT",
            f"/prompts/{prompt_id}/draft",
            body=_draft_body(),
            headers={"If-Unmodified-Since-Version": "1999-01-01T00:00:00Z"},
        )
        assert status == 409
        assert body["error"]["code"] == "CONFLICT"

    def test_current_lock_header_is_accepted(self, api):
        prompt_id = _create(api, draft=_draft_body())
        _, current = _call(api, "GET", f"/prompts/{prompt_id}/draft")
        status, _ = _call(
            api,
            "PUT",
            f"/prompts/{prompt_id}/draft",
            body=_draft_body(),
            headers={"If-Unmodified-Since-Version": current["data"]["updatedAt"]},
        )
        assert status == 200

    def test_lock_header_is_case_insensitive(self, api):
        prompt_id = _create(api, draft=_draft_body())
        status, _ = _call(
            api,
            "PUT",
            f"/prompts/{prompt_id}/draft",
            body=_draft_body(),
            headers={"if-unmodified-since-version": "1999-01-01T00:00:00Z"},
        )
        assert status == 409

    def test_explicit_null_clears_the_output_contract(self, api):
        prompt_id = _create(
            api,
            draft=_draft_body(
                outputContract={"jsonSchema": USER_SCHEMA, "enforcementMode": "prompt_instructed"}
            ),
        )
        _, body = _call(
            api,
            "PUT",
            f"/prompts/{prompt_id}/draft",
            body=_draft_body(outputContract=None),
        )
        assert "outputContract" not in body["data"]["draft"]

    def test_author_schema_property_names_survive(self, api):
        prompt_id = _create(
            api,
            draft=_draft_body(
                outputContract={"jsonSchema": USER_SCHEMA, "enforcementMode": "prompt_instructed"}
            ),
        )
        _, body = _call(api, "GET", f"/prompts/{prompt_id}/draft")
        schema = body["data"]["outputContract"]["jsonSchema"]
        assert schema == USER_SCHEMA
        assert not any(key in json.dumps(schema) for key in _LEAKY_KEYS)

    def test_shape_error_is_raised_not_reported(self, api):
        prompt_id = _create(api)
        status, body = _call(
            api,
            "PUT",
            f"/prompts/{prompt_id}/draft",
            body=_draft_body(
                segments=[{"segmentId": "s1", "contentType": "schema_ref", "templateBody": ""}]
            ),
        )
        assert status == 400
        assert body["error"]["code"] == "PROMPTS-018"

    def test_validate_endpoint_reports_without_saving(self, api):
        prompt_id = _create(api, draft=_draft_body())
        status, body = _call(api, "POST", f"/prompts/{prompt_id}/draft/validate")
        assert status == 200
        assert body["data"]["valid"] is True

    def test_unused_slot_is_a_warning(self, api):
        prompt_id = _create(
            api,
            draft=_draft_body(
                segments=[{"segmentId": "s1", "templateBody": "no slots here"}],
                slots=[{"name": "topic"}],
            ),
        )
        _, body = _call(api, "POST", f"/prompts/{prompt_id}/draft/validate")
        assert body["data"]["valid"] is True
        assert "topic" in json.dumps(body["data"]["warnings"])


class TestDraftCompile:
    def test_previews_the_unpublished_draft(self, api):
        prompt_id = _create(api, draft=_draft_body())
        status, body = _call(
            api,
            "POST",
            f"/prompts/{prompt_id}/draft/compile",
            body={"slots": {"topic": "otters"}},
        )
        assert status == 200
        assert body["data"]["version"] == 0
        assert body["data"]["ir"]["messages"][0]["parts"][0]["text"] == "Summarize otters"

    def test_preview_ignores_the_cost_gate(self, api):
        """An author must be able to *see* the output that explains the gate."""
        prompt_id = _create(
            api,
            draft=_draft_body(
                outputContract={
                    "enforcementMode": "segment_definition_array",
                    "jsonSchema": USER_SCHEMA,
                    "passCount": 3,
                    "segmentDefinitions": [
                        {"name": "a", "fields": {"x": {"type": "string"}}},
                        {"name": "b", "fields": {"y": {"type": "integer"}}},
                        {"name": "c", "fields": {"z": {"type": "boolean"}}},
                    ],
                }
            ),
        )
        status, body = _call(
            api, "POST", f"/prompts/{prompt_id}/draft/compile", body={"slots": {"topic": "x"}}
        )
        assert status == 200
        assert body["data"]["outputContract"]["passCount"] == 3

    def test_history_is_folded_per_policy(self, api):
        prompt_id = _create(
            api,
            draft=_draft_body(
                invocationContext={"historyPolicy": {"kind": "windowed", "window": 1}}
            ),
        )
        _, body = _call(
            api,
            "POST",
            f"/prompts/{prompt_id}/draft/compile",
            body={
                "slots": {"topic": "x"},
                "history": [
                    {"role": "user", "text": "old"},
                    {"role": "assistant", "text": "recent"},
                ],
            },
        )
        rendered = json.dumps(body["data"]["ir"])
        assert "recent" in rendered
        assert "old" not in rendered


# ---------------------------------------------------------------------------
# Versions
# ---------------------------------------------------------------------------


class TestVersions:
    def test_publish_returns_201_with_version_1(self, api):
        prompt_id = _create(api, draft=_draft_body())
        data = _publish(api, prompt_id)
        assert data["version"] == 1
        assert data["status"] == "published"

    def test_publish_derives_capabilities(self, api):
        prompt_id = _create(
            api,
            draft=_draft_body(
                segments=[
                    {"segmentId": "sys", "role": "system", "templateBody": "Be terse"},
                    {"segmentId": "s1", "role": "user", "templateBody": "Hi", "order": 1},
                ],
                slots=[],
            ),
        )
        data = _publish(api, prompt_id)
        assert data["capabilityRequirements"]["needsRoles"] is True

    def test_publish_blocks_on_a_template_error(self, api):
        prompt_id = _create(
            api,
            draft=_draft_body(
                segments=[{"segmentId": "s1", "templateBody": "{{#if x}}unclosed"}], slots=[]
            ),
        )
        status, body = _call(api, "POST", f"/prompts/{prompt_id}/versions", body={})
        assert status == 400
        assert body["error"]["code"] == "PROMPTS-006"

    def test_publish_blocks_on_an_unbound_template_variable(self, api):
        prompt_id = _create(
            api,
            draft=_draft_body(
                templateVariables=[{"name": "body", "substituteInto": "segments[0].templateBody"}]
            ),
        )
        status, body = _call(api, "POST", f"/prompts/{prompt_id}/versions", body={})
        assert status == 400
        assert body["error"]["code"] == "PROMPTS-021"

    def test_publish_blocks_over_the_cost_threshold(self, api):
        """passCount is a cost multiplier: each definition is a full media pass."""
        definitions = [{"name": f"d{i}", "fields": {f"f{i}": {"type": "string"}}} for i in range(7)]
        prompt_id = _create(
            api,
            draft=_draft_body(
                outputContract={
                    "enforcementMode": "segment_definition_array",
                    "jsonSchema": USER_SCHEMA,
                    "passCount": 7,
                    "segmentDefinitions": definitions,
                }
            ),
        )
        status, body = _call(api, "POST", f"/prompts/{prompt_id}/versions", body={})
        assert status == 400
        assert body["error"]["code"] == "PROMPTS-022"

    def test_list_versions_under_items(self, api):
        prompt_id = _create(api, draft=_draft_body())
        _publish(api, prompt_id)
        status, body = _call(api, "GET", f"/prompts/{prompt_id}/versions")
        assert status == 200
        assert [v["version"] for v in body["data"]["items"]] == [1]
        assert "promptId" in body["data"]["items"][0]

    def test_get_one_version(self, api):
        prompt_id = _create(api, draft=_draft_body())
        _publish(api, prompt_id)
        status, body = _call(api, "GET", f"/prompts/{prompt_id}/versions/1")
        assert status == 200
        assert body["data"]["version"] == 1

    def test_missing_version_is_404_prompts_002(self, api):
        prompt_id = _create(api, draft=_draft_body())
        status, body = _call(api, "GET", f"/prompts/{prompt_id}/versions/9")
        assert status == 404
        assert body["error"]["code"] == "PROMPTS-002"

    def test_deprecate_a_version(self, api):
        prompt_id = _create(api, draft=_draft_body())
        _publish(api, prompt_id)
        status, body = _call(
            api,
            "POST",
            f"/prompts/{prompt_id}/versions/1/deprecate",
            body={"message": "use v2"},
        )
        assert status == 200
        assert body["data"]["status"] == "deprecated"
        assert body["data"]["deprecationMessage"] == "use v2"

    def test_published_contract_schema_survives_verbatim(self, api):
        prompt_id = _create(
            api,
            draft=_draft_body(
                outputContract={"jsonSchema": USER_SCHEMA, "enforcementMode": "post_hoc_validate"}
            ),
        )
        data = _publish(api, prompt_id)
        assert data["outputContract"]["jsonSchema"] == USER_SCHEMA


# ---------------------------------------------------------------------------
# Aliases
# ---------------------------------------------------------------------------


class TestAliases:
    def test_latest_is_managed_automatically(self, api):
        prompt_id = _create(api, draft=_draft_body())
        _publish(api, prompt_id)
        status, body = _call(api, "GET", f"/prompts/{prompt_id}/aliases")
        assert status == 200
        assert body["data"]["aliases"] == {"latest": 1}

    def test_set_an_alias_reports_the_previous_version(self, api):
        prompt_id = _create(api, draft=_draft_body())
        _publish(api, prompt_id)
        _publish(api, prompt_id, "v2")
        _call(api, "PUT", f"/prompts/{prompt_id}/aliases/production", body={"version": 1})
        status, body = _call(
            api, "PUT", f"/prompts/{prompt_id}/aliases/production", body={"version": 2}
        )
        assert status == 200
        assert body["data"]["version"] == 2
        assert body["data"]["previousVersion"] == 1

    def test_alias_names_are_not_case_converted(self, api):
        """``prod_eu`` is an author's key, not a field name."""
        prompt_id = _create(api, draft=_draft_body())
        _publish(api, prompt_id)
        _call(api, "PUT", f"/prompts/{prompt_id}/aliases/prod_eu", body={"version": 1})
        _, body = _call(api, "GET", f"/prompts/{prompt_id}/aliases")
        assert body["data"]["aliases"]["prod_eu"] == 1
        assert "prodEu" not in body["data"]["aliases"]

    def test_alias_to_a_missing_version_is_404(self, api):
        prompt_id = _create(api, draft=_draft_body())
        _publish(api, prompt_id)
        status, body = _call(
            api, "PUT", f"/prompts/{prompt_id}/aliases/production", body={"version": 9}
        )
        assert status == 404
        assert body["error"]["code"] == "PROMPTS-002"

    def test_alias_to_a_deprecated_version_is_409(self, api):
        prompt_id = _create(api, draft=_draft_body())
        _publish(api, prompt_id)
        _call(api, "POST", f"/prompts/{prompt_id}/versions/1/deprecate", body={})
        status, body = _call(
            api, "PUT", f"/prompts/{prompt_id}/aliases/production", body={"version": 1}
        )
        assert status == 409
        assert body["error"]["code"] == "PROMPTS-011"

    def test_delete_an_alias(self, api):
        prompt_id = _create(api, draft=_draft_body())
        _publish(api, prompt_id)
        _call(api, "PUT", f"/prompts/{prompt_id}/aliases/production", body={"version": 1})
        status, body = _call(api, "DELETE", f"/prompts/{prompt_id}/aliases/production")
        assert status == 200
        assert "version" not in body["data"]  # exclude_none on a null version
        _, aliases = _call(api, "GET", f"/prompts/{prompt_id}/aliases")
        assert "production" not in aliases["data"]["aliases"]

    def test_latest_cannot_be_deleted(self, api):
        prompt_id = _create(api, draft=_draft_body())
        _publish(api, prompt_id)
        status, body = _call(api, "DELETE", f"/prompts/{prompt_id}/aliases/latest")
        assert status == 409
        assert body["error"]["code"] == "PROMPTS-010"

    def test_version_zero_is_rejected(self, api):
        prompt_id = _create(api, draft=_draft_body())
        status, _ = _call(
            api, "PUT", f"/prompts/{prompt_id}/aliases/production", body={"version": 0}
        )
        assert status == 400


# ---------------------------------------------------------------------------
# Compile — the Models Service boundary
# ---------------------------------------------------------------------------


class TestCompile:
    def test_resolves_latest_by_default(self, api):
        prompt_id = _create(api, draft=_draft_body())
        _publish(api, prompt_id)
        status, body = _call(
            api, "POST", f"/prompts/{prompt_id}/compile", body={"slots": {"topic": "otters"}}
        )
        assert status == 200
        assert body["data"]["version"] == 1
        assert body["data"]["alias"] == "latest"
        assert body["data"]["ir"]["messages"][0]["parts"][0]["text"] == "Summarize otters"

    def test_named_alias(self, api):
        prompt_id = _create(api, draft=_draft_body())
        _publish(api, prompt_id)
        _publish(api, prompt_id, "v2")
        _call(api, "PUT", f"/prompts/{prompt_id}/aliases/production", body={"version": 1})
        _, body = _call(
            api,
            "POST",
            f"/prompts/{prompt_id}/compile",
            body={"alias": "production", "slots": {"topic": "x"}},
        )
        assert body["data"]["version"] == 1

    def test_unknown_alias_is_404_prompts_003(self, api):
        prompt_id = _create(api, draft=_draft_body())
        _publish(api, prompt_id)
        status, body = _call(
            api, "POST", f"/prompts/{prompt_id}/compile", body={"alias": "nope", "slots": {}}
        )
        assert status == 404
        assert body["error"]["code"] == "PROMPTS-003"

    def test_missing_required_slot_is_400_prompts_007(self, api):
        prompt_id = _create(api, draft=_draft_body())
        _publish(api, prompt_id)
        status, body = _call(api, "POST", f"/prompts/{prompt_id}/compile", body={"slots": {}})
        assert status == 400
        assert body["error"]["code"] == "PROMPTS-007"

    def test_archived_prompt_cannot_compile(self, api):
        prompt_id = _create(api, draft=_draft_body())
        _publish(api, prompt_id)
        _call(api, "DELETE", f"/prompts/{prompt_id}")
        status, body = _call(
            api, "POST", f"/prompts/{prompt_id}/compile", body={"slots": {"topic": "x"}}
        )
        assert status == 409
        assert body["error"]["code"] == "PROMPTS-009"

    def test_template_variables_are_not_accepted_at_invocation(self, api):
        """They are frozen into the version; accepting them would rewrite it."""
        prompt_id = _create(api, draft=_draft_body())
        _publish(api, prompt_id)
        status, _ = _call(
            api,
            "POST",
            f"/prompts/{prompt_id}/compile",
            body={"slots": {"topic": "x"}, "templateVariables": {"body": "hacked"}},
        )
        assert status == 400

    def test_carries_the_gating_inputs_for_the_models_service(self, api):
        prompt_id = _create(
            api,
            draft=_draft_body(
                outputContract={
                    "schemaRef": {"blockId": "sch-1", "major": 1},
                    "enforcementMode": "native_tool_schema",
                    "onUnsupported": "degrade_to_prompt_instruction",
                },
                invocationContext={
                    "invocationMode": "agent_step",
                    "toolBindings": [
                        {"name": "search", "description": "find", "inputSchema": USER_SCHEMA}
                    ],
                },
            ),
        )
        _publish(api, prompt_id)
        _, body = _call(
            api, "POST", f"/prompts/{prompt_id}/compile", body={"slots": {"topic": "x"}}
        )
        data = body["data"]
        assert data["capabilityRequirements"]["needsToolUse"] is True
        assert data["outputContract"]["enforcementMode"] == "native_tool_schema"
        assert data["outputContract"]["onUnsupported"] == "degrade_to_prompt_instruction"
        assert data["invocationContext"]["invocationMode"] == "agent_step"
        assert data["toolDefinitions"][0]["name"] == "search"

    def test_resolved_schemas_travel_verbatim(self, api):
        """Both the output schema and a tool schema keep the author's key names."""
        prompt_id = _create(
            api,
            draft=_draft_body(
                outputContract={
                    "schemaRef": {"blockId": "sch-1", "major": 1},
                    "enforcementMode": "native_structured_output",
                },
                invocationContext={
                    "toolBindings": [{"name": "search", "inputSchema": USER_SCHEMA}]
                },
            ),
        )
        _publish(api, prompt_id)
        _, body = _call(
            api, "POST", f"/prompts/{prompt_id}/compile", body={"slots": {"topic": "x"}}
        )
        assert body["data"]["resolvedOutputSchema"] == USER_SCHEMA
        assert body["data"]["toolDefinitions"][0]["inputSchema"] == USER_SCHEMA
        assert not any(key in json.dumps(body["data"]) for key in _LEAKY_KEYS)

    def test_the_ir_names_no_provider_fields(self, api):
        prompt_id = _create(
            api,
            draft=_draft_body(
                segments=[
                    {
                        "segmentId": "media",
                        "role": "user",
                        "contentType": "video_ref",
                        "mediaUrl": "s3://bucket/clip.mp4",
                    }
                ],
                slots=[],
                modalityIo={"input": ["video"], "output": ["json"]},
            ),
        )
        _publish(api, prompt_id)
        _, body = _call(api, "POST", f"/prompts/{prompt_id}/compile", body={"slots": {}})
        part = body["data"]["ir"]["messages"][0]["parts"][0]
        assert part["mediaUrl"] == "s3://bucket/clip.mp4"
        for provider_field in ("source", "inlineData", "image_url", "bytes", "media_sources"):
            assert provider_field not in part

    def test_entity_anchors_reach_the_top_level(self, api):
        prompt_id = _create(
            api,
            draft=_draft_body(
                segments=[
                    {
                        "segmentId": "anchor",
                        "role": "none",
                        "contentType": "entity_ref",
                        "entityRefs": [
                            {
                                "name": "hero",
                                "mediaType": "image",
                                "mediaUrl": "s3://b/hero.png",
                            }
                        ],
                    }
                ],
                slots=[],
            ),
        )
        _publish(api, prompt_id)
        _, body = _call(api, "POST", f"/prompts/{prompt_id}/compile", body={"slots": {}})
        anchors = body["data"]["ir"]["entityAnchors"]
        assert [a["name"] for a in anchors] == ["hero"]
        assert anchors[0]["mediaUrl"] == "s3://b/hero.png"

    def test_redacted_slots_are_named_and_the_pii_is_gone(self, api):
        prompt_id = _create(
            api,
            draft=_draft_body(
                segments=[{"segmentId": "s1", "templateBody": "Contact: {{email}}"}],
                slots=[{"name": "email", "required": True, "piiPolicy": "redact"}],
            ),
        )
        _publish(api, prompt_id)
        _, body = _call(
            api,
            "POST",
            f"/prompts/{prompt_id}/compile",
            body={"slots": {"email": "someone@example.com"}},
        )
        assert body["data"]["redactedSlots"] == ["email"]
        assert "someone@example.com" not in json.dumps(body["data"]["ir"])

    def test_unresolved_guardrail_surfaces_in_awaiting_bindings(self, api):
        prompt_id = _create(
            api, draft=_draft_body(invocationContext={"guardrailRef": "$tenant_guardrail"})
        )
        _publish(api, prompt_id)
        _, body = _call(
            api, "POST", f"/prompts/{prompt_id}/compile", body={"slots": {"topic": "x"}}
        )
        awaiting = body["data"]["awaitingBindings"]
        assert [b["bindingType"] for b in awaiting] == ["guardrail"]


class TestCompileTenantGuard:
    """A tenant-less service call must be rejected, not silently defaulted."""

    @pytest.mark.parametrize("tenant", ["", "system"])
    def test_unresolved_tenant_is_401(self, api, tenant):
        api.ctx.tenant_id = tenant
        status, body = _call(api, "POST", "/prompts/p-1/compile", body={"slots": {}})
        assert status == 401
        assert body["error"]["code"] == "UNAUTHORIZED"

    def test_default_is_a_real_tenant_and_is_honoured(self, api):
        """The single-tenant deployment stores data under ``TENANT#default``."""
        api.ctx.tenant_id = "default"
        status, body = _call(api, "POST", "/prompts/p-1/compile", body={"slots": {}})
        assert status == 404
        assert body["error"]["code"] == "PROMPTS-001"


# ---------------------------------------------------------------------------
# Usage
# ---------------------------------------------------------------------------


class TestUsage:
    def test_empty_usage_returns_zeroes(self, api):
        prompt_id = _create(api)
        status, body = _call(api, "GET", f"/prompts/{prompt_id}/usage")
        assert status == 200
        assert body["data"]["period"] == "7d"
        assert body["data"]["summary"]["totalExecutions"] == 0

    def test_unknown_period_falls_back_to_7d(self, api):
        prompt_id = _create(api)
        _, body = _call(api, "GET", f"/prompts/{prompt_id}/usage", query={"period": "nonsense"})
        assert body["data"]["period"] == "7d"

    def test_usage_for_a_missing_prompt_is_404(self, api):
        status, body = _call(api, "GET", "/prompts/nope/usage")
        assert status == 404
        assert body["error"]["code"] == "PROMPTS-001"

    def test_rolled_up_usage_is_camelcase_but_keys_stay_verbatim(self, api, ddb_resource):
        from infra.executions_repository import ExecutionsRepository

        prompt_id = _create(api)
        repo = ExecutionsRepository("test-prompt-executions-table", dynamodb_resource=ddb_resource)
        from datetime import UTC, datetime

        today = datetime.now(UTC).date().isoformat()
        repo.apply_rollup(
            TEST_TENANT_ID,
            prompt_id,
            today,
            {
                "version": "1",
                "source": "pipeline_node",
                "success": 1,
                "prompt_tokens": 10,
                "completion_tokens": 5,
                "total_tokens": 15,
                "latency_ms": 200,
            },
        )
        _, body = _call(api, "GET", f"/prompts/{prompt_id}/usage")
        data = body["data"]
        assert data["summary"]["totalTokens"] == 15
        assert data["summary"]["avgLatencyMs"] == 200
        # Bucket *keys* are data (a version number, a source name); the fields
        # inside them are camelCase.
        assert data["byVersion"]["1"]["executions"] == 1
        assert data["bySource"]["pipeline_node"]["executions"] == 1
        assert data["dailyTrend"][0]["totalTokens"] == 15
        assert "total_tokens" not in json.dumps(data)

    def test_executions_list_is_paginated(self, api, ddb_resource):
        from infra.executions_repository import ExecutionsRepository

        prompt_id = _create(api)
        repo = ExecutionsRepository("test-prompt-executions-table", dynamodb_resource=ddb_resource)
        repo.put_execution(
            {
                "tenant_id": TEST_TENANT_ID,
                "prompt_id": prompt_id,
                "execution_id": "ex-1",
                "executed_at": "2026-01-01T00:00:00Z",
                "total_tokens": 12,
            }
        )
        status, body = _call(api, "GET", f"/prompts/{prompt_id}/executions")
        assert status == 200
        assert body["data"]["items"][0]["executionId"] == "ex-1"
        assert body["data"]["items"][0]["totalTokens"] == 12

    def test_an_execution_returns_the_prompt_as_sent_verbatim(self, api, ddb_resource):
        """The snapshot's own keys are the request: a snake_case field name stays one."""
        from infra.executions_repository import ExecutionsRepository

        prompt_id = _create(api)
        repo = ExecutionsRepository("test-prompt-executions-table", dynamodb_resource=ddb_resource)
        fields = {"story_type": {"type": "string"}, "headline": {"type": "string"}}
        repo.put_execution(
            {
                "tenant_id": TEST_TENANT_ID,
                "prompt_id": prompt_id,
                "execution_id": "ex-9",
                "executed_at": "2026-01-01T00:00:00Z",
                "latency_ms": 5,
                "compiled_prompt": {
                    "messages": [],
                    "segmentDefinitions": [{"name": "news_story", "fields": fields}],
                    "hash": "h",
                },
            }
        )
        _, one = _call(api, "GET", f"/prompts/{prompt_id}/executions/ex-9")
        assert one["data"]["latencyMs"] == 5
        sent = one["data"]["compiledPrompt"]["segmentDefinitions"][0]["fields"]
        assert list(sent) == ["story_type", "headline"]
        _, listed = _call(api, "GET", f"/prompts/{prompt_id}/executions")
        item = listed["data"]["items"][0]
        assert list(item["compiledPrompt"]["segmentDefinitions"][0]["fields"]) == [
            "story_type",
            "headline",
        ]


# ---------------------------------------------------------------------------
# Authorization
# ---------------------------------------------------------------------------


class TestAuthorization:
    def test_missing_permission_is_403(self, api):
        api.ctx.permissions = {"prompts:read"}
        status, body = _call(api, "POST", "/prompts", body={"name": "Nope"})
        assert status == 403
        assert body["error"]["code"] == "FORBIDDEN"

    def test_publish_needs_the_publish_permission(self, api):
        prompt_id = _create(api, draft=_draft_body())
        api.ctx.permissions = ALL_PERMISSIONS - {"prompts:publish"}
        status, _ = _call(api, "POST", f"/prompts/{prompt_id}/versions", body={})
        assert status == 403

    def test_archive_needs_the_delete_permission(self, api):
        prompt_id = _create(api)
        api.ctx.permissions = ALL_PERMISSIONS - {"prompts:delete"}
        status, _ = _call(api, "DELETE", f"/prompts/{prompt_id}")
        assert status == 403

    def test_admin_bypasses_the_check(self, api):
        api.ctx.permissions = set()
        api.ctx.is_admin = True
        status, _ = _call(api, "POST", "/prompts", body={"name": "Admin Prompt"})
        assert status == 201

    def test_no_claims_at_all_is_permissive(self, api):
        """The authorizer already gated the request; absent claims must not 403."""
        api.ctx.permissions = None
        status, _ = _call(api, "POST", "/prompts", body={"name": "No Claims"})
        assert status == 201

    def test_comma_separated_claims_are_parsed(self, api):
        api.ctx.permissions = "prompts:read,prompts:create"
        status, _ = _call(api, "POST", "/prompts", body={"name": "String Claims"})
        assert status == 201


class TestTenantIsolation:
    def test_another_tenant_cannot_see_the_prompt(self, api):
        prompt_id = _create(api, "Private")
        api.ctx.tenant_id = "t-other"
        status, body = _call(api, "GET", f"/prompts/{prompt_id}")
        assert status == 404
        assert body["error"]["code"] == "PROMPTS-001"

    def test_another_tenant_lists_nothing(self, api):
        _create(api, "Private")
        api.ctx.tenant_id = "t-other"
        _, body = _call(api, "GET", "/prompts")
        assert body["data"]["items"] == []

    def test_another_tenant_may_reuse_the_name(self, api):
        _create(api, "Shared Name")
        api.ctx.tenant_id = "t-other"
        status, _ = _call(api, "POST", "/prompts", body={"name": "Shared Name"})
        assert status == 201
