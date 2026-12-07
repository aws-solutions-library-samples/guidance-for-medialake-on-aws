"""Conformance for the provenance / identity contract.

Covers what the event-level suite cannot see:

* every provenance stamp fixture validates against ``$defs/provenance``;
* a ``pipeline``-origin stamp without ``writerRun`` is rejected (the only
  conditional requirement in the contract);
* a stamp with a single legacy ``generatedBy`` block instead of
  ``contributions`` is rejected — fan-in is the contract, not an option;
* the attestation payload's RFC 8785 canonical bytes match the frozen golden,
  so a signer/verifier built later signs exactly what is specified today;
* ``nameRevision`` fixture semantics (revision 1 has ``previousName: null``).
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from referencing import Registry

from conftest import EVENTS_DIR, load_json

PROVENANCE_DIR = Path(__file__).resolve().parent.parent / "provenance"
FIXTURES = PROVENANCE_DIR / "fixtures"
DEFS_ID = "https://example.com/contracts/events/provenance.defs.schema.json"


def _validator_for(registry: Registry, pointer: str) -> Draft202012Validator:
    schema = {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$ref": f"{DEFS_ID}#/$defs/{pointer}",
    }
    return Draft202012Validator(schema, registry=registry)


def _errors(registry: Registry, stamp: dict) -> list[str]:
    return [e.message for e in _validator_for(registry, "provenance").iter_errors(stamp)]


@pytest.fixture(scope="session")
def stamp_fixtures() -> dict[str, dict]:
    paths = sorted(FIXTURES.glob("provenance.*.valid.json"))
    assert paths, "no provenance stamp fixtures"
    return {p.name: load_json(p) for p in paths}


def test_defs_schema_is_registered(registry: Registry) -> None:
    assert registry.get(DEFS_ID) is not None


def test_stamp_fixtures_validate(registry: Registry, stamp_fixtures: dict[str, dict]) -> None:
    validator = _validator_for(registry, "provenance")
    for name, stamp in stamp_fixtures.items():
        errors = sorted(validator.iter_errors(stamp), key=str)
        assert not errors, f"{name}: {[e.message for e in errors]}"


def test_pipeline_origin_requires_writer_run(registry: Registry, stamp_fixtures: dict) -> None:
    stamp = json.loads(json.dumps(stamp_fixtures["provenance.pipeline-fan-in.valid.json"]))
    del stamp["writerRun"]
    validator = _validator_for(registry, "provenance")
    assert not validator.is_valid(stamp)


def test_user_origin_does_not_require_writer_run(registry: Registry, stamp_fixtures: dict) -> None:
    stamp = stamp_fixtures["provenance.user-edit.valid.json"]
    assert "writerRun" not in stamp
    assert _validator_for(registry, "provenance").is_valid(stamp)


def test_fan_in_fixture_carries_two_prompts(stamp_fixtures: dict) -> None:
    stamp = stamp_fixtures["provenance.pipeline-fan-in.valid.json"]
    prompts = {c["prompt"]["id"] for c in stamp["contributions"]}
    assert len(prompts) == 2, "the fan-in fixture must exercise two distinct prompts"


def test_single_generated_by_block_is_not_a_stamp(registry: Registry, stamp_fixtures: dict) -> None:
    stamp = json.loads(json.dumps(stamp_fixtures["provenance.user-edit.valid.json"]))
    del stamp["contributions"]
    stamp["generatedBy"] = {"prompt_id": "x", "model_id": "y"}
    assert not _validator_for(registry, "provenance").is_valid(stamp)


def test_contribution_requires_assurance(registry: Registry, stamp_fixtures: dict) -> None:
    stamp = json.loads(json.dumps(stamp_fixtures["provenance.pipeline-fan-in.valid.json"]))
    del stamp["contributions"][0]["assurance"]
    assert not _validator_for(registry, "provenance").is_valid(stamp)


def test_attestation_payload_fixture_validates(registry: Registry) -> None:
    payload = load_json(FIXTURES / "attestation-payload.json")
    assert _validator_for(registry, "attestationPayload").is_valid(payload)


def test_attestation_canonical_bytes_are_frozen() -> None:
    """RFC 8785 for this payload: sorted keys, no whitespace, UTF-8, ints as ints.

    The golden file IS the contract. If this test fails because the golden
    changed, every runtime's canonicaliser and every signature already written
    under the old bytes is invalid — do not "fix" the golden.
    """
    payload = load_json(FIXTURES / "attestation-payload.json")
    canonical = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    golden = (FIXTURES / "attestation-payload.canonical.txt").read_bytes()
    assert canonical == golden


def test_name_revision_fixture_semantics(registry: Registry) -> None:
    event = load_json(EVENTS_DIR / "fixtures" / "resource-renamed.valid.json")
    revision = event["detail"]["revision"]
    assert revision["revision"] >= 2 and revision["previousName"]
    assert event["detail"]["event_id"] == (
        f"namerev:{revision['resource']['kind']}:{revision['resource']['id']}:{revision['revision']}"
    )
    first = {**revision, "revision": 1, "previousName": None, "reason": "created"}
    assert _validator_for(registry, "nameRevision").is_valid(first)


def test_agent_origin_requires_agent_run(registry: Registry, stamp_fixtures: dict) -> None:
    """An agent write names the verified run; without it, it is not an agent write."""
    stamp = json.loads(json.dumps(stamp_fixtures["provenance.agent-write.valid.json"]))
    stamp.pop("agentRun")
    assert _errors(registry, stamp), "origin agent without agentRun must fail"


def test_generated_media_carries_an_inline_prompt_and_parameters(
    registry: Registry, stamp_fixtures: dict
) -> None:
    """A generation job has no Prompt Service prompt: the text rides as an inline
    prompt with a content-derived id, and the caller's parameters ride beside it."""
    import hashlib

    stamp = stamp_fixtures["provenance.generated-media.valid.json"]
    (contribution,) = stamp["contributions"]
    inline = contribution["inlinePrompt"]
    assert "prompt" not in contribution
    assert inline["id"] == "sha256:" + hashlib.sha256(inline["text"].encode()).hexdigest()
    assert contribution["parameters"]["aspectRatio"] == "3:4"

    bad = json.loads(json.dumps(stamp))
    bad["contributions"][0]["inlinePrompt"]["id"] = "prompt-1"
    assert _errors(registry, bad), "an inline prompt id is a sha256 content id"

    nested = json.loads(json.dumps(stamp))
    nested["contributions"][0]["parameters"]["image"] = {"url": "https://example/presigned"}
    assert _errors(registry, nested), "parameters are scalars or scalar arrays, never objects"

    long_text = json.loads(json.dumps(stamp))
    long_text["contributions"][0]["inlinePrompt"]["text"] = "x" * 4097
    assert _errors(registry, long_text), "inline prompt text is capped at 4096 characters"
