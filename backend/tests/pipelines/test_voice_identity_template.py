"""The shipped `voice-identity-pipeline` template.

Deliberately NOT folded into `test_person_identity_templates.py`'s `TEMPLATES` list: every
entry there is a FACE pipeline, and that file's assertions are face-shaped — a persistent
face collection, and a `map-items` fan-out chunked the way the face nodes need. The voice
pipeline has neither. Forcing it in would mean either weakening those assertions or
skipping half of them, and both make the face suite say less.

What matters about THIS template is different, and it is what this file pins:

* **The transcription model must diarize.** This is the trap the whole template lives with.
  Speaker labels are the only input to voice binding, support is per-endpoint, and a
  chunk-shaped endpoint (wizper, Whisper) returns a perfectly good transcript with every
  speaker null rather than an error. A default of `fal/fal-ai/wizper` — which is what the
  shipped `default-transcription-pipeline` uses — would produce an empty lane on every run
  and look like a bug in the identity chain.
* **`diarize` must actually be requested**, and on a node version that HAS the field. A
  pinned version without it would drop it silently, because an unknown configuration key
  is not an error.
* **The join must target the voice lane**, not the face lane's defaults.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
import yaml

_REPO_ROOT = Path(__file__).resolve().parents[3]
_PIPELINES = _REPO_ROOT / "extensions" / "templates" / "resources" / "pipelines"
_NODES = _REPO_ROOT / "extensions" / "nodes"

TEMPLATE_ID = "voice-identity-pipeline"
VERSION = "1.0.0"

#: Endpoints that do NOT label speakers. Chunk-shaped responses carry no speaker field at
#: all, so `diarize` is accepted and ignored. Spelled out so the guard names the cause.
_NON_DIARIZING = ("wizper", "whisper")


@pytest.fixture(scope="module")
def body() -> dict[str, Any]:
    return json.loads((_PIPELINES / TEMPLATE_ID / VERSION / "body.json").read_text())


@pytest.fixture(scope="module")
def manifest() -> dict[str, Any]:
    return yaml.safe_load((_PIPELINES / TEMPLATE_ID / VERSION / "manifest.yaml").read_text())


def _node(body: dict[str, Any], instance_id: str) -> dict[str, Any]:
    for node in body["nodes"]:
        if node["instanceId"] == instance_id:
            return node
    raise AssertionError(f"no node {instance_id!r} in {TEMPLATE_ID}")


def _variable(manifest: dict[str, Any], name: str) -> dict[str, Any]:
    for decl in manifest["spec"]["variables"]:
        if decl["name"] == name:
            return decl
    raise AssertionError(f"no variable {name!r} declared")


class TestTheGraphIsWellFormed:
    def test_every_edge_names_real_nodes(self, body):
        ids = {n["instanceId"] for n in body["nodes"]}
        for edge in body["edges"]:
            assert edge["source"] in ids, edge
            assert edge["target"] in ids, edge

    def test_edge_ids_are_unique(self, body):
        ids = [e["id"] for e in body["edges"]]
        assert len(ids) == len(set(ids))

    def test_every_handle_exists_on_the_node_it_names(self, body):
        """A mistyped handle does not fail at import; it fails at run, mid-pipeline."""
        for edge in body["edges"]:
            source = _node(body, edge["source"])
            target = _node(body, edge["target"])
            src_manifest = json.loads(
                (_NODES / source["nodeType"] / source["version"] / "node-manifest.json").read_text()
            )
            tgt_manifest = json.loads(
                (_NODES / target["nodeType"] / target["version"] / "node-manifest.json").read_text()
            )
            outputs = {c["name"] for c in src_manifest["connections"]["outputs"]}
            inputs = {c["name"] for c in tgt_manifest["connections"]["inputs"]}
            assert edge["sourceHandle"] in outputs, (
                f"{source['nodeType']} has no output {edge['sourceHandle']!r}: {sorted(outputs)}"
            )
            assert edge["targetHandle"] in inputs, (
                f"{target['nodeType']} has no input {edge['targetHandle']!r}: {sorted(inputs)}"
            )

    def test_the_chain_reaches_the_lane_write(self, body):
        """trigger → … → publish speaker-turns, with no orphan in between."""
        edges = {(e["source"], e["target"]) for e in body["edges"]}
        for pair in (
            ("n_trigger", "n_presign"),
            ("n_presign", "n_transcribe"),
            ("n_transcribe", "n_speaker_identify"),
            ("n_extract_names", "n_speaker_identify"),
            ("n_speaker_identify", "n_identify"),
            ("n_transcribe", "n_identify"),
            ("n_identify", "n_write_turns"),
        ):
            assert pair in edges, pair


class TestDiarizationIsRequestedOnAModelThatCanDoIt:
    """The trap. Without this, the pipeline runs green and writes nothing."""

    def test_diarize_is_on(self, body):
        assert _node(body, "n_transcribe")["configuration"]["diarize"] is True

    def test_the_transcribe_node_version_has_the_diarize_field(self, body):
        """A version regression would drop the flag SILENTLY.

        An unknown configuration key is not an error, so pinning a version without the field
        would send a request with no diarization and produce an empty lane with nothing to
        look at.
        """
        version = _node(body, "n_transcribe")["version"]
        node_manifest = json.loads(
            (_NODES / "transcribe-audio" / version / "node-manifest.json").read_text()
        )
        fields = {f["name"] for f in node_manifest["parameters"]}
        assert "diarize" in fields, f"transcribe-audio {version} has no `diarize` field"
        assert "maxSpeakers" in fields

    def test_the_default_model_is_not_a_chunk_shaped_endpoint(self, manifest):
        """`fal/fal-ai/wizper` is the shipped transcription default and returns NO speakers.

        Defaulting to it here would make every run produce an empty speaker-turns lane
        while reporting success — the exact silent no-op this template was held back for
        until diarization became requestable.
        """
        default = str(_variable(manifest, "transcription_model")["default"]).lower()
        for banned in _NON_DIARIZING:
            assert banned not in default, (
                f"default transcription model {default!r} contains {banned!r}, which does "
                "not label speakers"
            )

    def test_the_default_model_is_a_word_shaped_endpoint(self, manifest):
        default = str(_variable(manifest, "transcription_model")["default"]).lower()
        assert "elevenlabs" in default

    def test_the_speaker_hint_is_optional_and_defaults_to_unset(self, manifest):
        """A hint must never become a constraint: an interview with three voices must not
        be forced into two by a template default."""
        decl = _variable(manifest, "expected_speakers")
        assert decl["required"] is False
        assert decl["default"] == ""


class TestTheJoinTargetsTheVoiceLane:
    def test_the_join_key_is_the_provider_speaker_label(self, body):
        """`appearance-identify` defaults to `clusterId` — the FACE lane's key."""
        assert _node(body, "n_identify")["configuration"]["joinKey"] == "speaker"

    def test_the_namespace_is_the_speaker_turn_lane(self, body):
        assert (
            _node(body, "n_identify")["configuration"]["segmentsNamespace"] == "audio.speaker-turns"
        )

    def test_the_lane_write_agrees_with_the_join(self, body):
        """Two places name the lane, and disagreeing would write rows nobody reads."""
        assert (
            _node(body, "n_write_turns")["configuration"]["segmentsNamespace"]
            == _node(body, "n_identify")["configuration"]["segmentsNamespace"]
        )

    def test_the_transcript_lane_is_published_separately(self, body):
        """The template keeps them apart: what was said, and who said it."""
        assert (
            _node(body, "n_write_transcript")["configuration"]["segmentsNamespace"]
            == "audio.transcript"
        )

    def test_the_lane_write_consumes_the_joined_artifact(self, body):
        """Not the raw transcript — that would publish turns with no personId."""
        source = _node(body, "n_write_turns")["configuration"]["itemsSourceUri"]
        assert "voice_identify" in source


