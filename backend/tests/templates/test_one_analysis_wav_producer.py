"""One analysis WAV per asset: one template makes it, every other template reads it.

The analysis WAV
(`analysis/audio`, 48 kHz 16-bit stereo PCM) used to be decoded and registered by nine
templates on every run. The rule the user set is that pipelines do not make their own: the
Analysis Audio Pipeline makes it once per asset, and everything else references it. These are
invariants of the shipped bodies, so a template that starts making its own WAV again fails
here rather than in an account.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest

_REPO = Path(__file__).resolve().parents[3]
_PIPELINES = _REPO / "extensions/templates/resources/pipelines"
_NODES = _REPO / "extensions/nodes"

_REF = re.compile(r"\{\{\s*nodes\.([a-zA-Z0-9_]+)\.output\.")

PRODUCER = "analysis-audio-pipeline"
WAV = "analysis/audio"


def _semver(name: str) -> tuple[int, ...]:
    return tuple(int(part) for part in name.split("."))


def _latest(template: str) -> Path:
    versions = [p for p in (_PIPELINES / template).iterdir() if (p / "body.json").is_file()]
    return max(versions, key=lambda p: _semver(p.name))


def _latest_bodies() -> list[tuple[str, str, dict]]:
    out = []
    for entry in sorted(p for p in _PIPELINES.iterdir() if p.is_dir()):
        if not any((v / "body.json").is_file() for v in entry.iterdir() if v.is_dir()):
            continue
        latest = _latest(entry.name)
        out.append((entry.name, latest.name, json.loads((latest / "body.json").read_text())))
    return out


def _body(template: str, version: str) -> dict:
    return json.loads((_PIPELINES / template / version / "body.json").read_text())


def _by_alias(body: dict) -> dict[str, dict]:
    return {n["alias"]: n for n in body["nodes"]}


def _registered_purposes(node: dict) -> list[str]:
    cfg = node.get("configuration") or {}
    return list(cfg.get("outputPurposes") or []) + list(cfg.get("addPurposes") or [])


def _refs_in(value) -> set[str]:
    return set(_REF.findall(json.dumps(value)))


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
        if node not in memo:
            acc: set[str] = set()
            for p in parents[node]:
                acc |= {p} | walk(p)
            memo[node] = acc
        return memo[node]

    return {n: walk(n) for n in parents}


_LATEST = _latest_bodies()

#: The analysis templates that read the producer's WAV instead of making their own, at the
#: version that ships. Content routing transcribes three windows of an escalated video; the
#: standalone news persona template runs its own native diarization. Each reader pins the
#: WAV by `versionId` through the representation version-id nodes.
READERS = {
    "content-routing-pipeline": "1.0.0",
    "music-compliance-pipeline": "1.0.0",
    "speaker-turns-pipeline": "1.0.0",
    "lyrics-alignment-pipeline": "1.0.0",
    "dialogue-music-effects-pipeline": "1.0.0",
    "audio-intelligence-pipeline": "1.0.0",
    "lyrics-aws-transcribe-pipeline": "1.0.0",
    "lyrics-full-mix-pipeline": "1.0.0",
    "lyrics-vad-segmentation-pipeline": "1.0.0",
    "news-persona-native-diarization-async-pipeline": "1.0.0",
}

NEWS_PERSONA = sorted(t for t in READERS if t.startswith("news-persona-native-diarization"))


# ---------------------------------------------------------------------------
# R1 — one producer
# ---------------------------------------------------------------------------


def test_only_the_analysis_audio_pipeline_registers_the_wav() -> None:
    producers = sorted(
        f"{name}/{version}:{node['alias']}"
        for name, version, body in _LATEST
        for node in body["nodes"]
        if node["nodeType"] == "representation-register" and WAV in _registered_purposes(node)
    )
    assert producers == [f"{PRODUCER}/{_latest(PRODUCER).name}:register_analysis"], producers


@pytest.mark.parametrize("template", sorted(READERS))
def test_the_reader_is_the_newest_version(template: str) -> None:
    """A later release must keep reading, not quietly go back to making its own."""
    assert _latest(template).name == READERS[template]


# ---------------------------------------------------------------------------
# R6 — no paid call without the WAV
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("template", sorted(READERS))
def test_every_reader_resolves_the_wav_with_no_fallback(template: str) -> None:
    body = _body(template, READERS[template])
    resolve = _by_alias(body)["resolve_audio"]
    cfg = resolve["configuration"]
    assert resolve["nodeType"] == "presign-url"
    assert cfg["purpose"] == WAV
    # A fallback would decode or send something other than the WAV — the very thing the
    # reader exists not to do — and would let a paid call run on an asset without one.
    assert cfg["fallbackPurposes"] == []
    assert cfg.get("failOnMissing", True) is True
    # Nothing upstream of resolve_audio but the trigger: it is the first step.
    ids = {n["instanceId"]: n for n in body["nodes"]}
    ups = _ancestors(body)[resolve["instanceId"]]
    assert all(ids[u].get("category") == "trigger" for u in ups), ups


@pytest.mark.parametrize("template", sorted(READERS))
def test_no_reader_publishes_or_registers_an_analysis_master(template: str) -> None:
    body = _body(template, READERS[template])
    for node in body["nodes"]:
        assert WAV not in _registered_purposes(node), node["alias"]
        if node["nodeType"] == "audio-normalize":
            # Only a 16 kHz copy may be made here; the 48 kHz master is the producer's.
            assert node["configuration"].get("emit_analysis_master") is False, node["alias"]
            assert node["configuration"].get("emit_asr_derivative") is True, node["alias"]


@pytest.mark.parametrize("template", sorted(READERS))
def test_no_reader_reads_a_master_it_no_longer_makes(template: str) -> None:
    """With `emit_analysis_master` off, Audio Normalize's `normalized` block is null, so a
    reference into it reaches its node as nothing. G15 cannot see that: the field is declared,
    because the same node does publish it when the master is on."""
    body = _body(template, READERS[template])
    masterless = {
        n["alias"]
        for n in body["nodes"]
        if n["nodeType"] == "audio-normalize"
        and (n.get("configuration") or {}).get("emit_analysis_master") is False
    }
    text = json.dumps([n.get("configuration") or {} for n in body["nodes"]])
    for alias in masterless:
        assert f"{{{{nodes.{alias}.output.normalized." not in text, f"{template}: {alias}"


@pytest.mark.parametrize("template", sorted(READERS))
def test_every_reader_reference_names_an_ancestor(template: str) -> None:
    body = _body(template, READERS[template])
    ids = {n["alias"]: n["instanceId"] for n in body["nodes"]}
    anc = _ancestors(body)
    for node in body["nodes"]:
        for alias in _refs_in(node.get("configuration") or {}):
            assert alias in ids, f"{template}: {node['alias']} references unknown {alias!r}"
            assert ids[alias] in anc[node["instanceId"]], (
                f"{template}: {node['alias']} references {alias}, which is not upstream of it"
            )


def test_a_reused_16k_copy_is_only_reused_from_the_same_wav() -> None:
    """`reuse_existing_asr` checks lineage only when a source representation is given; without
    one it would hand back whatever speech copy the asset has (the full mix for a vocal stem)."""
    for name, version, body in _LATEST:
        for node in body["nodes"]:
            cfg = node.get("configuration") or {}
            if (
                node["nodeType"] != "audio-normalize"
                or cfg.get("emit_analysis_master") is not False
            ):
                continue
            if cfg.get("reuse_existing_asr", True) and name in READERS:
                assert cfg.get("source_representation_id"), f"{name}/{version}:{node['alias']}"


# ---------------------------------------------------------------------------
# R2 / R3 / R4 — the producer
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def producer() -> dict:
    return json.loads((_latest(PRODUCER) / "body.json").read_text())


def test_the_producer_starts_by_hand_and_on_the_audio_proxy(producer) -> None:
    triggers = [n for n in producer["nodes"] if n.get("category") == "trigger"]
    assert [t["nodeType"] for t in triggers] == [
        # First: it is the trigger whose output the worker writes, and its presence keeps
        # the pipeline in the manual and bulk run pickers.
        "manual-trigger",
        "representation-registered-trigger",
    ]
    assert triggers[1]["configuration"]["representation_types"] == ["proxy/audio"]


def test_no_producer_config_names_a_trigger(producer) -> None:
    """Either trigger may start a run, so no step may read one trigger's output by name."""
    triggers = {n["alias"] for n in producer["nodes"] if n.get("category") == "trigger"}
    for node in producer["nodes"]:
        assert not (_refs_in(node.get("configuration") or {}) & triggers), node["alias"]
    resolve = _by_alias(producer)["resolve_audio"]
    # Blank, so presign-url reads the subject the trigger worker seeded for this entry node.
    assert not resolve["configuration"].get("assetId")


