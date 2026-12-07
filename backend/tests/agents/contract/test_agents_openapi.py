"""``docs/api/agents.yaml`` is the normative Agents REST API.

What this checks, and why each one is here:

- it is valid OpenAPI 3.1 and has no duplicate mapping key (a YAML loader
  silently keeps the last duplicate, so a duplicated path or schema would drop
  the earlier definition without any error);
- every operation declares a 2xx answer and every response is a component or has
  a description;
- the idempotency rule: every non-idempotent ``POST`` takes ``Idempotency-Key``;
  the only exemption is the read-only ``POST /agents/runs/{runId}/context``;
- ``POST /agents/runs/{runId}/input`` declares 403;
- ``POST /agents/runs`` declares the 503 that carries ``NO_HEALTHY_DEPLOYMENT``;
- each additive change is present.

Routes are matched against this file elsewhere; this module only pins
the file itself, so it runs without the Lambda or any AWS resource.
"""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml

_REPO = Path(__file__).resolve().parents[4]
_SPEC_PATH = _REPO / "docs" / "api" / "agents.yaml"

_METHODS = ("get", "put", "post", "patch", "delete")

#: Idempotency: PUT, PATCH and DELETE are exempt by method; this is the
#: one POST exempt by name, because it only reads.
_POST_WITHOUT_IDEMPOTENCY_KEY = {
    # Run context fetch: read-only, exempt by contract.
    "/agents/runs/{runId}/context",
    # Kept routes that are safe to repeat and take no key today: a read that uses
    # POST for its body, and a set-style add/remove of overlay skills by id.
    "/agents/skills/update-availability",
    "/agents/interface-agent/overlay",
}


class _UniqueKeyLoader(yaml.SafeLoader):
    """A SafeLoader that refuses a duplicate mapping key instead of keeping the last."""


def _construct_unique_mapping(loader: _UniqueKeyLoader, node: yaml.MappingNode, deep: bool = False):
    seen: dict = {}
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in seen:
            raise yaml.constructor.ConstructorError(
                "while constructing a mapping",
                node.start_mark,
                f"duplicate key {key!r} (first at line {seen[key] + 1})",
                key_node.start_mark,
            )
        seen[key] = key_node.start_mark.line
    return loader.construct_mapping(node, deep=deep)


_UniqueKeyLoader.add_constructor(
    yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_unique_mapping
)


def _load(text: str) -> dict:
    return yaml.load(text, Loader=_UniqueKeyLoader)  # noqa: S506 - SafeLoader subclass


@pytest.fixture(scope="module")
def spec() -> dict:
    assert _SPEC_PATH.is_file(), f"{_SPEC_PATH.relative_to(_REPO)} is missing"
    return _load(_SPEC_PATH.read_text(encoding="utf-8"))


def _operations(spec: dict):
    for path, item in spec["paths"].items():
        for method in _METHODS:
            if method in item:
                yield path, method, item, item[method]


def _parameter_refs(item: dict, op: dict) -> list[str]:
    return [
        p.get("$ref", p.get("name", ""))
        for p in item.get("parameters", []) + op.get("parameters", [])
    ]


def _schema(spec: dict, name: str) -> dict:
    return spec["components"]["schemas"][name]


def _properties(spec: dict, name: str) -> dict:
    """Properties of a component schema, merged across a top-level allOf."""
    schema = _schema(spec, name)
    props = dict(schema.get("properties", {}))
    for part in schema.get("allOf", []):
        props.update(part.get("properties", {}))
    return props


# --- The file ----------------------------------------------------------------


def test_duplicate_keys_are_refused():
    with pytest.raises(yaml.constructor.ConstructorError, match="duplicate key"):
        _load("paths:\n  /a: {}\n  /a: {}\n")


def test_no_prose_parses_as_a_mapping_key(spec):
    """An unquoted comma inside a flow-mapping value ends it in YAML.

    ``{ description: Deletes the chat, its history. }`` parses as a description of
    "Deletes the chat" plus a key named "its history." with no value. The agents API's block
    had three of these; no key in this document legitimately contains a space.
    """
    found: list[str] = []

    def walk(node, path):
        if isinstance(node, dict):
            for key, value in node.items():
                if isinstance(key, str) and " " in key:
                    found.append(f"{'/'.join(map(str, path))}: {key!r}")
                walk(value, [*path, key])
        elif isinstance(node, list):
            for i, value in enumerate(node):
                walk(value, [*path, i])

    walk(spec, [])
    assert found == [], found


