"""A video with no audio track must not fail the video pipelines.

Audio Proxy (the `stem_proxy` step) deliberately SKIPS a source with no audio
stream: it emits `proxy: None` so Register Audio Proxy (`register_stem`) can no-op
and the rest of the pipeline (viewing proxy, frames, thumbnail) completes. The node
variable resolver fails a node on ANY reference that does not resolve, so a strict
`{{nodes.stem_proxy.output.proxy.components}}` turned that skip into a pipeline
failure: every silent video ended with no proxy and no thumbnail (test deployment nightly,
2026-11-05, `pipeline-coverage/video_silent.mp4`, NodePermanentError at register_stem).

This resolves the NEWEST shipped body's real `register_stem` config with the real
resolver against Audio Proxy's real skip output, then runs representation-register's
own guard on the result.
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

#: Audio Proxy 2.0.0's output for a source with no audio stream (handler.py, step 2).
SKIPPED_STEM = {
    "asset_id": "asset-1",
    "source_uri": "s3://bucket/silent.mp4",
    "proxy": None,
    "skipped": {"reason": "no_audio_stream", "detail": "..."},
}


def _load_resolver():
    spec = importlib.util.spec_from_file_location("_silent_video_resolver", _RESOLVER)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _newest(pipeline: str) -> Path:
    versions = [p for p in (PIPELINES / pipeline).iterdir() if p.is_dir() and p.name[0].isdigit()]
    return max(versions, key=lambda p: tuple(int(x) for x in p.name.split(".")))


def _node(body: dict, alias: str) -> dict:
    def walk(o):
        if isinstance(o, dict):
            if isinstance(o.get("nodes"), list):
                yield o
            for v in o.values():
                yield from walk(v)
        elif isinstance(o, list):
            for v in o:
                yield from walk(v)

    graph = next(walk(body))
    return next(n for n in graph["nodes"] if n.get("alias") == alias)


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


@pytest.mark.parametrize("pipeline", ["default-video-pipeline", "red-raw-video-pipeline"])
def test_register_stem_resolves_and_skips_on_a_silent_source(pipeline: str) -> None:
    body = json.loads((_newest(pipeline) / "body.json").read_text())
    stem = _node(body, "stem_proxy")
    register = _node(body, "register_stem")
    resolver = _load_resolver()

    resolved = resolver.resolve_node_variables(
        register["configuration"],
        aliases={"stem_proxy": stem["instanceId"]},
        execution_prefix="exec/",
        s3_helpers=_S3({stem["instanceId"]: SKIPPED_STEM}),
    )

    # representation-register skips a derive with no components; anything truthy
    # here would make it try to register a representation from a skipped step.
    assert not resolved["outputComponents"]
    assert resolved["assetId"] == "asset-1"
