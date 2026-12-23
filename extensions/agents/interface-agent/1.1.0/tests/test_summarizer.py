"""Unit tests for the interface-agent context summarizer.

Covers the ``mentionedEntities`` rendering added in B6.2:
- resolved mentions render as compact, unambiguous reference lines;
- an absent / empty section renders nothing;
- malformed entries are skipped defensively;
- **CI conformance** (per the ticket): the shipped contract fixture validates
  against ``contracts/context-payload/context-payload.schema.json`` AND the
  summarizer renders that same fixture without error — pinning producer /
  consumer agreement the same way the events contracts do.

Rendering is pure prompt text — no tool framework, no on-behalf-of auth
(dependency guard).
"""

from __future__ import annotations

import json
from pathlib import Path

import server

# contracts/context-payload lives at the repo root.
_REPO_ROOT = Path(__file__).resolve().parents[5]
_CONTRACT_DIR = _REPO_ROOT / "contracts" / "context-payload"
_SCHEMA_PATH = _CONTRACT_DIR / "context-payload.schema.json"
_FIXTURE_WITH = _CONTRACT_DIR / "fixtures" / "context-payload.with-mentions.valid.json"
_FIXTURE_WITHOUT = _CONTRACT_DIR / "fixtures" / "context-payload.no-mentions.valid.json"


def _load(path: Path) -> dict:
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


# ---------------------------------------------------------------------------
# mentionedEntities rendering
# ---------------------------------------------------------------------------


def test_renders_each_mention_as_unambiguous_reference():
    payload = {
        "mentionedEntities": [
            {
                "type": "person",
                "key": "name",
                "value": "Ted Calder",
                "id": "ent-123",
                "displayValue": "Ted Calder",
            },
            {
                "type": "asset",
                "key": "externalId",
                "value": "MAM-778",
                "id": "asset-778",
                "displayValue": "Sunset Beach B-Roll",
            },
        ]
    }
    lines = server._render_mentioned_entities(payload)

    assert lines[0].startswith("**Mentioned entities:**")
    assert '- person "Ted Calder" (id: ent-123, matched name:"Ted Calder")' in lines
    assert (
        '- asset "Sunset Beach B-Roll" (id: asset-778, matched externalId:"MAM-778")'
        in lines
    )


def test_absent_section_renders_nothing():
    assert server._render_mentioned_entities({}) == []
    assert server._render_mentioned_entities({"mentionedEntities": []}) == []
    assert server._render_mentioned_entities({"mentionedEntities": "nope"}) == []


def test_accepts_snake_case_section_and_display_value():
    payload = {
        "mentioned_entities": [
            {
                "type": "person",
                "key": "name",
                "value": "Ada",
                "id": "ent-1",
                "display_value": "Ada Lovelace",
            }
        ]
    }
    lines = server._render_mentioned_entities(payload)
    assert '- person "Ada Lovelace" (id: ent-1, matched name:"Ada")' in lines


def test_malformed_entries_are_skipped_defensively():
    payload = {
        "mentionedEntities": [
            "not-a-dict",
            {"type": "person", "key": "name", "value": "x", "id": "ent-1"},  # no display
            {"type": "", "key": "name", "value": "x", "id": "ent-2", "displayValue": "Y"},
            {
                "type": "person",
                "key": "name",
                "value": "Valid",
                "id": "ent-3",
                "displayValue": "Valid Person",
            },
        ]
    }
    lines = server._render_mentioned_entities(payload)
    # Only the single well-formed entry survives (plus the header).
    entry_lines = [ln for ln in lines if ln.startswith("- ")]
    assert entry_lines == ['- person "Valid Person" (id: ent-3, matched name:"Valid")']


def test_all_malformed_yields_no_header():
    payload = {"mentionedEntities": [{"type": "person"}, "bad"]}
    assert server._render_mentioned_entities(payload) == []


def test_summarize_context_includes_mentions_and_page():
    payload = {
        "currentPage": "/assets/asset-42",
        "activePageContext": {"type": "asset_detail", "assetId": "asset-42"},
        "mentionedEntities": [
            {
                "type": "person",
                "key": "name",
                "value": "Ted Calder",
                "id": "ent-123",
                "displayValue": "Ted Calder",
            }
        ],
    }
    summary = server._summarize_context(payload)
    assert "/assets/asset-42" in summary
    assert "Mentioned entities:" in summary
    assert "id: ent-123" in summary


# ---------------------------------------------------------------------------
# CI conformance: fixture ⇄ schema ⇄ summarizer
# ---------------------------------------------------------------------------


def test_contract_fixtures_validate_against_schema():
    # Imported, not importorskip'd. This is the registered conformance suite for
    # the context-payload contract (contracts/consumers.json), and a skip on a
    # missing validator is a contract test that cannot fail — which is worse than
    # not having one, because CI reports it green.
    import jsonschema

    for path in (_SCHEMA_PATH, _FIXTURE_WITH, _FIXTURE_WITHOUT):
        assert path.is_file(), f"contract file missing: {path}"

    schema = _load(_SCHEMA_PATH)
    jsonschema.Draft202012Validator.check_schema(schema)
    validator = jsonschema.Draft202012Validator(schema)
    validator.validate(_load(_FIXTURE_WITH))
    validator.validate(_load(_FIXTURE_WITHOUT))


def test_summarizer_renders_contract_fixture_without_error():
    # The consumer must render the exact producer fixture the schema pins.
    fixture = _load(_FIXTURE_WITH)
    summary = server._summarize_context(fixture)
    assert "Mentioned entities:" in summary
    # Every fixture mention shows up by id.
    for entity in fixture["mentionedEntities"]:
        assert entity["id"] in summary

    # The no-mentions fixture renders no mention section.
    no_mentions = server._summarize_context(_load(_FIXTURE_WITHOUT))
    assert "Mentioned entities:" not in no_mentions