def test_the_decode_runs_on_fargate_inside_the_pipeline_timeout(producer) -> None:
    normalize = _by_alias(producer)["audio_normalize"]
    # The ECS Fargate line of Audio Normalize; the Lambda line is `audio-normalize`.
    assert normalize["nodeType"] == "audio-normalize-fargate"
    manifest = json.loads(
        (_NODES / normalize["nodeType"] / normalize["version"] / "node-manifest.json").read_text()
    )
    assert manifest["execution_pattern"] == "ecs_fargate"
    assert normalize["executionPattern"] == "ecs_fargate"
    cfg = normalize["configuration"]
    assert (cfg["sample_rate"], cfg["channels"]) == (48000, 2)
    assert producer["settings"]["timeout"] > cfg["timeout_seconds"]


# ---------------------------------------------------------------------------
# Content routing reads the WAV
# ---------------------------------------------------------------------------


def test_content_routing_starts_on_the_filmstrip_and_the_wav() -> None:
    body = _body("content-routing-pipeline", READERS["content-routing-pipeline"])
    triggers = [n for n in body["nodes"] if n.get("category") == "trigger"]
    automatic = [t for t in triggers if t["nodeType"] == "asset-conditions-trigger"]
    assert len(automatic) == 1
    # It can also be run by hand from the Asset Bin.
    assert {t["nodeType"] for t in triggers} - {"asset-conditions-trigger"} <= {"manual-trigger"}
    conditions = {c["id"]: c for c in automatic[0]["configuration"]["conditions"]}
    assert set(conditions) == {"filmstrip", "wav"}
    # The frames the first pass reads, and the WAV the escalation transcribes.
    assert conditions["filmstrip"]["purposes"] == ["still/filmstrip"]
    assert conditions["wav"]["purposes"] == [WAV]
    resolve = _by_alias(body)["resolve_audio"]["configuration"]
    assert resolve["representationId"] == (
        "{{nodes.asset_ready.output.conditions.wav.representationId}}"
    )
    assert (
        resolve["representationVersionId"]
        == "{{nodes.asset_ready.output.conditions.wav.versionId}}"
    )
    audio = _by_alias(body)["routing_audio"]["configuration"]
    assert audio["source_uri"] == "{{nodes.resolve_audio.output.uri}}"
    # The WAV's own format: the decode before the 16 kHz downmix is a no-op, so the copy is
    # byte-identical to the one Transcription & Diarization makes from the same WAV.
    assert (audio["sample_rate"], audio["channels"]) == (48000, 2)


