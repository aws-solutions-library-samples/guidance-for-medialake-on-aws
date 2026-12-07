"""The two news-interview CONSUMERS chain off the producer's durable state — asserted.

`news-interview-extraction-pipeline` and `news-interview-lower-third-pipeline` are the
consumer half of the news persona lower-third graph with the diarization taken out. What
makes them consumers, and what this pins:

* they start on an ``asset-conditions-trigger`` waiting for ``speech.diarization``, a
  ``proxy/viewing`` video representation, AND ``text/transcript``;
* they sign the exact transcript id/version id in the trigger snapshot with presign-url,
  then load that managed JSON; the lower-third pipeline also reads frames from the pinned
  proxy (extract-lower-third-frames ``sourceRepresentationId`` / ``sourceVersionId``);
* they do not diarize, do not write the producer-owned ``audio.speaker-turns`` lane, and
  carry none of the m2cv6 state-machine variables;
* every ``{{nodes.<alias>.output.*}}`` reference names an ancestor (map processors
  inherit their map's ancestry), and every pinned node version and edge handle exists.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
import yaml

_REPO = Path(__file__).resolve().parents[3]
_PIPELINES = _REPO / "extensions/templates/resources/pipelines"
_NODES = _REPO / "extensions/nodes"

CONSUMERS = ["news-interview-extraction-pipeline", "news-interview-lower-third-pipeline"]
VERSIONS = {
    "news-interview-extraction-pipeline": "1.0.0",
    "news-interview-lower-third-pipeline": "1.0.0",
}
_REF = re.compile(r"\{\{\s*nodes\.([a-zA-Z0-9_]+)\.output\.")


def _body(resource: str) -> dict:
    return json.loads((_PIPELINES / resource / VERSIONS[resource] / "body.json").read_text())


def _manifest(resource: str) -> dict:
    return yaml.safe_load(
        (_PIPELINES / resource / VERSIONS[resource] / "manifest.yaml").read_text()
    )


def _by_alias(body: dict) -> dict[str, dict]:
    return {n["alias"]: n for n in body["nodes"]}


def _ancestors(body: dict) -> dict[str, set[str]]:
    parents: dict[str, set[str]] = {n["instanceId"]: set() for n in body["nodes"]}
    for e in body["edges"]:
        parents[e["target"]].add(e["source"])
    for n in body["nodes"]:
        if n["nodeType"] == "map-items":
            processor = (n["configuration"].get("processor") or {}).get("node_instance_id")
            if processor in parents:
                parents[processor].add(n["instanceId"])
    memo: dict[str, set[str]] = {}

    def walk(node: str) -> set[str]:
        if node in memo:
            return memo[node]
        acc: set[str] = set()
        for p in parents[node]:
            acc.add(p)
            acc |= walk(p)
        memo[node] = acc
        return acc

    for node in parents:
        walk(node)
    return memo


def _refs_in(value) -> set[str]:
    if isinstance(value, str):
        return set(_REF.findall(value))
    if isinstance(value, dict):
        return set().union(*(_refs_in(v) for v in value.values())) if value else set()
    if isinstance(value, list):
        return set().union(*(_refs_in(v) for v in value)) if value else set()
    return set()


@pytest.mark.parametrize("resource", CONSUMERS)
class TestTheConsumerContract:
    def test_the_only_trigger_is_the_compound_on_proxy_and_speech_diarization(self, resource):
        body = _body(resource)
        triggers = [n for n in body["nodes"] if n["category"] == "trigger"]
        assert [t["nodeType"] for t in triggers] == ["asset-conditions-trigger"]
        conds = {c["id"]: c for c in triggers[0]["configuration"]["conditions"]}
        assert conds["proxy"]["kind"] == "representation"
        assert conds["proxy"]["purposes"] == ["proxy/viewing"]
        assert conds["proxy"]["componentKinds"] == ["video"]
        assert conds["transcript"] == {
            "id": "transcript",
            "kind": "representation",
            "purposes": ["text/transcript"],
            "componentKinds": ["text"],
        }
        assert conds["diar"] == {
            "id": "diar",
            "kind": "metadata",
            "namespace": "speech.diarization",
        }

    def test_the_transcript_read_is_pinned_to_the_triggering_version(self, resource):
        body = _body(resource)
        presign = _by_alias(body)["resolve_transcript"]
        assert presign["version"] == "1.0.0"
        cfg = presign["configuration"]
        assert cfg["purpose"] == "text/transcript"
        assert cfg["representationId"] == (
            "{{nodes.asset_ready.output.conditions.transcript.representationId}}"
        )
        # Pinned by version id, never "current".
        assert cfg["representationVersionId"] == (
            "{{nodes.asset_ready.output.conditions.transcript.versionId}}"
        )
        load = _by_alias(body)["load_output"]
        assert load["version"] == "1.0.0"
        assert load["configuration"]["sourceUri"] == "{{nodes.resolve_transcript.output.uri}}"

    def test_it_neither_diarizes_nor_writes_the_producers_lane(self, resource):
        body = _body(resource)
        types = {n["nodeType"] for n in body["nodes"]}
        assert not types & {
            "audio-normalize",
            "diarize-segment",
            "transcribe-speech",
            "cluster-speakers",
            "build-diarization-output",
            "external-sfn-step",
        }
        for n in body["nodes"]:
            cfg = n["configuration"]
            assert cfg.get("segmentsNamespace") != "audio.speaker-turns", n["alias"]
            assert cfg.get("namespace") != "diarization", n["alias"]
            assert cfg.get("metadataNamespace") != "diarization", n["alias"]

    def test_the_interview_lane_is_still_written(self, resource):
        lanes = [
            n["configuration"]["segmentsNamespace"]
            for n in _body(resource)["nodes"]
            if n["nodeType"] == "update-asset-metadata"
            and n["configuration"].get("grain") == "segments"
        ]
        expected = {
            "news-interview-extraction-pipeline": ["editorial.interviews"],
            "news-interview-lower-third-pipeline": ["${lower_third_interview_lane}"],
        }[resource]
        assert lanes == expected

    def test_no_reference_to_the_legacy_trigger_alias_survives(self, resource):
        assert "proxy_registered" not in json.dumps(_body(resource))

    def test_every_node_reference_names_an_ancestor(self, resource):
        body = _body(resource)
        nodes = _by_alias(body)
        ids = {n["alias"]: n["instanceId"] for n in body["nodes"]}
        anc = _ancestors(body)
        for node in body["nodes"]:
            for alias in _refs_in(node["configuration"]):
                assert alias in nodes, f"{node['alias']} references unknown alias {alias!r}"
                assert ids[alias] in anc[node["instanceId"]], (
                    f"{node['alias']} references {alias}, which is not upstream of it"
                )

    def test_every_pinned_version_and_handle_exists(self, resource):
        body = _body(resource)
        nodes = {n["instanceId"]: n for n in body["nodes"]}
        for n in body["nodes"]:
            assert (_NODES / n["nodeType"] / n["version"] / "node-manifest.json").exists(), (
                f"{n['alias']}: {n['nodeType']}@{n['version']} is not shipped"
            )

        def handles(node: dict, side: str) -> set[str]:
            m = json.loads(
                (_NODES / node["nodeType"] / node["version"] / "node-manifest.json").read_text()
            )
            names = {h["name"] for h in m.get("connections", {}).get(side, [])}
            dyn = m.get("connections", {}).get("dynamic_outputs") or m.get("dynamic_outputs")
            if side == "outputs" and dyn and dyn.get("enabled"):
                names.add("*")
            return names

        for e in body["edges"]:
            outs = handles(nodes[e["source"]], "outputs")
            ins = handles(nodes[e["target"]], "inputs")
            assert e["sourceHandle"] in outs or "*" in outs, e
            assert e["targetHandle"] in ins or "*" in ins, e

    def test_the_manifest_carries_no_m2cv6_variables_and_depends_on_the_producer(self, resource):
        spec = _manifest(resource)["spec"]
        # Per-resource display-name variables: two pipelines in one suite may not share
        # one (TEMPLATE-004), and every suite carries the producer too.
        expected = {
            "news-interview-extraction-pipeline": ["interview_pipeline_name"],
            "news-interview-lower-third-pipeline": [
                "lower_third_pipeline_name",
                "lower_third_interview_lane",
                "lower_third_publish_mode",
                "lower_third_producer_label",
                "lower_third_model_id",
                # Whether each interview and participant gets a summary description.
                "lower_third_interview_summaries",
            ],
        }[resource]
        assert [v["name"] for v in spec["variables"]] == expected
        assert re.fullmatch(r"[a-zA-Z0-9][a-zA-Z0-9_-]*", spec["variables"][0]["default"])
        deps = {(d["type"], d["target"]) for d in spec["dependencies"]}
        assert ("depends_on", "native-diarization-pipeline") in deps
        assert ("references", "dialogue-interview-extraction-prompt") in deps

    def test_downstream_of_the_transcript_keeps_the_interview_graph(self, resource):
        """Later releases may evolve configuration, but retain the extraction graph."""
        mine = _by_alias(_body(resource))
        required = {
            "analyze_text",
            "wait_analysis",
            "analyze_collect",
            "normalize_partition",
            "map_items",
            "interview_segments",
            "collect_entities",
            "materialize_graph",
        }
        assert required <= set(mine)
        prompt = mine["analyze_text"]["configuration"]["prompt"]
        assert prompt["promptId"] == "{{ref:prompt.dialogue.extraction}}"


class TestTheLowerThirdConsumerPinsTheProxy:
    def test_frames_are_read_from_the_pinned_representation(self):
        ef = _by_alias(_body("news-interview-lower-third-pipeline"))["extract_frames"]
        assert ef["version"] == "1.0.0"
        cfg = ef["configuration"]
        assert cfg["sourceRepresentationId"] == (
            "{{nodes.asset_ready.output.conditions.proxy.representationId}}"
        )
        assert cfg["sourceVersionId"] == ("{{nodes.asset_ready.output.conditions.proxy.versionId}}")

    def test_the_lower_third_branch_is_present_here_and_absent_in_the_extraction_pipeline(self):
        lt = {n["nodeType"] for n in _body("news-interview-lower-third-pipeline")["nodes"]}
        ie = {n["nodeType"] for n in _body("news-interview-extraction-pipeline")["nodes"]}
        branch = {
            "extract-lower-third-frames",
            "analyze-image",
            "read-lower-thirds",
            "merge-onscreen-names",
        }
        assert branch <= lt
        assert not branch & ie

    def test_the_extraction_pipeline_collects_no_on_screen_speakers(self):
        """Without the lower-third branch there are no on_screen_speakers to collect;
        the collect/materialise configs drop exactly that and nothing else."""
        ie = _by_alias(_body("news-interview-extraction-pipeline"))
        keys = [c["key"] for c in ie["collect_entities"]["configuration"]["collect"]]
        assert "onScreenSpeaker" not in keys and "persona" in keys
        eaches = [e.get("each") for e in ie["materialize_graph"]["configuration"]["edges"]]
        assert "on_screen_speakers" not in eaches and "participants" in eaches
