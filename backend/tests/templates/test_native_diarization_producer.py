"""native-diarization-pipeline — Transcription & Diarization contract.

The decomposition makes this
graph the one place diarization happens; consumers chain off what it lands. So the
things a consumer will pin are asserted here as invariants of the shipped body, not
left to a deploy in some account:

* the namespace it writes is ``speech.diarization`` — never ``diarization``, which
  the three legacy m2cv6 templates write and a consumer must not fire on;
* the ``analysis/speech`` derivative is REGISTERED under audio-normalize's
  deterministic id with exact lineage, and the master is not published;
* the ``audio.speaker-turns`` lane is fed straight from ``build_output.segments``;
* ``build_output`` receives the segmenter's ``speech_regions`` as a reference, so the
  turn-edge snap is actually live — without it the snap self-disables and the run
  still succeeds, just with the old miss term;
* the namespace write is downstream of BOTH the registration and the lane, so its
  event means "everything a consumer pins exists" (ordering is
  by dependency, not position);
* every ``{{nodes.<alias>.output.*}}`` reference names an ANCESTOR of the node
  that carries it — a reference to a sibling or a descendant resolves to nothing
  at runtime and the run dies several nodes later with no attribution;
* every pinned node version exists in ``extensions/nodes``.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml

_REPO = Path(__file__).resolve().parents[3]
_TEMPLATE = _REPO / "extensions/templates/resources/pipelines/native-diarization-pipeline/1.0.0"
_NODES = _REPO / "extensions/nodes"

_REF = re.compile(r"\{\{\s*nodes\.([a-zA-Z0-9_]+)\.output\.")


@pytest.fixture(scope="module")
def body() -> dict:
    return json.loads((_TEMPLATE / "body.json").read_text())


@pytest.fixture(scope="module")
def manifest() -> dict:
    return yaml.safe_load((_TEMPLATE / "manifest.yaml").read_text())


def _by_alias(body: dict) -> dict[str, dict]:
    return {n["alias"]: n for n in body["nodes"]}


def _ancestors(body: dict) -> dict[str, set[str]]:
    """instance_id -> every instance_id reachable upstream through the edges.

    A ``map-items`` PROCESSOR is not wired by an edge — the map names it in
    ``processor.node_instance_id`` — but it runs inside the map, after everything
    the map depends on, so it inherits the map's ancestors (plus the map itself).
    """
    parents: dict[str, set[str]] = {n["instanceId"]: set() for n in body["nodes"]}
    for e in body["edges"]:
        parents[e["target"]].add(e["source"])
    for n in body["nodes"]:
        if n["nodeType"] == "map-items":
            processor = (n["configuration"].get("processor") or {}).get("node_instance_id")
            if processor in parents:
                parents[processor].add(n["instanceId"])
    out: dict[str, set[str]] = {}

    def walk(node: str) -> set[str]:
        if node in out:
            return out[node]
        acc: set[str] = set()
        for p in parents[node]:
            acc.add(p)
            acc |= walk(p)
        out[node] = acc
        return acc

    for node in parents:
        walk(node)
    return out


def _refs_in(value) -> set[str]:
    if isinstance(value, str):
        return set(_REF.findall(value))
    if isinstance(value, dict):
        return set().union(*(_refs_in(v) for v in value.values())) if value else set()
    if isinstance(value, list):
        return set().union(*(_refs_in(v) for v in value)) if value else set()
    return set()


# ---------------------------------------------------------------------------
# The contract consumers pin
# ---------------------------------------------------------------------------


class TestWhatItLands:
    def test_the_namespace_is_speech_diarization_not_the_legacy_one(self, body):
        writes = [
            n["configuration"]
            for n in body["nodes"]
            if n["nodeType"] == "update-asset-metadata"
            and n["configuration"].get("grain") == "asset"
        ]
        assert [w["namespace"] for w in writes] == ["speech.diarization"]
        legacy = [n for n in body["nodes"] if json.dumps(n["configuration"]).count('"diarization"')]
        assert not legacy, "the legacy `diarization` namespace belongs to the m2cv6 templates"

    def test_the_lane_is_fed_from_build_output_segments(self, body):
        nodes = _by_alias(body)
        lane = nodes["speaker_turns"]["configuration"]
        assert lane["grain"] == "segments"
        assert lane["segmentsNamespace"] == "audio.speaker-turns"
        assert lane["itemsSourcePath"] == "segments"
        # Its primary input IS build_output — no load-output round trip.
        feeders = [
            e["source"]
            for e in body["edges"]
            if e["target"] == "n_speaker_turns" and e["targetHandle"] == "upstream_result"
        ]
        assert feeders == ["n_build_output"]
        assert not any(n["nodeType"] == "load-output" for n in body["nodes"])

    def test_the_speech_derivative_is_registered_with_exact_identity_and_lineage(self, body):
        nodes = _by_alias(body)
        reg = nodes["register_asr"]
        assert reg["nodeType"] == "representation-register" and reg["version"] == "1.0.0"
        cfg = reg["configuration"]
        assert cfg["mode"] == "derive"
        assert cfg["outputPurposes"] == ["analysis/speech"]
        assert cfg["outputRepresentationId"] == (
            "{{nodes.audio_normalize.output.asr_derivative.representation_id}}"
        )
        assert cfg["derivedFromRepresentationId"] == (
            "{{nodes.resolve_audio.output.representation_id}}"
        )
        # Lineage is pinned by version id.
        assert cfg["derivedFromRepresentationVersionId"] == (
            "{{nodes.resolve_audio.output.version_id}}"
        )
        assert (
            cfg["outputComponents"] == "{{nodes.audio_normalize.output.asr_derivative.components}}"
        )

    def test_audio_normalize_runs_asr_only_with_reuse_and_lineage(self, body):
        an = _by_alias(body)["audio_normalize"]
        assert an["version"] == "1.0.0"
        cfg = an["configuration"]
        assert cfg["emit_asr_derivative"] is True
        assert cfg["emit_analysis_master"] is False
        assert cfg["reuse_existing_asr"] is True
        assert cfg["source_uri"] == "{{nodes.resolve_audio.output.uri}}"
        assert cfg["source_representation_id"] == "{{nodes.resolve_audio.output.representation_id}}"
        # Nothing reads the (unpublished) master any more.
        assert not any(
            "output.normalized." in json.dumps(n["configuration"]) for n in body["nodes"]
        )
        assert "speaker_channels" not in _by_alias(body)

    def test_presign_reads_only_the_analysis_wav(self, body):
        """The WAV the Analysis Audio Pipeline makes, with no fallback to another source."""
        pr = _by_alias(body)["resolve_audio"]
        assert pr["nodeType"] == "presign-url" and pr["version"] == "1.0.0"
        assert pr["configuration"]["purpose"] == "analysis/audio"
        assert pr["configuration"]["fallbackPurposes"] == []

    def test_build_output_publishes_managed_caption_and_transcript(self, body):
        bo = _by_alias(body)["build_output"]
        assert bo["version"] == "1.0.0"
        assert bo["configuration"]["emitVtt"] is True
        assert bo["configuration"]["emitSpeakerSidecar"] is False
        assert bo["configuration"]["publishManagedOutputs"] is True
        # Off resolve_audio, not a trigger: either of the two triggers may start a run.
        assert bo["configuration"]["assetId"] == "{{nodes.resolve_audio.output.asset_id}}"
        assert bo["configuration"]["speechRepresentationId"] == (
            "{{nodes.register_asr.output.representation_id}}"
        )
        assert "producerVersion" not in bo["configuration"]
        assert "modelIds" not in bo["configuration"]

    def test_the_snap_reaches_the_segmenters_speech_regions(self, body):
        """The region list must arrive as a REFERENCE, or the snap silently does nothing.

        ``snapToSpeechRegions`` defaults on, but the handler resolves
        ``speechRegionsPath`` against its own primary input — which is Cluster
        Speakers' output and carries no regions. With no ``speechRegions``
        reference the node logs ``SNAP_SKIPPED_NO_SPEECH_REGIONS`` and emits the
        older tight boundaries: a SUCCESSFUL run, a valid transcript, and pooled
        DER back at 25.13% instead of 18.67% (the miss term alone 13.73% against
        5.92%). Nothing else in the pipeline is red, so only this assertion
        distinguishes the two.

        ``segment`` is the FOLD of the chunked VAD map (``n_map_vad`` feeds its
        ``job`` handle), so its regions are on the ASSET timeline — the same frame
        of reference as the turns being snapped, and the same node the duration
        already comes from.
        """
        bo = _by_alias(body)["build_output"]["configuration"]
        assert bo["speechRegions"] == "{{nodes.segment.output.speech_regions}}"
        assert bo.get("snapToSpeechRegions", True) is True

    def test_the_namespace_carries_only_the_completion_summary(self, body):
        meta = _by_alias(body)["diarization_meta"]["configuration"]["metadata"]
        assert meta == {
            "status": "completed",
            "language": "{{nodes.build_output.output.language}}",
            "speaker_count": "{{nodes.build_output.output.num_global_speakers}}",
            "sentence_count": "{{nodes.build_output.output.num_sentences}}",
            "caption_representation_id": ("{{nodes.register_caption.output.representation_id}}"),
            "caption_representation_version": "{{nodes.register_caption.output.version_id}}",
            "transcript_representation_id": (
                "{{nodes.register_transcript.output.representation_id}}"
            ),
            "transcript_representation_version": (
                "{{nodes.register_transcript.output.version_id}}"
            ),
            "speaker_turns_version": ("{{nodes.speaker_turns.output.segments_written.version}}"),
        }
        assert not {
            "output_bucket",
            "output_prefix",
            "transcript_key",
            "speech_representation_id",
            "source_representation_id",
        } & set(meta)

    def test_text_outputs_are_registered_with_exact_purpose_lineage_and_embedded_summary(
        self, body
    ):
        nodes = _by_alias(body)
        expected = {
            "register_caption": ("text/caption", "caption"),
            "register_transcript": ("text/transcript", "transcript"),
        }
        for alias, (purpose, output_name) in expected.items():
            node = nodes[alias]
            assert node["nodeType"] == "representation-register"
            assert node["version"] == "1.0.0"
            cfg = node["configuration"]
            assert cfg["outputPurposes"] == [purpose]
            assert cfg["outputStructure"] == "single_file"
            assert cfg["derivedFromRepresentationId"] == (
                "{{nodes.register_asr.output.representation_id}}"
            )
            assert cfg["derivedFromRepresentationVersionId"] == (
                "{{nodes.register_asr.output.version_id}}"
            )
            assert cfg["requirePendingTagClear"] is True
            assert cfg["outputRepresentationId"] == (
                f"{{{{nodes.build_output.output.{output_name}.representation_id}}}}"
            )
            assert cfg["outputComponents"] == (
                f"{{{{nodes.build_output.output.{output_name}.components}}}}"
            )
            assert cfg["embedStandard"] == "transcription"
            assert cfg["embeddedMetadata"] == (
                f"{{{{nodes.build_output.output.{output_name}.embedded_metadata}}}}"
            )


# ---------------------------------------------------------------------------
# Ordering is by dependency
# ---------------------------------------------------------------------------


class TestDagOrdering:
    def test_the_namespace_write_fans_in_lane_and_both_text_registrations(self, body):
        anc = _ancestors(body)["n_diarization_meta"]
        assert {
            "n_register_asr",
            "n_speaker_turns",
            "n_register_caption",
            "n_register_transcript",
            "n_build_output",
            "n_audio_normalize",
        } <= anc

    def test_every_node_reference_names_an_ancestor(self, body):
        """A reference to a sibling or descendant resolves to nothing at runtime."""
        nodes = _by_alias(body)
        ids = {n["alias"]: n["instanceId"] for n in body["nodes"]}
        anc = _ancestors(body)
        for node in body["nodes"]:
            for alias in _refs_in(node["configuration"]):
                assert alias in nodes, f"{node['alias']} references unknown alias {alias!r}"
                assert ids[alias] in anc[node["instanceId"]], (
                    f"{node['alias']} references {alias}, which is not upstream of it"
                )

    def test_every_edge_names_real_nodes_and_is_acyclic(self, body):
        ids = {n["instanceId"] for n in body["nodes"]}
        for e in body["edges"]:
            assert e["source"] in ids and e["target"] in ids, e
        anc = _ancestors(body)
        for node, ups in anc.items():
            assert node not in ups, f"cycle through {node}"

    def test_it_starts_by_hand_or_on_the_analysis_wav(self, body):
        """Manual first: the worker writes the first trigger's output and the run pickers
        list only a pipeline with a manual trigger."""
        triggers = [n for n in body["nodes"] if n["category"] == "trigger"]
        assert [t["nodeType"] for t in triggers] == [
            "manual-trigger",
            "representation-registered-trigger",
        ]
        assert triggers[1]["configuration"]["representation_types"] == ["analysis/audio"]


# ---------------------------------------------------------------------------
# Every pinned version ships
# ---------------------------------------------------------------------------


class TestPinnedVersionsExist:
    def test_every_node_version_has_a_manifest(self, body):
        for n in body["nodes"]:
            manifest = _NODES / n["nodeType"] / n["version"] / "node-manifest.json"
            assert manifest.exists(), f"{n['alias']}: {n['nodeType']}@{n['version']} is not shipped"

    def test_every_edge_handle_exists_on_its_node(self, body):
        nodes = {n["instanceId"]: n for n in body["nodes"]}

        def handles(node: dict, side: str) -> set[str]:
            m = json.loads(
                (_NODES / node["nodeType"] / node["version"] / "node-manifest.json").read_text()
            )
            names = {h["name"] for h in m.get("connections", {}).get(side, [])}
            dyn = m.get("dynamic_outputs") or m.get("connections", {}).get("dynamic_outputs")
            if side == "outputs" and dyn and dyn.get("enabled"):
                names.add("*")
            return names

        for e in body["edges"]:
            outs = handles(nodes[e["source"]], "outputs")
            ins = handles(nodes[e["target"]], "inputs")
            assert e["sourceHandle"] in outs or "*" in outs, e
            assert e["targetHandle"] in ins or "*" in ins, e

    def test_the_manifest_declares_this_version_and_its_variables(self, manifest):
        """The display name, plus the two word-alignment batching knobs."""
        spec = manifest["spec"]
        assert spec["declared_version"] == "1.0.0"
        assert spec["source"]["repo_path"].endswith("/native-diarization-pipeline/1.0.0")
        assert [v["name"] for v in spec["variables"]] == [
            "diarization_pipeline_name",
            "alignment_batch_seconds",
            "alignment_max_concurrency",
        ]
        assert re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", spec["variables"][0]["default"])