# ---------------------------------------------------------------------------
# R5 — native transcription and diarization reads the WAV
# ---------------------------------------------------------------------------


def test_diarization_starts_on_the_wav_or_by_hand_and_reads_only_it() -> None:
    body = json.loads((_latest("native-diarization-pipeline") / "body.json").read_text())
    nodes = _by_alias(body)
    triggers = [n for n in body["nodes"] if n.get("category") == "trigger"]
    # Manual first, as in the producer: the worker writes the first trigger's output and
    # the run pickers list only a pipeline with a manual trigger.
    assert [t["nodeType"] for t in triggers] == [
        "manual-trigger",
        "representation-registered-trigger",
    ]
    assert triggers[1]["configuration"]["representation_types"] == [WAV]
    resolve = nodes["resolve_audio"]["configuration"]
    assert (resolve["purpose"], resolve["fallbackPurposes"]) == (WAV, [])
    normalize = nodes["audio_normalize"]["configuration"]
    assert normalize["emit_analysis_master"] is False
    assert normalize["emit_asr_derivative"] is True
    assert normalize["source_representation_id"] == (
        "{{nodes.resolve_audio.output.representation_id}}"
    )


def test_no_diarization_config_names_a_trigger() -> None:
    """Either trigger may start a run, so no step may read one trigger's output by name."""
    body = json.loads((_latest("native-diarization-pipeline") / "body.json").read_text())
    triggers = {n["alias"] for n in body["nodes"] if n.get("category") == "trigger"}
    for node in body["nodes"]:
        assert not (_refs_in(node.get("configuration") or {}) & triggers), node["alias"]
    # Blank, so presign-url reads the subject the trigger worker seeded for this entry node.
    assert "assetId" not in _by_alias(body)["resolve_audio"]["configuration"]


