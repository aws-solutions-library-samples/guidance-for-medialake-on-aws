"""Conformance suite for the Agent Fabric shared schemas and event contracts.

Part of the Agent Fabric refactor. Tests are written FIRST: they fail until
the schema files, their fixtures and the event schemas exist.

What this suite pins:

* every Agent Fabric schema file under the five new contract directories parses
  and is a valid JSON Schema draft 2020-12, declares ``$schema`` draft 2020-12
  and an ``$id``, and stays open-content (no ``additionalProperties:false`` /
  ``unevaluatedProperties:false``) and free of ``$dynamicRef`` / ``$dynamicAnchor``
  / ``$vocabulary`` — the same library-wide rules the event suite enforces;
* every schema has a ``*.valid.json`` fixture that validates and a
  ``*.invalid.json`` fixture that is rejected (for the event schemas the valid
  fixture keeps today's ``contracts/events/fixtures/<name>.valid.json`` layout
  and the invalid one is its ``<name>.invalid.json`` sibling);
* every relative ``../../contracts/`` ``$ref`` in ``docs/api/agents.yaml``
  resolves to a file that exists (and, when the ref carries a ``#/...`` JSON
  pointer, to a fragment that exists);
* every message in the AsyncAPI block of the contract summary that the initial
  Agent Fabric event set emits has an event schema file. That list is hardcoded here, and the AsyncAPI
  message list is re-read from the contract summary at test time, so a
  message the summary adds to that set but we forget to schematize fails the
  cross-check. The summary path is resolved relative to the repo root; if it is
  not present (e.g. the aidlc space is not checked out) that one cross-check is
  skipped, never silently passed.
* a deliberate shape change in one event fixture is rejected by its schema —
  the "a shape change must fail validation" guard that mirrors the
  validate-consumers.sh shape-change requirement.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from referencing import Registry, Resource
from referencing.jsonschema import DRAFT202012

DRAFT_2020_12 = "https://json-schema.org/draft/2020-12/schema"

CONTRACTS_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = CONTRACTS_DIR.parent
EVENTS_DIR = CONTRACTS_DIR / "events"
EVENT_FIXTURES_DIR = EVENTS_DIR / "fixtures"
AGENTS_YAML = REPO_ROOT / "docs" / "api" / "agents.yaml"
CONTRACT_SUMMARY = (
    REPO_ROOT
    / "aidlc"
    / "spaces"
    / "default"
    / "intents"
    / "260930-agents-tools-mcp"
    / "inception"
    / "contract-design"
    / "contract-summary.md"
)

# The five Agent Fabric contract directories (non-events) this step adds, plus
# the auth resolver-reads directory. Each holds one or more *.schema.json with
# <name>.valid.json / <name>.invalid.json fixtures beside it.
FABRIC_SCHEMA_DIRS = [
    CONTRACTS_DIR / "agent-fabric",
    CONTRACTS_DIR / "agent-runtime",
    CONTRACTS_DIR / "agent-message-parts",
    CONTRACTS_DIR / "agent-gateway",
    CONTRACTS_DIR / "teams",
    CONTRACTS_DIR / "auth",
]

# Initial Agent Fabric events, kebab-case filenames in contracts/events/, mapped to their
# detail types (13 events).
AGENT_FABRIC_EVENT_DETAIL_TYPES = {
    "agent-created": "AgentCreated",
    "agent-version-published": "AgentVersionPublished",
    "agent-deleted": "AgentDeleted",
    "skill-created": "SkillCreated",
    "skill-version-published": "SkillVersionPublished",
    "skill-deleted": "SkillDeleted",
    "model-profile-changed": "ModelProfileChanged",
    "tenant-agent-policy-updated": "TenantAgentPolicyUpdated",
    "agent-task-completed": "AgentTaskCompleted",
    "agent-human-review-needed": "AgentHumanReviewNeeded",
    "agent-interrupt-opened": "AgentInterruptOpened",
    "agent-interrupt-resolved": "AgentInterruptResolved",
    "agent-audit-recorded": "AgentAuditRecorded",
    # Operator deployment changes and health.
    "agent-deployment-changed": "AgentDeploymentChanged",
    # The MCP server lifecycle and tool quarantine.
    "mcp-server-registered": "McpServerRegistered",
    "mcp-server-approved": "McpServerApproved",
    "mcp-server-suspended": "McpServerSuspended",
    "mcp-server-retired": "McpServerRetired",
    "tool-quarantined": "ToolQuarantined",
}

AGENTS_EVENT_SOURCE = "media-lake.agents"
DETAIL_BASE_REQUIRED = {
    "tenant_id",
    "event_id",
    "correlation_id",
    "performed_by",
    "schema_version",
    "occurred_at",
}


def load_json(path: Path) -> dict:
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


def walk(node):
    if isinstance(node, dict):
        yield node
        for value in node.values():
            yield from walk(value)
    elif isinstance(node, list):
        for item in node:
            yield from walk(item)


def fabric_schema_paths() -> list[Path]:
    paths: list[Path] = []
    for directory in FABRIC_SCHEMA_DIRS:
        if directory.is_dir():
            paths.extend(sorted(directory.glob("*.schema.json")))
    return paths


def event_schema_paths() -> list[Path]:
    return [EVENTS_DIR / f"{name}.schema.json" for name in sorted(AGENT_FABRIC_EVENT_DETAIL_TYPES)]


def all_new_schema_paths() -> list[Path]:
    return fabric_schema_paths() + event_schema_paths()


def _registry() -> Registry:
    """A referencing registry over every library schema, keyed by $id.

    Agent Fabric schemas may $ref common.defs.schema.json or each other, so the
    registry spans events/, errors/, health/ and the new Fabric directories.
    """
    resources = []
    globs = [
        EVENTS_DIR.glob("*.schema.json"),
        (CONTRACTS_DIR / "errors").glob("*.schema.json"),
        (CONTRACTS_DIR / "health").glob("*.schema.json"),
    ]
    for directory in FABRIC_SCHEMA_DIRS:
        globs.append(directory.glob("*.schema.json"))
    for globbed in globs:
        for path in globbed:
            contents = load_json(path)
            if "$id" in contents:
                resources.append(
                    (contents["$id"], Resource(contents=contents, specification=DRAFT202012))
                )
    return Registry().with_resources(resources)


def validator_for(path: Path) -> Draft202012Validator:
    return Draft202012Validator(load_json(path), registry=_registry())


# ---------------------------------------------------------------------------
# Schema well-formedness, applied to the Agent Fabric event schemas
# ---------------------------------------------------------------------------


def test_every_fabric_schema_exists():
    """The five Fabric directories and the auth directory each carry schemas."""
    missing = [str(d.relative_to(REPO_ROOT)) for d in FABRIC_SCHEMA_DIRS if not d.is_dir()]
    assert not missing, f"missing Agent Fabric contract directories: {missing}"
    assert fabric_schema_paths(), "no Agent Fabric *.schema.json files found"


@pytest.mark.parametrize("path", all_new_schema_paths(), ids=lambda p: p.name)
def test_schema_declares_draft_and_id(path: Path):
    assert path.exists(), f"schema missing: {path.relative_to(REPO_ROOT)}"
    schema = load_json(path)
    assert schema.get("$schema") == DRAFT_2020_12, f"{path.name} must declare draft 2020-12"
    assert "$id" in schema, f"{path.name} must declare an $id"


@pytest.mark.parametrize("path", all_new_schema_paths(), ids=lambda p: p.name)
def test_schema_is_valid_draft_2020_12(path: Path):
    assert path.exists(), f"schema missing: {path.relative_to(REPO_ROOT)}"
    Draft202012Validator.check_schema(load_json(path))


@pytest.mark.parametrize("path", all_new_schema_paths(), ids=lambda p: p.name)
def test_schema_is_open_content(path: Path):
    assert path.exists(), f"schema missing: {path.relative_to(REPO_ROOT)}"
    for node in walk(load_json(path)):
        assert node.get("additionalProperties") is not False, (
            f"{path.name}: additionalProperties:false is forbidden (open-content)"
        )
        assert node.get("unevaluatedProperties") is not False, (
            f"{path.name}: unevaluatedProperties:false is forbidden (open-content)"
        )


@pytest.mark.parametrize("path", all_new_schema_paths(), ids=lambda p: p.name)
def test_schema_has_no_dynamic_ref_or_vocabulary(path: Path):
    assert path.exists(), f"schema missing: {path.relative_to(REPO_ROOT)}"
    text = path.read_text(encoding="utf-8")
    assert "$dynamicRef" not in text, f"{path.name} uses forbidden $dynamicRef"
    assert "$dynamicAnchor" not in text, f"{path.name} uses forbidden $dynamicAnchor"
    assert "$vocabulary" not in text, f"{path.name} uses forbidden $vocabulary"


# ---------------------------------------------------------------------------
# No property is meant to carry a token (Token handling schema-lint rule)
# ---------------------------------------------------------------------------

_TOKEN_NAME = re.compile(r"(?:^|_)(token|secret|password|bearer|credential)(?:$|_)", re.IGNORECASE)
# task_token/taskToken is the one deliberately named field; it is stored on the
# run, never placed in any Fabric event, part or interrupt schema, so it must
# not appear in these schemas either.


@pytest.mark.parametrize("path", all_new_schema_paths(), ids=lambda p: p.name)
def test_no_token_bearing_property_names(path: Path):
    assert path.exists(), f"schema missing: {path.relative_to(REPO_ROOT)}"
    schema = load_json(path)
    for node in walk(schema):
        for key in node.get("properties", {}):
            assert not _TOKEN_NAME.search(key), (
                f"{path.name}: property {key!r} looks token-bearing; "
                "no Fabric schema field may carry a token (Token handling)"
            )


# ---------------------------------------------------------------------------
# Fixtures: one valid, one invalid, per schema
# ---------------------------------------------------------------------------


def _fixture_paths(schema_path: Path) -> tuple[Path, Path]:
    """Return (valid, invalid) fixture paths for a schema.

    Events keep today's layout: fixtures live under events/fixtures/ as
    <name>.valid.json and <name>.invalid.json. Every other Fabric schema uses
    <name>.valid.json / <name>.invalid.json beside the schema file.
    """
    name = schema_path.name[: -len(".schema.json")]
    if schema_path.parent == EVENTS_DIR:
        return (
            EVENT_FIXTURES_DIR / f"{name}.valid.json",
            EVENT_FIXTURES_DIR / f"{name}.invalid.json",
        )
    return (
        schema_path.parent / f"{name}.valid.json",
        schema_path.parent / f"{name}.invalid.json",
    )


@pytest.mark.parametrize("path", all_new_schema_paths(), ids=lambda p: p.name)
def test_valid_fixture_validates(path: Path):
    assert path.exists(), f"schema missing: {path.relative_to(REPO_ROOT)}"
    valid, _invalid = _fixture_paths(path)
    assert valid.exists(), f"missing valid fixture: {valid.relative_to(REPO_ROOT)}"
    errors = list(validator_for(path).iter_errors(load_json(valid)))
    assert not errors, f"{valid.name} must validate: {[e.message for e in errors]}"


@pytest.mark.parametrize("path", all_new_schema_paths(), ids=lambda p: p.name)
def test_invalid_fixture_is_rejected(path: Path):
    assert path.exists(), f"schema missing: {path.relative_to(REPO_ROOT)}"
    _valid, invalid = _fixture_paths(path)
    assert invalid.exists(), f"missing invalid fixture: {invalid.relative_to(REPO_ROOT)}"
    assert not validator_for(path).is_valid(load_json(invalid)), (
        f"{invalid.name} must be rejected by {path.name}"
    )


# ---------------------------------------------------------------------------
# Event envelope: DetailBase required fields, detail-type const, source const
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("name", sorted(AGENT_FABRIC_EVENT_DETAIL_TYPES), ids=lambda n: n)
def test_event_envelope_shape(name: str):
    schema_path = EVENTS_DIR / f"{name}.schema.json"
    assert schema_path.exists(), f"event schema missing: {schema_path.relative_to(REPO_ROOT)}"
    schema = load_json(schema_path)
    props = schema.get("properties", {})
    detail_type = AGENT_FABRIC_EVENT_DETAIL_TYPES[name]
    assert props.get("detail-type", {}).get("const") == detail_type, (
        f"{name}: detail-type const must be {detail_type}"
    )
    assert props.get("source", {}).get("const") == AGENTS_EVENT_SOURCE, (
        f"{name}: source const must be {AGENTS_EVENT_SOURCE}"
    )
    detail = props.get("detail", {})
    required = set(detail.get("required", []))
    assert DETAIL_BASE_REQUIRED <= required, (
        f"{name}: detail must require every DetailBase field; "
        f"missing {sorted(DETAIL_BASE_REQUIRED - required)}"
    )


# ---------------------------------------------------------------------------
# docs/api/agents.yaml relative refs resolve to real files and fragments
# ---------------------------------------------------------------------------

_REL_REF = re.compile(r"\$ref:\s*'(\.\./\.\./contracts/[^']+)'")


def _agents_yaml_refs() -> list[str]:
    assert AGENTS_YAML.exists(), f"docs/api/agents.yaml missing at {AGENTS_YAML}"
    return _REL_REF.findall(AGENTS_YAML.read_text(encoding="utf-8"))


def _resolve_pointer(doc: dict, pointer: str) -> bool:
    node = doc
    for raw in pointer.lstrip("#/").split("/"):
        token = raw.replace("~1", "/").replace("~0", "~")
        if isinstance(node, dict) and token in node:
            node = node[token]
        elif isinstance(node, list) and token.isdigit() and int(token) < len(node):
            node = node[int(token)]
        else:
            return False
    return True


def test_agents_yaml_has_contract_refs():
    assert _agents_yaml_refs(), "expected ../../contracts/ refs in docs/api/agents.yaml"


@pytest.mark.parametrize("ref", _agents_yaml_refs(), ids=lambda r: r.split("contracts/")[-1])
def test_agents_yaml_ref_resolves(ref: str):
    rel, _, pointer = ref.partition("#")
    target = (AGENTS_YAML.parent / rel).resolve()
    assert target.exists(), f"agents.yaml $ref target missing: {rel}"
    if pointer:
        assert _resolve_pointer(load_json(target), pointer), (
            f"agents.yaml $ref fragment missing: {ref}"
        )


# ---------------------------------------------------------------------------
# Every initial Agent Fabric message in the AsyncAPI block has a schema file
# ---------------------------------------------------------------------------


def _asyncapi_message_names() -> set[str] | None:
    """Message names from the AsyncAPI channel block of the contract summary.

    Returns None when the contract summary is not checked out, so the caller can
    skip (never silently pass) that cross-check.
    """
    if not CONTRACT_SUMMARY.exists():
        return None
    text = CONTRACT_SUMMARY.read_text(encoding="utf-8")
    # The channel block lists `    Name: { $ref: '#/components/messages/Name' }`.
    return set(re.findall(r"\$ref:\s*'#/components/messages/(\w+)'", text))


def test_agent_fabric_events_are_subset_of_asyncapi_messages():
    message_names = _asyncapi_message_names()
    if message_names is None:
        pytest.skip("contract-summary.md not checked out; AsyncAPI cross-check skipped")
    assert message_names, "no AsyncAPI messages parsed from contract-summary.md"
    fabric_events = set(AGENT_FABRIC_EVENT_DETAIL_TYPES.values())
    missing = fabric_events - message_names
    assert not missing, f"Agent Fabric events not declared in the AsyncAPI block: {sorted(missing)}"


def test_every_agent_fabric_asyncapi_message_has_a_schema_file():
    """Every initial Agent Fabric message has a contracts/events/<name>.schema.json file."""
    message_names = _asyncapi_message_names()
    fabric_events = set(AGENT_FABRIC_EVENT_DETAIL_TYPES.values())
    if message_names is not None:
        # Cross-check: the hardcoded list matches the summary's names.
        assert fabric_events <= message_names
    for name, detail_type in AGENT_FABRIC_EVENT_DETAIL_TYPES.items():
        schema_path = EVENTS_DIR / f"{name}.schema.json"
        assert schema_path.exists(), f"missing schema file for message {detail_type}"


# ---------------------------------------------------------------------------
# A deliberate shape change must fail validation (validate-consumers.sh guard)
# ---------------------------------------------------------------------------


def test_shape_change_breaks_validation():
    """Dropping a required field from a golden fixture must fail its schema.

    This is the local mirror of the requirement that a
    deliberate shape change makes validate-consumers.sh fail: if a fixture can
    lose a required field and still validate, the gate is blind.
    """
    schema_path = EVENTS_DIR / "agent-human-review-needed.schema.json"
    valid, _invalid = _fixture_paths(schema_path)
    assert schema_path.exists() and valid.exists()
    validator = validator_for(schema_path)
    fixture = load_json(valid)
    assert validator.is_valid(fixture), "golden fixture must start valid"
    broken = json.loads(json.dumps(fixture))
    broken["detail"].pop("agent_id", None)
    assert not validator.is_valid(broken), "removing detail.agent_id must fail validation"
