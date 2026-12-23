"""Conformance for contracts/diarization-transcript — the m2cv6 transcript document.

WHY THIS IS A CONTRACT
----------------------
``final_transcript.json`` is the seam that makes the native diarization subgraph a drop-in
for the external Media2Cloud V6 state machine. Until this contract existed its shape was
spelled out independently in at least five places, and nothing compared them:

* the PRODUCER — ``build-diarization-output``'s ``transcript.py`` (the builder, and a
  docstring restating the shape), in two versions;
* the READERS — ``load-output``'s ``diarization-json`` preset in four versions, plus 40
  shipped template bodies that configure ``load-output`` against a diarization namespace
  with their own copy of the field mapping;
* the SCORER — ``scripts/diarization_parity.py``'s ``REQUIRED_SENTENCE_FIELDS``.

Each copy was tested against itself. A producer rename would have left every one of those
tests green and every reader broken at run time. This module is the join: each party is
checked against ONE declaration, so a change to any of them fails here.

WHAT IT CANNOT SEE
------------------
Semantics JSON Schema does not express, and which are therefore checked in code below or
recorded in the schema's descriptions: the header counts agreeing with the body, ``end`` not
preceding ``start``, and ``word_id_range`` meaning different things per producer
(inclusive for m2cv6, half-open for native — see the schema).
"""

from __future__ import annotations

import ast
import importlib.util
import json
import sys
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

CONTRACTS_DIR = Path(__file__).resolve().parent.parent
REPO_ROOT = CONTRACTS_DIR.parent
CONTRACT_DIR = CONTRACTS_DIR / "diarization-transcript"
SCHEMA_PATH = CONTRACT_DIR / "diarization-transcript.schema.json"
FIXTURES = sorted((CONTRACT_DIR / "fixtures").glob("*.valid.json"))

NODES = REPO_ROOT / "extensions" / "nodes"
PIPELINES = REPO_ROOT / "extensions" / "templates" / "resources" / "pipelines"
PARITY_SCRIPT = REPO_ROOT / "scripts" / "diarization_parity.py"

#: Metadata namespaces whose pointer names a document of this shape.
#: ``speech.diarization-output`` holds the output pointer of both the m2cv6 and the native
#: async producers; ``speech.diarization`` is the native producer's run record.
TRANSCRIPT_NAMESPACES = {"speech.diarization-output", "speech.diarization"}

#: load-output config keys that name a field of the document (value = where it applies).
FIELD_MAPPING = {
    "startField": "sentence",
    "endField": "sentence",
    "speakerField": "sentence",
    "textField": "sentence",
    "confidenceField": "sentence",
}


def _load(path: Path) -> dict:
    with path.open(encoding="utf-8") as handle:
        return json.load(handle)


@pytest.fixture(scope="module")
def schema() -> dict:
    return _load(SCHEMA_PATH)


@pytest.fixture(scope="module")
def validator(schema: dict) -> Draft202012Validator:
    return Draft202012Validator(schema)


def _sentence_properties(schema: dict) -> set[str]:
    return set(schema["$defs"]["sentence"]["properties"])


# ---------------------------------------------------------------------------
# The declaration itself, and the two real artefacts it was read off
# ---------------------------------------------------------------------------


def test_the_schema_is_valid_draft_2020_12(schema: dict) -> None:
    Draft202012Validator.check_schema(schema)


def test_both_reference_producers_have_a_fixture() -> None:
    """m2cv6 AND native: the contract is the agreement between the two, so both must hold."""
    assert {p.name for p in FIXTURES} >= {"m2cv6.valid.json", "native.valid.json"}


@pytest.mark.parametrize("fixture", FIXTURES, ids=lambda p: p.name)
def test_every_reference_artefact_conforms(validator: Draft202012Validator, fixture: Path) -> None:
    validator.validate(_load(fixture))


@pytest.mark.parametrize("fixture", FIXTURES, ids=lambda p: p.name)
def test_every_reference_artefact_is_internally_consistent(fixture: Path) -> None:
    """The invariants JSON Schema cannot state."""
    doc = _load(fixture)
    rows = doc["sentences"]
    assert doc["num_sentences"] == len(rows)
    assert doc["num_global_speakers"] == len({r["speaker_id"] for r in rows if r["speaker_id"]})
    assert all(r["start"] <= r["end"] for r in rows)


def test_a_sentence_without_a_speaker_field_is_refused(validator: Draft202012Validator) -> None:
    doc = _load(CONTRACT_DIR / "fixtures" / "m2cv6.valid.json")
    del doc["sentences"][0]["speaker_id"]
    assert not validator.is_valid(doc)


def test_an_unknown_optional_field_is_admitted(validator: Draft202012Validator) -> None:
    """Open content: a producer may add, a reader must ignore."""
    doc = _load(CONTRACT_DIR / "fixtures" / "native.valid.json")
    doc["producer_extra"] = {"anything": True}
    doc["sentences"][0]["extra"] = 1
    assert validator.is_valid(doc)


# ---------------------------------------------------------------------------
# The PRODUCER builds exactly this shape
# ---------------------------------------------------------------------------


def _transcript_module(version: str):
    """Load build-diarization-output's pure ``transcript.py`` by path — no middleware.

    Registered in ``sys.modules`` before executing: its ``@dataclass`` definitions resolve
    their (postponed) annotations through the module's entry there.
    """
    path = NODES / "build-diarization-output" / version / "src" / "transcript.py"
    name = f"_bdo_transcript_{version.replace('.', '_')}"
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


_PRODUCER_VERSIONS = sorted(
    p.parent.parent.name for p in (NODES / "build-diarization-output").glob("*/src/transcript.py")
)