# ---------------------------------------------------------------------------
# The standalone news persona templates read the WAV too
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("template", NEWS_PERSONA)
def test_news_persona_starts_on_the_wav_and_a_video_proxy(template: str) -> None:
    body = _body(template, READERS[template])
    triggers = [n for n in body["nodes"] if n.get("category") == "trigger"]
    automatic = [t for t in triggers if t["nodeType"] == "asset-conditions-trigger"]
    assert len(automatic) == 1
    # It can also be run by hand from the Asset Bin.
    assert {t["nodeType"] for t in triggers} - {"asset-conditions-trigger"} <= {"manual-trigger"}
    conditions = {c["id"]: c for c in automatic[0]["configuration"]["conditions"]}
    assert set(conditions) == {"wav", "video"}
    assert conditions["wav"]["purposes"] == [WAV]
    # Video only: a bare proxy/viewing condition would also match an audio asset's MP3
    # proxy, and the lower-third frame extraction cannot run on that.
    assert conditions["video"]["purposes"] == ["proxy/viewing"]
    assert conditions["video"]["componentKinds"] == ["video"]
    resolve = _by_alias(body)["resolve_audio"]["configuration"]
    # Exactly the WAV the join observed, never "current", which may have moved on since. With a
    # manual trigger beside it, the pin falls back to null (current) when the join did not run.
    pin = "{{nodes.asset_ready.output.conditions.wav.%s}}"
    pin_or_current = "{{nodes.asset_ready.output.conditions.wav.%s ?? null}}"
    assert resolve["representationId"] in (
        pin % "representationId",
        pin_or_current % "representationId",
    )
    # presign-url pins by version id.
    assert resolve["representationVersionId"] in (
        pin % "versionId",
        pin_or_current % "versionId",
    )


@pytest.mark.parametrize("template", NEWS_PERSONA)
def test_news_persona_names_the_asr_model_every_deployment_enables(template: str) -> None:
    """The ONNX Whisper build is not deployed by default, so a body naming it fails at
    transcription on a default deployment. The CTranslate2 build is the one every
    deployment enables (the one Transcription & Diarization uses)."""
    nodes = _by_alias(_body(template, READERS[template]))
    model = nodes.get("transcribe_submit") or nodes["transcribe_window_submit"]
    assert model["configuration"]["model"] == "internal/whisper-large-v3-turbo-ct2"


def test_the_news_persona_asr_model_ships_as_a_runtime_package() -> None:
    """The model the shipped bodies name is a shipped runtime model package.

    Self-hosted models install at runtime (runtime-models-huggingface) instead of
    deploying from the ``audio_models.models`` config list, so the model must be one an
    administrator can install from Media Lake's own packages.
    """
    defaults = {p.name for p in (_REPO / "extensions/models").iterdir() if p.is_dir()}
    for template in NEWS_PERSONA:
        nodes = _by_alias(_body(template, READERS[template]))
        # A windowed body carries the model on the window node.
        model = nodes.get("transcribe_submit") or nodes["transcribe_window_submit"]
        name = model["configuration"]["model"].removeprefix("internal/")
        assert name in defaults, f"{template}: {name} is not a shipped model package"
