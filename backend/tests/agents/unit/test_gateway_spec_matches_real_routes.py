"""Every tool in the agent's Gateway spec must name a route the API actually serves.

The spec at ``extensions/agents/interface-agent/gateway/medialake-openapi.json`` IS the
agent's tool list: AgentCore Gateway turns each operation into an MCP tool, and the agent
calls whatever method and path the operation declares. Nothing at deploy time checks that
against the backend, so a route that moves leaves a tool pointing at nothing — and the
failure surfaces only as an agent telling a user the feature is "unavailable due to a
service error".

That is not hypothetical. A spec operation authored as ``GET /search`` stayed unchanged
when search became a profile-resolved ``POST /search``, so the agent could search
entities and not assets. API Gateway answers an undefined method on a
defined resource with ``403 Access denied``, which reads as an auth problem and sent the
diagnosis in the wrong direction.

This gate closes that. It parses the route decorators out of the backend — the same
strings Powertools resolves at runtime — and asserts each spec operation matches one. It
also checks that every body property ``search_assets`` advertises is one the route reads:
the same class of drift one level down, and the one that shipped next (a ``filters`` shape
the route ignored, answering 200 with unfiltered results).

Why decorator text and not an import: each domain puts its own ``backend/src/{domain}`` on
``sys.path`` and their top-level packages (``domain``, ``infra``, ...) shadow each other,
so importing several domains' route modules in one process is exactly the thing
``conftest`` refuses to do. The decorators are unambiguous as text.

Not every service is Python. The models service is TypeScript and declares its routes as a
``route('POST', '/invoke', handler)`` table in ``api/router.ts`` rather than with
Powertools decorators, so a Python-only scan cannot see them — and reported every
models-service tool in the spec as pointing at nothing. Both shapes are parsed below, or
this gate fails the spec for routes that demonstrably exist and teaches the reader to
ignore it.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[4]
_SPEC = _REPO / "extensions/agents/interface-agent/gateway/medialake-openapi.json"
_BACKEND_SRC = _REPO / "backend/src"

#: ``@app.get("/entities")`` / ``@app.post('/search')``, indented or not (some are nested
#: inside a registrar function, e.g. pipelines' auth wrapper). Collections declares its item
#: routes on a ``Router`` (``@router.post("/collections/<id>/items")``), which the handler
#: includes, so both spellings are routes.
_ROUTE = re.compile(
    r"@(?:app|router)\.(get|post|put|patch|delete)\(\s*[\"']([^\"']+)[\"']",
    re.MULTILINE,
)

#: A TypeScript service's route table entry: ``route('GET', '/jobs/{jobId}', getJob)``.
#: These paths are RELATIVE to the service's API Gateway resource root, which the router
#: strips before matching (see ``PATH_PREFIX`` in models' ``router.ts``), so the service
#: directory name is prepended to get the path the spec addresses.
_TS_ROUTE = re.compile(
    r"\broute\(\s*[\"'](GET|POST|PUT|PATCH|DELETE)[\"']\s*,\s*[\"']([^\"']+)[\"']",
    re.MULTILINE,
)

#: A path parameter's NAME is the author's business and differs between the spec and the
#: route ({asset_id} vs {assetId} vs {id}); what has to match is the shape. The two sides
#: also use different SYNTAX — OpenAPI writes ``{asset_id}``, Powertools writes
#: ``<asset_id>`` — so both are collapsed to one placeholder and the comparison is about
#: structure, not spelling.
_PARAM = re.compile(r"\{[^}]+\}|<[^>]+>")


def _normalize(path: str) -> str:
    return _PARAM.sub("{}", path.rstrip("/") or "/")


def _real_routes() -> set[tuple[str, str]]:
    """Every ``(METHOD, normalized path)`` the backend declares, Python and TypeScript."""
    found: set[tuple[str, str]] = set()
    for source in _BACKEND_SRC.rglob("*.py"):
        for method, path in _ROUTE.findall(source.read_text(encoding="utf-8")):
            found.add((method.upper(), _normalize(path)))
    found |= _typescript_routes()
    return found


def _typescript_routes() -> set[tuple[str, str]]:
    """Routes declared by TypeScript services' ``api/router.ts`` route tables.

    The service mounts at its own API Gateway resource root and strips that prefix before
    matching, so a table entry of ``'/invoke'`` under ``backend/src/models`` is served as
    ``/models/invoke`` — which is what the spec, and the agent, address.
    """
    found: set[tuple[str, str]] = set()
    for router in _BACKEND_SRC.glob("*/api/router.ts"):
        service = router.parents[1].name
        for method, path in _TS_ROUTE.findall(router.read_text(encoding="utf-8")):
            found.add((method.upper(), _normalize(f"/{service}{path}")))
    return found


def _spec_operations() -> list[tuple[str, str, str]]:
    """Every ``(METHOD, normalized path, operationId)`` the spec exposes as a tool."""
    doc = json.loads(_SPEC.read_text(encoding="utf-8"))
    ops: list[tuple[str, str, str]] = []
    for path, methods in doc["paths"].items():
        for method, operation in methods.items():
            if isinstance(operation, dict) and operation.get("operationId"):
                ops.append((method.upper(), _normalize(path), operation["operationId"]))
    return ops


def test_the_spec_declares_tools_at_all() -> None:
    """Guard the parse: an empty spec would make every assertion below vacuous."""
    assert len(_spec_operations()) >= 10


def test_the_route_scan_finds_routes_at_all() -> None:
    """Guard the other side: a regex that matched nothing would pass everything."""
    routes = _real_routes()
    assert len(routes) > 50
    # Spot-check one of each shape so a change to the decorator style or the parameter
    # syntax is caught here rather than as a mass failure below.
    assert ("GET", "/entities") in routes
    assert ("POST", "/search") in routes
    assert ("GET", "/assets/{}") in routes


def test_the_typescript_route_scan_finds_routes_at_all() -> None:
    """Guard the TypeScript half specifically.

    Without its own assertion, a rename of ``route(...)`` or a move of ``router.ts`` would
    silently empty this set and resurface as "no backend route matches" on every
    models-service tool — a failure that reads as a broken spec and sends the reader to fix
    the wrong file. That is exactly what a Python-only scan already did once.
    """
    routes = _typescript_routes()
    assert len(routes) > 20
    assert ("POST", "/models/invoke") in routes
    assert ("GET", "/models/jobs/{}") in routes


@pytest.mark.parametrize(
    ("method", "path", "operation_id"),
    _spec_operations(),
    ids=lambda v: v if isinstance(v, str) else str(v),
)
def test_every_gateway_tool_names_a_real_route(method: str, path: str, operation_id: str) -> None:
    routes = _real_routes()
    if (method, path) in routes:
        return

    # A path that exists under a DIFFERENT method is the interesting failure, and the one
    # that actually shipped — so name it, because "no such route" would send the reader
    # looking for a missing handler instead of a wrong verb.
    others = sorted(m for m, p in routes if p == path)
    if others:
        pytest.fail(
            f"gateway tool {operation_id!r} declares {method} {path}, but the API serves "
            f"that path as {', '.join(others)}. The agent will call {method} and get "
            "403 Access denied from API Gateway, which it reports to the user as a "
            "service error. Fix the spec's method (and its requestBody/parameters — a "
            "GET's query params are not a POST's body)."
        )
    pytest.fail(
        f"gateway tool {operation_id!r} declares {method} {path}, which no backend route "
        "matches. Either the route moved and the spec must follow, or the tool should be "
        "removed from the agent's surface."
    )


#: ``body.get("q")`` / ``body.get('filters')`` — how the search route reads its body — and
#: ``read_list_param(body, query_params, "types")``, how it reads the list parameters that may
#: also arrive in the query string (``types``, ``fields``). Both are real reads; recognising
#: only the first made advertising ``types`` look like an unread promise.
_BODY_READ = re.compile(
    r"""body\.get\(\s*["']([^"']+)["']|read_list_param\(\s*body\s*,[^,]+,\s*["']([^"']+)["']"""
)


def test_search_assets_body_properties_are_all_read_by_the_route() -> None:
    """A body property the route never reads is a promise the agent cannot cash.

    Method and path matching (above) does not cover this: ``search_assets`` advertised a
    ``filters`` shape ``POST /search`` did not read, and the request answered **200 with
    unfiltered results** — no 400 and no degradation, so the agent described a filtered
    answer over an unfiltered set. Nothing at runtime surfaces that.

    This gate is the top-level half and is deliberately narrow: it covers ``search_assets``
    only, because the search route reads its body through ``body.get(...)`` and can be
    checked as text, whereas the Pydantic-validated routes declare their fields on a model
    and a generic scan would report false failures against them.

    The NESTED half — that the spec's ``filters`` sub-shape is one the route actually
    compiles — is asserted behaviourally against the normalizer in
    ``backend/tests/search/api/routes/test_content_search_filter_shapes.py``, which can
    import it.
    """
    doc = json.loads(_SPEC.read_text(encoding="utf-8"))
    schema = doc["paths"]["/search"]["post"]["requestBody"]["content"]["application/json"]["schema"]
    advertised = set(schema["properties"])
    assert advertised, "guard the parse: no properties would make this vacuous"

    source = (_BACKEND_SRC / "search/api/routes/content_search.py").read_text(encoding="utf-8")
    read = {name for pair in _BODY_READ.findall(source) for name in pair if name}
    assert read, "guard the other side: a regex matching nothing would pass everything"

    unread = sorted(advertised - read)
    assert not unread, (
        f"the Gateway spec advertises {unread} on POST /search but the route never reads "
        "them. The agent will send them, the request will succeed, and the parameter will "
        "be silently ignored — either wire it up or remove it from the spec."
    )


def test_search_assets_tells_the_model_to_ask_for_a_small_page() -> None:
    """The tool DESCRIPTION is what the model reads when it decides `pageSize`.

    The service default is 24, sized for a human scrolling a grid. An agent reading 24 hits per
    call spends roughly five times the tokens it needs, and the seeded system prompt alone is not
    enough — a model weighs the parameter's own description when filling it in. Both say it, so
    both are pinned; the prompt half is asserted in
    `infra/tests/test_seed_bundle_content.py`.
    """
    doc = json.loads(_SPEC.read_text(encoding="utf-8"))
    op = doc["paths"]["/search"]["post"]
    page_size = op["requestBody"]["content"]["application/json"]["schema"]["properties"][
        "pageSize"
    ]["description"]
    assert "5" in page_size, page_size
    # And the operation description carries the call ceiling, so a model that skims the
    # parameter list still sees it.
    assert "three searches" in op["description"], op["description"]


# --- shape rules the MCP clients enforce -----------------------------------------------


def _operations():
    import json as _json
    import pathlib

    spec = _json.loads(
        (
            pathlib.Path(__file__).resolve().parents[4]
            / "extensions/agents/interface-agent/gateway/medialake-openapi.json"
        ).read_text()
    )
    return {
        op["operationId"]: op
        for ops in spec["paths"].values()
        for op in ops.values()
        if isinstance(op, dict) and "operationId" in op
    }


def _walk(node):
    """Every schema object under ``node``.

    A ``properties`` map is not itself a schema: its keys are field names, so a field
    called ``required`` or ``type`` (a prompt slot has both) must not read as a
    keyword. Its values are walked as schemas.
    """
    if isinstance(node, dict):
        yield node
        for k, v in node.items():
            if k == "properties" and isinstance(v, dict):
                for prop in v.values():
                    yield from _walk(prop)
            else:
                yield from _walk(v)
    elif isinstance(node, list):
        for v in node:
            yield from _walk(v)


def test_the_draft3_check_still_catches_a_required_boolean():
    schema = {"type": "object", "properties": {"x": {"type": "string", "required": True}}}
    assert any(isinstance(n.get("required"), bool) and "type" in n for n in _walk(schema))
    # A FIELD named required (a prompt slot's) is not the keyword.
    slot = {"type": "object", "properties": {"required": {"type": "boolean"}}}
    assert not any(isinstance(n.get("required"), bool) for n in _walk(slot))


def test_no_draft3_required_booleans():
    """Amazon Quick validates each tool's inputSchema as JSON Schema Draft 7+ and refuses
    the Draft 3 form (``"required": true`` inside a property)."""
    bad = []
    for oid, op in _operations().items():
        for node in _walk(op.get("requestBody", {})):
            if isinstance(node.get("required"), bool) and "type" in node and node is not op:
                bad.append(oid)
    assert not bad, bad


def test_tool_descriptions_fit_tool_search():
    """Claude Code's tool search reads at most 4,096 characters of a description."""
    too_long = {
        oid: len(op.get("description", ""))
        for oid, op in _operations().items()
        if len(op.get("description", "")) > 4096
    }
    assert not too_long, too_long


def test_tool_names_fit_client_limits():
    """``mcp__plugin_media-lake_media-lake__medialake-api___<op>`` must stay under 128 chars."""
    prefix = "mcp__plugin_media-lake_media-lake__medialake-api___"
    assert all(len(prefix + oid) <= 128 for oid in _operations())


def _external_operations() -> list[str]:
    import importlib.util
    import json as _json
    import pathlib

    root = pathlib.Path(__file__).resolve().parents[4]
    spec = (root / "extensions/agents/interface-agent/gateway/medialake-openapi.json").read_text()
    src = (root / "infra/constructs/domain/agents_service.py").read_text()
    start = src.index("def external_spec_text(")
    end = src.index("\n\n\n", start)
    scope: dict = {}
    exec(src[start:end], scope)  # noqa: S102 — the construct's own pure function
    doc = _json.loads(scope["external_spec_text"](spec))
    del importlib, root
    return [
        op["operationId"]
        for p in doc["paths"].values()
        for op in p.values()
        if isinstance(op, dict) and "operationId" in op
    ]


def test_plugin_skills_name_tools_that_exist():
    """Every tool a plugin skill tells Claude to call must be an operation in the spec.

    The skills spell the name the way Claude sees it inside the plugin
    (``mcp__plugin_media-lake_media-lake__medialake-api___<operationId>``); a renamed
    operation would otherwise leave a skill pointing at nothing, and the failure would
    surface only as Claude saying the tool is unavailable.
    """
    import pathlib
    import re

    root = pathlib.Path(__file__).resolve().parents[4]
    skills = sorted((root / "extensions/claude-plugin/media-lake/skills").glob("*/SKILL.md"))
    assert len(skills) == 7, [s.parent.name for s in skills]
    # The plugin connects to the external gateway: its operations are
    # the Media Lake spec with the three agent-run tools.
    ops = set(_external_operations())
    pattern = re.compile(r"mcp__plugin_media-lake_media-lake__medialake-api___([A-Za-z0-9_]+)")
    for skill in skills:
        named = set(pattern.findall(skill.read_text()))
        assert named, f"{skill.parent.name} names no tool"
        assert named <= ops, (skill.parent.name, named - ops)


def test_plugin_template_contains_only_the_url_placeholder():
    import json as _json
    import pathlib

    root = pathlib.Path(__file__).resolve().parents[4] / "extensions/claude-plugin/media-lake"
    tmpl = _json.loads((root / ".mcp.json.tmpl").read_text())
    assert tmpl == {"mcpServers": {"media-lake": {"type": "http", "url": "__MCP_URL__"}}}
    manifest = _json.loads((root / ".claude-plugin/plugin.json").read_text())
    assert manifest["name"] == "media-lake" and manifest["version"]


def test_schema_types_are_openapi_3_0_strings():
    """The Gateway parses the spec as OpenAPI 3.0.x: ``type`` is one string and nullability
    is ``nullable: true``. The 3.1 list form (``["string", "null"]``) fails the target
    update at deploy time, after synth has passed."""
    import json as _json
    import pathlib

    spec = _json.loads(
        (
            pathlib.Path(__file__).resolve().parents[4]
            / "extensions/agents/interface-agent/gateway/medialake-openapi.json"
        ).read_text()
    )
    assert spec["openapi"].startswith("3.0.")
    bad = [
        node
        for node in _walk(spec["paths"])
        if "type" in node and not isinstance(node["type"], str)
    ]
    assert not bad, bad[:3]


def test_plugin_manifests_and_skills_are_well_formed():
    """What ``claude plugin validate`` checks, in Python, so CI runs it without the CLI:
    the marketplace names a plugin whose source directory exists and carries a manifest
    with a name and a semantic version; every skill has YAML frontmatter with ``name``
    matching its directory and a non-empty ``description``."""
    import json as _json
    import pathlib
    import re

    root = pathlib.Path(__file__).resolve().parents[4] / "extensions/claude-plugin"
    market = _json.loads((root / ".claude-plugin/marketplace.json").read_text())
    assert market["name"] == "media-lake-local" and len(market["plugins"]) == 1
    entry = market["plugins"][0]
    plugin_dir = (root / entry["source"]).resolve()
    assert plugin_dir.is_dir(), entry["source"]
    manifest = _json.loads((plugin_dir / ".claude-plugin/plugin.json").read_text())
    assert manifest["name"] == entry["name"] == "media-lake"
    assert re.fullmatch(r"\d+\.\d+\.\d+", manifest["version"]), manifest["version"]
    assert (plugin_dir / "LICENSE").is_file() and (plugin_dir / "README.md").is_file()
    for skill in sorted((plugin_dir / "skills").glob("*/SKILL.md")):
        text = skill.read_text()
        m = re.match(r"---\n(.*?)\n---\n", text, re.S)
        assert m, f"{skill.parent.name}: no frontmatter"
        fields = dict(line.split(":", 1) for line in m.group(1).splitlines() if ":" in line)
        assert fields["name"].strip() == skill.parent.name
        assert len(fields["description"].strip()) > 40, skill.parent.name


# --- the Collections tools (collections redesign, T4.1) -----------------------------------


_COLLECTION_TOOLS = {
    "list_collections": ("get", "/collections"),
    "create_collection": ("post", "/collections"),
    "get_collection": ("get", "/collections/{collection_id}"),
    "list_collection_items": ("get", "/collections/{collection_id}/items"),
    "add_to_collection": ("post", "/collections/{collection_id}/items"),
    "remove_from_collection": ("post", "/collections/{collection_id}/items/remove"),
    "search_collection": ("post", "/search/collections/{collection_id}"),
}


def _collection_tool_paths() -> dict[str, tuple[str, str]]:
    doc = json.loads(_SPEC.read_text(encoding="utf-8"))
    return {
        op["operationId"]: (method, path)
        for path, methods in doc["paths"].items()
        for method, op in methods.items()
        if isinstance(op, dict) and op.get("operationId") in _COLLECTION_TOOLS
    }


def test_the_collection_tools_call_the_redesigned_routes() -> None:
    assert _collection_tool_paths() == _COLLECTION_TOOLS


def test_the_agent_cannot_reach_sharing_rules_or_types() -> None:
    """Assistants keep to the six tools and search; grants, rules, types and moves stay in the app."""
    doc = json.loads(_SPEC.read_text(encoding="utf-8"))
    collection_paths = [
        path for path in doc["paths"] if path.startswith(("/collections", "/collection-types"))
    ]
    assert sorted(collection_paths) == sorted(
        path
        for path in {p for _, p in _COLLECTION_TOOLS.values()}
        if path.startswith("/collections")
    )
    for path in collection_paths:
        assert not any(
            part in path for part in ("grants", "rules", "inheritance", "owner", "members", "types")
        ), path


def test_the_collection_write_tools_match_the_routes_request_models() -> None:
    """The bodies the spec advertises are the ones the item routes parse (and their limits)."""
    ops = _operations()
    add = ops["add_to_collection"]["requestBody"]["content"]["application/json"]["schema"]
    assert add["required"] == ["items"]
    assert add["properties"]["items"]["maxItems"] == 250
    remove = ops["remove_from_collection"]["requestBody"]["content"]["application/json"]["schema"]
    assert remove["required"] == ["refKeys"]
    assert remove["properties"]["refKeys"]["maxItems"] == 250
    source = (_BACKEND_SRC / "collections/api/routes/manage_items.py").read_text(encoding="utf-8")
    assert "items: list[Any]" in source and "ref_keys: list[Any]" in source


def test_search_collection_takes_its_collection_from_the_path() -> None:
    op = _operations()["search_collection"]
    props = op["requestBody"]["content"]["application/json"]["schema"]["properties"]
    assert "collectionId" not in json.dumps(props)
    assert {"q", "types", "filters", "pageSize", "cursor"} <= set(props)
    assert op["x-medialake-tool"]["readOnly"] is True
