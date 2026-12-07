"""A transcription with no language confidence must not fail the diarization pipelines.

The native transcription (`transcribe`, transcribe-speech) reports
`language_confidence: None` when the model gives no confidence, which it does on every
run. The node variable resolver fails a node on any reference that is absent OR null,
so a strict `{{nodes.transcribe.output.language_confidence}}` failed Build
Transcription & Diarization Outputs (`build_output`) on every run, before a transcript
or caption was written (test deployment, 2026-11-05: 33 Transcription-and-Diarization runs,
NodePermanentError at build_output).

This resolves the NEWEST shipped body's real `build_output` reference with the real
resolver against transcribe-speech's real output shape.
"""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[3]
PIPELINES = REPO_ROOT / "extensions" / "templates" / "resources" / "pipelines"
_RESOLVER = (
    REPO_ROOT
    / "layers"
    / "node-middleware-python"
    / "python"
    / "medialake_node_core"
    / "node_variable_resolver.py"
)

#: transcribe-speech's output as observed live (text trimmed).
TRANSCRIBED = {
    "text": "Hello.",
    "language": "en",
    "language_confidence": None,
    "segments": [],
}

READERS = [
    "native-diarization-pipeline",
    "news-persona-native-diarization-async-pipeline",
]


def _load_resolver():
    spec = importlib.util.spec_from_file_location("_language_confidence_resolver", _RESOLVER)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _newest(pipeline: str) -> Path:
    versions = [p for p in (PIPELINES / pipeline).iterdir() if p.is_dir() and p.name[0].isdigit()]
    return max(versions, key=lambda p: tuple(int(x) for x in p.name.split(".")))


def _node(body: dict, alias: str) -> dict:
    return next(n for n in body["nodes"] if n.get("alias") == alias)


class _S3:
    """Serves the upstream outputs the resolver reads, keyed by instance id."""

    def __init__(self, outputs: dict[str, dict]):
        self.outputs = outputs

    def node_output_uri(self, instance_id: str) -> str:
        return f"s3://b/exec/nodes/{instance_id}/output.json"

    def get_json(self, uri: str) -> dict:
        instance_id = uri.split("/nodes/")[1].split("/")[0]
        if instance_id not in self.outputs:
            raise FileNotFoundError(uri)
        return {"data": self.outputs[instance_id]}


@pytest.mark.parametrize("pipeline", READERS)
def test_build_output_resolves_an_unknown_language_confidence(pipeline: str) -> None:
    body = json.loads((_newest(pipeline) / "body.json").read_text())
    transcribe = _node(body, "transcribe")
    build = _node(body, "build_output")
    resolver = _load_resolver()

    # Only the references into `transcribe`: the rest of build_output's inputs come from
    # nodes this test does not stand up, and they are not what failed.
    config = {
        k: v
        for k, v in build["configuration"].items()
        if isinstance(v, str) and "nodes.transcribe.output." in v
    }
    assert "languageConfidence" in config

    resolved = resolver.resolve_node_variables(
        config,
        aliases={"transcribe": transcribe["instanceId"]},
        execution_prefix="exec/",
        s3_helpers=_S3({transcribe["instanceId"]: TRANSCRIBED}),
    )

    # build-diarization-output treats a None confidence as "not reported".
    assert resolved["languageConfidence"] is None
    assert resolved["language"] == "en"


def test_no_newest_body_references_language_confidence_without_a_default() -> None:
    """Any reader of the field, not just the two above, must default it."""
    bare = "output.language_confidence}}"
    offenders = []
    for template in sorted(p for p in PIPELINES.iterdir() if p.is_dir()):
        versions = [p for p in template.iterdir() if p.is_dir() and p.name[0].isdigit()]
        if not versions:
            continue
        if bare in (_newest(template.name) / "body.json").read_text():
            offenders.append(template.name)
    assert offenders == []
