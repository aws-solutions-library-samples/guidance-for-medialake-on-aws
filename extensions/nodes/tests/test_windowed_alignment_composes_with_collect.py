"""``align-window-plan`` → ``align-window-submit`` → ``align-window-collect`` must compose.

The windowed alignment replaces ``align-words-submit`` → ``wait-for-async-job`` →
``align-words`` in the native diarization producer, so two things have to hold and neither
node's own suite can see them:

* the plan must cut the SAME spans ``align-words-submit`` would have sent, only grouped into
  batches, or the windowed path would silently change which words get timed;
* the collector's output must carry ``align-words``'s keys, because
  ``split-sentences-submit`` reads ``{{nodes.align.output.words_artifact}}`` unchanged.

The nodes cannot import each other (separate Lambda packages, each with a module called
``handler``), so each is loaded from its own path under a distinct module name.

"""

from __future__ import annotations

import importlib.util
import sys
from dataclasses import dataclass, field
from pathlib import Path
from types import ModuleType
from typing import Any
from unittest.mock import MagicMock

import pytest

_NODES_ROOT = Path(__file__).resolve().parent.parent
_LAYER = _NODES_ROOT.parent.parent / "layers/node-middleware-python/python"

_PLAN_SRC = _NODES_ROOT / "align-window-plan/1.0.0/src"
_SUBMIT_SRC = _NODES_ROOT / "align-window-submit/1.0.0/src"
_COLLECT_SRC = _NODES_ROOT / "align-window-collect/1.0.0/src"
_WHOLE_SUBMIT_SRC = _NODES_ROOT / "align-words-submit/1.0.0/src"
_WHOLE_COLLECT_SRC = _NODES_ROOT / "align-words/1.0.0/src"

AUDIO = "s3://derived/asset/asr.wav"
MANIFEST = "s3://data/maps/mr-1/manifest.json"