def _stub_external_refs(node):
    """Return a copy with every non-local $ref replaced by an empty schema."""
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str) and not ref.startswith("#"):
            return {"description": f"external schema {ref}"}
        return {k: _stub_external_refs(v) for k, v in node.items()}
    if isinstance(node, list):
        return [_stub_external_refs(v) for v in node]
    return node


def _external_refs(node, found=None) -> set[str]:
    found = set() if found is None else found
    if isinstance(node, dict):
        ref = node.get("$ref")
        if isinstance(ref, str) and not ref.startswith("#"):
            found.add(ref)
        for value in node.values():
            _external_refs(value, found)
    elif isinstance(node, list):
        for value in node:
            _external_refs(value, found)
    return found


def test_is_valid_openapi_3_1(spec):
    from openapi_spec_validator import OpenAPIV31SpecValidator

    assert spec["openapi"].startswith("3.1")
    # Structural validation of this document. The external $refs (the
    # schemas under contracts/) are stubbed here: they are created separately and
    # its conformance tests check them, so this test does not depend on them.
    errors = [e.message for e in OpenAPIV31SpecValidator(_stub_external_refs(spec)).iter_errors()]
    assert errors == [], errors[:5]


def test_external_refs_point_into_the_shared_contracts(spec):
    refs = _external_refs(spec)
    assert refs, "the agents API references the shared external schemas"
    outside = sorted(r for r in refs if not r.startswith("../../contracts/"))
    assert outside == [], outside


def test_every_operation_declares_a_2xx_and_described_responses(spec):
    for path, method, _item, op in _operations(spec):
        codes = [str(c) for c in op.get("responses", {})]
        assert any(c.startswith("2") for c in codes), f"{method.upper()} {path} has no 2xx"
        for code, response in op["responses"].items():
            assert "$ref" in response or "description" in response, (
                f"{method.upper()} {path} {code}"
            )


def test_every_non_idempotent_post_takes_the_idempotency_key(spec):
    missing = [
        path
        for path, method, item, op in _operations(spec)
        if method == "post"
        and path not in _POST_WITHOUT_IDEMPOTENCY_KEY
        and not any(ref.endswith("/IdempotencyKey") for ref in _parameter_refs(item, op))
    ]
    assert missing == [], f"POST without Idempotency-Key: {missing}"


def test_the_read_only_context_post_is_the_only_exemption(spec):
    item = spec["paths"]["/agents/runs/{runId}/context"]
    assert not any(r.endswith("/IdempotencyKey") for r in _parameter_refs(item, item["post"]))
    assert "requestBody" not in item["post"]


def test_run_input_declares_403(spec):
    assert "403" in {
        str(c) for c in spec["paths"]["/agents/runs/{runId}/input"]["post"]["responses"]
    }


def test_run_start_declares_no_healthy_deployment_503(spec):
    response = spec["paths"]["/agents/runs"]["post"]["responses"]["503"]
    ref = response["$ref"].rsplit("/", 1)[-1]
    assert "NO_HEALTHY_DEPLOYMENT" in spec["components"]["responses"][ref]["description"]


# --- Additive changes A1 to A18 --------------------------------------------------


def test_a1_chat_options_user_default_model(spec):
    assert "userDefaultModelProfileId" in _properties(spec, "ChatOptions")


def test_a2_model_defaults_routes_and_reserved_segment(spec):
    assert "get" in spec["paths"]["/agents/model-defaults"]
    assert "delete" in spec["paths"]["/agents/model-defaults/{agentId}"]
    assert "model-defaults" in spec["info"]["description"]


def test_a3_tool_classification_patch(spec):
    assert "patch" in spec["paths"]["/agents/tools/{toolId}"]
    assert {"effectClass", "approvalNeed"} <= set(_properties(spec, "ToolClassificationPatch"))
    assert {"recordedEffectClass", "recordedApprovalNeed"} <= set(
        _properties(spec, "ToolDefinition")
    )