class TestWhatIsDeliberatelyAbsent:
    def test_there_is_no_blocking_review_step(self, body):
        """Documented as deliberate: a review here would make every run wait on a human.

        Blocking review lives in `person-identity-review-pipeline`, which is written
        against a queue rather than one asset.
        """
        assert not any(n["nodeType"] == "identity-review" for n in body["nodes"])

    def test_review_mode_does_not_offer_required(self, manifest):
        """Offering it would deploy a pipeline that waits for a decision the graph cannot
        produce — the same defect `face-resolve` refuses `required` to avoid."""
        enum = _variable(manifest, "review_mode")["validation"]["enum"]
        assert "required" not in enum
        assert set(enum) == {"confidence", "off"}

    def test_no_voiceprint_or_collection_node_is_present(self, body):
        """Voice enrolment is a non-goal: binding is evidence-based, so there is
        no voice collection and nothing biometric to store."""
        types = {n["nodeType"] for n in body["nodes"]}
        assert "face-suggest" not in types
        assert "face-resolve" not in types


class TestTheManifestDeclaresWhatItShips:
    def test_the_resource_id_matches_the_directory(self, manifest):
        assert manifest["metadata"]["standalone_resource_id"] == TEMPLATE_ID

    def test_the_declared_version_matches_the_directory(self, manifest):
        assert str(manifest["spec"]["declared_version"]) == VERSION

    def test_the_pipeline_name_variable_is_package_scoped(self, manifest):
        """A bare `pipeline_name` collides across a package: variables are PACKAGE-scoped,
        so all but the first pipeline fail PIPE_003 duplicate-name."""
        decl = _variable(manifest, "voice_pipeline_name")
        assert decl["substitute_into"] == "display_name"

    def test_the_model_choice_warns_that_the_model_must_diarize(self, manifest):
        """An operator who picks wizper gets an empty lane; the field where the model is
        chosen has to say so, because nothing in the run output looks like a failure."""
        text = _variable(manifest, "transcription_model")["description"].lower()
        assert "labels speakers" in text
        assert "wizper" in text

    def test_the_source_path_points_at_this_directory(self, manifest):
        assert manifest["spec"]["source"]["repo_path"].endswith(f"{TEMPLATE_ID}/{VERSION}")