@pytest.mark.parametrize("version", _PRODUCER_VERSIONS)
@pytest.mark.parametrize("include_words", [True, False])
def test_the_producer_builds_a_conforming_document(
    validator: Draft202012Validator, version: str, include_words: bool
) -> None:
    t = _transcript_module(version)
    sentences = [
        t.Sentence(
            id=0,
            text="Good evening.",
            start=0.0,
            end=1.2,
            confidence=0.9,
            speaker_id="SPEAKER_00",
            word_id_range=(0, 2),
        ),
        # An unattributed row: native keeps it, and the contract must admit it.
        t.Sentence(id=1, text="Yeah.", start=1.3, end=1.5, confidence=0.4, speaker_id=""),
        t.Sentence(
            id=2,
            text="Thank you.",
            start=1.6,
            end=2.4,
            confidence=0.8,
            speaker_id="SPEAKER_01",
            word_id_range=(3, 5),
        ),
    ]
    words = [
        t.Word(id=i, word=f"w{i}", start=i * 0.4, end=i * 0.4 + 0.3, probability=0.7)
        for i in range(5)
    ]
    doc = t.build_transcript(
        sentences, words, t.TranscriptMeta(audio_duration_sec=3.0), include_words=include_words
    )
    validator.validate(doc)
    assert doc["num_global_speakers"] == 2  # '' is not a speaker
    assert ("words" in doc) is include_words


def test_every_producer_version_is_covered() -> None:
    assert _PRODUCER_VERSIONS, "no build-diarization-output transcript.py found"


# ---------------------------------------------------------------------------
# Every READER maps fields that exist
# ---------------------------------------------------------------------------


def _preset_readers() -> list[tuple[str, dict]]:
    return [
        (f"load-output@{p.parent.parent.name} preset diarization-json", _load(p)["configuration"])
        for p in sorted(NODES.glob("load-output/*/presets/diarization-json.json"))
    ]


def _template_readers() -> list[tuple[str, dict]]:
    readers = []
    for body_path in sorted(PIPELINES.glob("*/*/body.json")):
        for node in _load(body_path).get("nodes", []):
            config = node.get("configuration") or {}
            if (
                node.get("nodeType") == "load-output"
                and config.get("metadataNamespace") in TRANSCRIPT_NAMESPACES
            ):
                who = f"{body_path.parent.parent.name}/{body_path.parent.name}:{node.get('alias')}"
                readers.append((who, config))
    return readers


_READERS = _preset_readers() + _template_readers()


def test_the_readers_were_found() -> None:
    """The preset and the shipped bodies that read this document; zero means a broken glob.

    One load-output version ships, and two pipeline bodies (the async news-persona
    diarization pipelines) read a transcript namespace through it.
    """
    assert len(_preset_readers()) >= 1
    assert len(_template_readers()) >= 2


@pytest.mark.parametrize(("who", "config"), _READERS, ids=[w for w, _ in _READERS])
def test_every_reader_maps_fields_the_document_declares(
    schema: dict, who: str, config: dict
) -> None:
    sentence_fields = _sentence_properties(schema)
    doc_fields = set(schema["properties"])
    assert config.get("segmentsPath") in doc_fields, (
        f"{who}: segmentsPath {config.get('segmentsPath')!r} is not a document field"
    )
    assert schema["properties"][config["segmentsPath"]]["type"] == "array"
    unknown = {
        key: config[key]
        for key in FIELD_MAPPING
        if config.get(key) and config[key] not in sentence_fields
    }
    assert not unknown, f"{who}: maps sentence fields the contract does not declare: {unknown}"
    # The document states times in seconds; a reader that assumed milliseconds would be off by
    # three orders of magnitude and still produce a well-formed lane.
    assert config.get("timeUnit", "seconds") == "seconds", f"{who}: timeUnit must be seconds"


@pytest.mark.parametrize(("who", "config"), _READERS, ids=[w for w, _ in _READERS])
def test_every_reader_maps_only_required_sentence_fields(
    schema: dict, who: str, config: dict
) -> None:
    """A reader must not depend on an OPTIONAL field: a conforming producer may omit it."""
    required = set(schema["$defs"]["sentence"]["required"])
    optional_used = {config[k] for k in FIELD_MAPPING if config.get(k)} - required
    assert not optional_used, f"{who}: depends on optional field(s) {optional_used}"


# ---------------------------------------------------------------------------
# The SCORER's required fields are the contract's
# ---------------------------------------------------------------------------


def _parity_constant(name: str) -> tuple[str, ...]:
    """Read a module-level tuple from the scorer by AST — it imports heavy optional deps."""
    tree = ast.parse(PARITY_SCRIPT.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(
            isinstance(t, ast.Name) and t.id == name for t in node.targets
        ):
            return tuple(ast.literal_eval(node.value))
    raise AssertionError(f"{name} not found in {PARITY_SCRIPT}")


@pytest.mark.skipif(
    not PARITY_SCRIPT.exists(), reason="the scorer is not part of the public export"
)
def test_the_scorer_requires_only_what_the_contract_requires(schema: dict) -> None:
    assert set(_parity_constant("REQUIRED_SENTENCE_FIELDS")) <= set(
        schema["$defs"]["sentence"]["required"]
    )
    assert set(_parity_constant("REQUIRED_DOCUMENT_FIELDS")) <= set(schema["required"])


# ---------------------------------------------------------------------------
# Change control covers every party
# ---------------------------------------------------------------------------


def test_every_party_is_watched_by_consumer_change_control() -> None:
    watch = set(_load(CONTRACTS_DIR / "consumers.json")["watch"])
    assert {
        "contracts/diarization-transcript/**",
        "extensions/nodes/build-diarization-output/*/src/transcript.py",
        "extensions/nodes/load-output/*/presets/diarization-json.json",
        "scripts/diarization_parity.py",
    } <= watch