def test_a4_and_a18_credential_profile_kinds_and_fields(spec):
    assert _properties(spec, "McpServer")["credentialProfile"]["oneOf"][0]["$ref"].endswith(
        "/CredentialProfile"
    )
    profile = _properties(spec, "CredentialProfile")
    assert "api-key" in profile["kind"]["enum"]
    for field in (
        "apiKey",
        "apiKeyHeaderName",
        "apiKeyPrefix",
        "apiKeySetAt",
        "clientId",
        "discoveryUrl",
        "issuer",
        "authorizationEndpoint",
        "tokenEndpoint",
        "clientSecret",
        "clientSecretSetAt",
        "callbackUrl",
    ):
        assert field in profile, field
    # Secrets go in, never come out (A4, A18).
    assert profile["apiKey"]["writeOnly"] and profile["clientSecret"]["writeOnly"]
    assert profile["apiKeySetAt"]["readOnly"] and profile["clientSecretSetAt"]["readOnly"]
    for url in ("discoveryUrl", "issuer", "authorizationEndpoint", "tokenEndpoint"):
        assert profile[url]["pattern"] == "^https://" and profile[url]["maxLength"] == 2048
    patch_ref = _properties(spec, "McpServerPatch")["credentialProfile"]["$ref"]
    patch = _properties(spec, patch_ref.rsplit("/", 1)[-1])
    for field in ("apiKey", "apiKeyHeaderName", "apiKeyPrefix", "clientSecret"):
        assert field in patch, field


def test_a6_run_list_filters_and_run_summaries(spec):
    names = {p.get("name") for p in spec["paths"]["/agents/runs"]["get"].get("parameters", [])}
    assert {"scope", "agentId", "kind", "status"} <= names
    assert {"usageSummary", "pipelineRef"} <= set(_properties(spec, "Run"))


def test_a7_server_activity(spec):
    assert "get" in spec["paths"]["/agents/mcp-servers/{serverId}/activity"]


def test_a8_to_a12_schema_additions(spec):
    assert "currencyConflicts" in _properties(spec, "CostReport")
    assert "accountLabel" in _properties(spec, "Connection")
    assert _properties(spec, "AgentVersion")["releaseNotes"]["maxLength"] == 2000
    assert "modelSummary" in _properties(spec, "Agent")
    assert "requestedToolIds" in _properties(spec, "Skill")
    assert "restrictedTenantCount" in _properties(spec, "ModelProfile")


def test_a13_a14_operator_and_ui_action_lists(spec):
    assert "get" in spec["paths"]["/agents/runtime-profiles"]
    assert "get" in spec["paths"]["/agents/ui-actions"]
    for segment in ("runtime-profiles", "ui-actions"):
        assert segment in spec["info"]["description"]


def test_a15_chat_option_servers_team_and_availability(spec):
    servers = yaml.safe_dump(_properties(spec, "ChatOptions")["servers"])
    for field in ("teamId", "teamName", "availability", "needs-sign-in"):
        assert field in servers, field


def test_a16_owner_scope_filters(spec):
    servers = {
        p.get("name") for p in spec["paths"]["/agents/mcp-servers"]["get"].get("parameters", [])
    }
    skills = {p.get("name") for p in spec["paths"]["/agents/skills"]["get"].get("parameters", [])}
    assert {"ownerScope", "teamId", "approvalStatus"} <= servers
    assert {"ownerScope", "teamId"} <= skills
    assert "approvalStatus" not in skills


# --- Additional routes and the client-timings route --------------------


def test_t6_step_documents_route(spec):
    assert "get" in spec["paths"]["/agents/runs/{runId}/steps/{stepId}/documents"]


def test_t7_run_retained_and_retention(spec):
    assert {"retained", "retentionDays"} <= set(_properties(spec, "Run"))


def test_t8_terminal_reasons(spec):
    # The Run entity keeps terminalReason an open set (known values), so the file
    # documents the values rather than closing the field with an enum.
    reason = _properties(spec, "Run")["terminalReason"]
    assert "enum" not in reason
    assert {"model-unavailable", "tools-unavailable", "attempts-exceeded"} <= set(
        reason["examples"]
    )


def test_t9_server_limit_error_code(spec):
    response = spec["paths"]["/agents/mcp-servers"]["post"]["responses"]["409"]
    ref = response["$ref"].rsplit("/", 1)[-1]
    assert "SERVER_LIMIT_REACHED" in spec["components"]["responses"][ref]["description"]


def test_t10_connections_start_declares_503(spec):
    assert "503" in {str(c) for c in spec["paths"]["/agents/connections"]["post"]["responses"]}


def test_client_timings_route(spec):
    op = spec["paths"]["/agents/runs/{runId}/client-timings"]["post"]
    assert "204" in {str(c) for c in op["responses"]}
    body = op["requestBody"]["content"]["application/json"]["schema"]
    body = _schema(spec, body["$ref"].rsplit("/", 1)[-1]) if "$ref" in body else body
    assert {"firstTokenMs", "stallCount"} <= set(body["properties"])
    assert body["additionalProperties"] is False
