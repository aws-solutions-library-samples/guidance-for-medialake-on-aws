"""Conformance for contracts/speech-transcript — the canonical MOSS transcript document.

WHY THIS IS A CONTRACT
----------------------
``speech-transcript.v1`` is the document a self-hosted speech model writes to S3 as
``result.json`` (one window) and that ``stitch-diarized-windows`` /
``link-speakers-by-voiceprint`` rewrite (the asset-wide, several-window form). Four parties
read or write it, so its shape is spelled out in more than one place:

* the serving container (``moss-transcribe-diarize-serving``) writes a window document;
* ``stitch-diarized-windows`` reads each window document, validates it, and writes a
  stitched document;
* ``link-speakers-by-voiceprint`` reads the stitched document and writes a relinked one;
* the semantic validator ``validate.py`` is imported by both nodes to check what they fetch
  and what they emit.

Each party is checked here against ONE declaration — the JSON Schema for shape and
``validate.py`` for the invariants JSON Schema cannot express — so a change to any of them
fails here rather than at run time. This mirrors ``test_diarization_transcript.py``.

WHAT IT CANNOT SEE
------------------
Semantics JSON Schema does not express live in ``validate.py`` and are exercised below
through the invalid fixtures: a segment that starts before zero or ends before it starts,
a ``words`` array while ``word_timestamps`` is false, a speaker while ``diarization`` is
false, and a missing ``status``.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

CONTRACTS_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = CONTRACTS_DIR.parent
CONTRACT_DIR = CONTRACTS_DIR / "speech-transcript"
SCHEMA_PATH = CONTRACT_DIR / "speech-transcript.schema.json"
VALID_FIXTURES = sorted((CONTRACT_DIR / "fixtures").glob("*.valid.json"))
INVALID_FIXTURES = sorted((CONTRACT_DIR / "fixtures" / "invalid").glob("*.json"))

NODES = REPO_ROOT / "extensions" / "nodes"

#: The two nodes that read/write this contract, registered in consumers.json.
NODE_CONSUMER_IDS = {"stitch-diarized-windows", "link-speakers-by-voiceprint"}


def _load(path: Path) -> dict:
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


@pytest.fixture(scope="module")
def schema() -> dict:
    return _load(SCHEMA_PATH)


@pytest.fixture(scope="module")
def validator(schema: dict) -> Draft202012Validator:
    return Draft202012Validator(schema)


@pytest.fixture(scope="module")
def semantic():
    """Load the contract's own dependency-free semantic validator by path."""
    path = CONTRACT_DIR / "validate.py"
    spec = importlib.util.spec_from_file_location("_speech_transcript_validate", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


# ---------------------------------------------------------------------------
# The declaration itself, and the reference artefacts it was read off
# ---------------------------------------------------------------------------


def test_the_schema_is_valid_draft_2020_12(schema: dict) -> None:
    Draft202012Validator.check_schema(schema)


def test_the_schema_is_open_content(schema: dict) -> None:
    """Contract rule 2: no additionalProperties/unevaluatedProperties false anywhere."""
    text = SCHEMA_PATH.read_text(encoding="utf-8")
    assert '"additionalProperties": false' not in text
    assert '"unevaluatedProperties": false' not in text


def test_both_reference_forms_have_a_fixture() -> None:
    """A single window AND a stitched document: both forms the nodes produce."""
    assert {p.name for p in VALID_FIXTURES} >= {
        "moss.window.valid.json",
        "moss.stitched.valid.json",
    }


@pytest.mark.parametrize("fixture", VALID_FIXTURES, ids=lambda p: p.name)
def test_every_valid_fixture_conforms_to_the_schema(
    validator: Draft202012Validator, fixture: Path
) -> None:
    validator.validate(_load(fixture))


@pytest.mark.parametrize("fixture", VALID_FIXTURES, ids=lambda p: p.name)
def test_every_valid_fixture_holds_its_semantic_invariants(semantic, fixture: Path) -> None:
    errors = semantic.validate_document(_load(fixture))
    assert errors == [], f"{fixture.name}: {errors}"


def test_an_unknown_optional_field_is_admitted(validator: Draft202012Validator) -> None:
    """Open content: a producer may add, a reader must ignore. The valid fixtures already
    carry an ``x_``-prefixed unknown; this adds a nested one to be sure."""
    doc = _load(CONTRACT_DIR / "fixtures" / "moss.window.valid.json")
    doc["producer_extra"] = {"anything": True}
    doc["segments"][0]["x_extra"] = 1
    assert validator.is_valid(doc)


# ---------------------------------------------------------------------------
# The invalid fixtures are rejected — by the schema, the validator, or both
# ---------------------------------------------------------------------------


def test_the_invalid_fixtures_were_found() -> None:
    names = {p.name for p in INVALID_FIXTURES}
    assert names >= {
        "negative-start.json",
        "end-before-start.json",
        "words-while-word-timestamps-false.json",
        "speakers-while-diarization-false.json",
        "missing-status.json",
    }


@pytest.mark.parametrize("fixture", INVALID_FIXTURES, ids=lambda p: p.name)
def test_every_invalid_fixture_is_rejected(
    validator: Draft202012Validator, semantic, fixture: Path
) -> None:
    """Each invalid fixture must fail the SCHEMA, the SEMANTIC validator, or both. A
    document no layer rejects is not an invalid fixture — it is a gap."""
    doc = _load(fixture)
    schema_ok = validator.is_valid(doc)
    semantic_errors = semantic.validate_document(doc)
    assert not schema_ok or semantic_errors, (
        f"{fixture.name} passed BOTH the schema and the semantic validator; "
        "an invalid fixture must be rejected by at least one."
    )


def test_assert_valid_raises_on_an_invalid_document(semantic) -> None:
    doc = _load(CONTRACT_DIR / "fixtures" / "invalid" / "end-before-start.json")
    with pytest.raises(semantic.SpeechTranscriptError):
        semantic.assert_valid(doc)


# ---------------------------------------------------------------------------
# Change control covers the contract and both consuming nodes
# ---------------------------------------------------------------------------


def test_the_contract_is_watched_by_consumer_change_control() -> None:
    watch = set(_load(CONTRACTS_DIR / "consumers.json")["watch"])
    assert {
        "contracts/speech-transcript/**",
        "extensions/nodes/stitch-diarized-windows/*/src/**",
        "extensions/nodes/link-speakers-by-voiceprint/*/src/**",
    } <= watch


def test_both_consuming_nodes_are_registered_with_runnable_conformance() -> None:
    consumers = _load(CONTRACTS_DIR / "consumers.json")["consumers"]
    by_id = {c["id"]: c for c in consumers}
    for node_id in NODE_CONSUMER_IDS:
        assert node_id in by_id, f"{node_id} is not registered in consumers.json"
        conformance = by_id[node_id].get("conformance") or {}
        command = conformance.get("command") or ""
        cwd = conformance.get("cwd") or ""
        assert command, f"{node_id} has no conformance.command"
        assert cwd, f"{node_id} has no conformance.cwd"


def test_an_early_stop_is_an_admitted_incomplete_reason(validator: Draft202012Validator, semantic) -> None:
    """The model ended generation under budget with minutes of the region untranscribed
    (test deployment, a 46-minute episode in one pass). It must be reportable as itself, not as
    token_budget_exhausted, because the fix is shorter windows, not a larger budget."""
    doc = _load(CONTRACT_DIR / "fixtures" / "moss.window.valid.json")
    doc["status"] = "incomplete"
    doc["incomplete_reason"] = "early_stop"
    assert list(validator.iter_errors(doc)) == []
    assert semantic.validate_document(doc) == []