def _load(name: str, src: Path) -> ModuleType:
    for entry in (src, _LAYER):
        if str(entry) not in sys.path:
            sys.path.insert(0, str(entry))
    spec = importlib.util.spec_from_file_location(name, src / "handler.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def plan() -> ModuleType:
    return _load("_awp_handler", _PLAN_SRC)


@pytest.fixture(scope="module")
def submit() -> ModuleType:
    return _load("_aws_handler", _SUBMIT_SRC)


@pytest.fixture(scope="module")
def collect() -> ModuleType:
    return _load("_awc_handler", _COLLECT_SRC)


@pytest.fixture(scope="module")
def whole_submit() -> ModuleType:
    return _load("_aw_submit_handler", _WHOLE_SUBMIT_SRC)


@pytest.fixture(scope="module")
def whole_collect() -> ModuleType:
    return _load("_aw_collect_handler", _WHOLE_COLLECT_SRC)


def _cue(start: float, end: float, text: str) -> dict[str, Any]:
    return {
        "timeRange": {
            "start_time": {"value": start, "rate": 1.0},
            "duration": {"value": end - start, "rate": 1.0},
        },
        "payload": {"label": text},
    }


def _transcript(seconds: float) -> dict[str, Any]:
    """A programme with one 8 s cue every 10 s, shaped like transcribe-speech's output."""
    cues = [_cue(i * 10.0, i * 10.0 + 8.0, f"word{i}") for i in range(int(seconds // 10))]
    return {
        "text": " ".join(c["payload"]["label"] for c in cues),
        "segments": cues,
        "duration_seconds": seconds,
    }


class _Bytes:
    def __init__(self, raw: bytes) -> None:
        self._raw = raw

    def read(self) -> bytes:
        return self._raw


class _S3Client:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def get_object(self, *, Bucket: str, Key: str) -> dict:  # noqa: N803
        return {"Body": _Bytes(self.objects[Key])}

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, **kw: Any) -> dict:  # noqa: N803
        self.objects[Key] = Body
        return {}


class _S3:
    def __init__(self) -> None:
        self.documents: dict[str, Any] = {}
        self.client = _S3Client()

    def get_json(self, uri: str) -> Any:
        return self.documents[uri]


class _Models:
    """Queues a job per batch and answers each with one word per span, at the span's start."""

    def __init__(self) -> None:
        self.payloads: dict[str, dict[str, Any]] = {}

    def invoke(self, model: dict[str, Any], payload: dict[str, Any], **kwargs: Any):
        job_id = f"job-{len(self.payloads)}"
        self.payloads[job_id] = payload
        return {"jobId": job_id, "status": "queued"}

    def get_job(self, job_id: str) -> dict[str, Any]:
        spans = self.payloads[job_id].get("transcriptSpans") or []
        words = [
            {
                "word": span["transcript"].split()[0],
                "start": span["start"],
                "end": span["start"] + 0.4,
            }
            for span in spans
        ]
        return {
            "status": "succeeded",
            "result": {"words": words, "audioDurationSec": 6418.0, "frameDurationSec": 0.02},
        }


@dataclass
class _Ctx:
    config: dict[str, Any] = field(default_factory=dict)
    models: Any = None
    s3: Any = None
    node_id: str = "n"
    instance_id: str = "i"
    pipeline_id: str = "p-1"
    execution_id: str = "e-1"
    correlation_id: str = "corr-1"
    logger: Any = field(default_factory=MagicMock)
    retry_attempt: int = 0
    chunk_index: int | None = None
    tenant_id: str = "t-1"
    node_run_id: str = "nr-1"
    version: str = "1.0.0"
    data_bucket: str = "data"


def _run(module: ModuleType, ctx: _Ctx, data: dict[str, Any]) -> Any:
    from node_middleware import NodeInput

    return module.handler.__wrapped__(ctx, NodeInput(data=data))


@pytest.fixture(scope="module")
def planned(plan: ModuleType) -> dict[str, Any]:
    return _run(plan, _Ctx(config={"batchSeconds": 1200}), _transcript(6418.0)).data


def test_the_plan_cuts_the_spans_align_words_submit_would_send(
    planned: dict[str, Any], whole_submit: ModuleType
) -> None:
    whole = whole_submit.plan_transcript_spans(_transcript(6418.0)["segments"])
    whole, _oversized = whole_submit.split_oversized_spans(whole)
    batched = [span for item in planned["items"] for span in item["spans"]]

    assert batched == whole
    assert " ".join(item["transcript"] for item in planned["items"]) == " ".join(
        span["transcript"] for span in whole
    )


def test_a_long_programme_plans_six_bounded_batches(planned: dict[str, Any]) -> None:
    assert planned["item_count"] == 6
    for item in planned["items"]:
        assert item["end"] - item["start"] <= 1200
        assert len(item["spans"]) <= 500


@pytest.fixture(scope="module")
def submitted(planned: dict[str, Any], submit: ModuleType) -> tuple[_Models, _S3]:
    """Each planned item, fed to the submit node as a chunk of one, as map-items does."""
    models = _Models()
    s3 = _S3()
    original = submit.register_job_wait
    submit.register_job_wait = lambda ctx, **kwargs: {"status": "waiting"}
    try:
        chunks = []
        for item in planned["items"]:
            out = _run(
                submit,
                _Ctx(config={"audioUri": AUDIO}, models=models, chunk_index=item["index"]),
                {"items": [item]},
            )
            uri = f"s3://data/maps/mr-1/chunks/{item['index']}/output.json"
            s3.documents[uri] = {"data": out.data}
            chunks.append({"index": item["index"], "output_uri": uri})
    finally:
        submit.register_job_wait = original
    s3.documents[MANIFEST] = {"chunks": list(reversed(chunks))}
    return models, s3


def test_every_item_is_submitted_with_its_spans(
    planned: dict[str, Any], submitted: tuple[_Models, _S3]
) -> None:
    models, _s3 = submitted
    payloads = list(models.payloads.values())
    assert len(payloads) == planned["item_count"]
    for item, payload in zip(planned["items"], payloads, strict=True):
        assert payload["transcriptSpans"] == item["spans"]
        assert payload["transcript"] == item["transcript"]
        assert payload["audioUri"] == AUDIO


def test_the_collector_returns_every_batch_in_time_order(
    planned: dict[str, Any], submitted: tuple[_Models, _S3], collect: ModuleType
) -> None:
    from node_middleware.artifact_io import read_artifact

    models, s3 = submitted
    out = _run(
        collect,
        _Ctx(models=models, s3=s3),
        {"manifest_uri": MANIFEST, "map_run_id": "mr-1", "chunk_count": planned["item_count"]},
    )
    words = list(read_artifact(s3.client, out.data["words_artifact"]))
    assert len(words) == planned["span_count"]
    starts = [word["start"] for word in words]
    assert starts == sorted(starts)
    assert out.data["window_count"] == planned["item_count"]


def test_the_collector_output_is_align_words_shaped(
    submitted: tuple[_Models, _S3], collect: ModuleType, whole_collect: ModuleType
) -> None:
    models, s3 = submitted
    windowed = _run(
        collect,
        _Ctx(models=models, s3=s3),
        {"manifest_uri": MANIFEST, "map_run_id": "mr-1", "chunk_count": 6},
    ).data
    whole = _run(
        whole_collect,
        _Ctx(models=models, s3=s3),
        {"job_id": "job-0", "metadata": {"audio_uri": AUDIO, "model": "wav2vec2-align-en-onnx"}},
    ).data

    # The windowed collector adds the fan-out bookkeeping, and also counts the words the
    # decoder never scored (`asr_probability_unavailable`), which it leaves out of the
    # coverage check. Align Words has no such count. It also says whether the file had too
    # little speech to align (`no_speech`, with a `note`), which the pipeline routes on. Every
    # key Align Words emits must still be there, so a downstream reference written against it
    # resolves unchanged.
    assert set(whole) <= set(windowed)
    assert set(windowed) - set(whole) == {
        "job_ids",
        "window_count",
        "asr_probability_unavailable",
        "no_speech",
        "note",
    }
    assert windowed["no_speech"] is False
    assert windowed["note"] is None
    assert set(windowed["output"]) - set(whole["output"]) == {"asr_probability_unavailable"}
    assert set(whole["output"]) <= set(windowed["output"])
    assert windowed["output"]["audio_uri"] == AUDIO
    assert windowed["output"]["model_id"] == "wav2vec2-align-en-onnx"
