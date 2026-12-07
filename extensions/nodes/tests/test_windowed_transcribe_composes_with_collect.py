"""``transcribe-window`` → ``transcribe-speech`` must actually compose.

The windowed path exists so a long asset gets a transcript through the SAME clamping, merge
threshold, text join, quality block and transcript summary as a short one. That reuse is
carried by a single key: ``transcribe-window`` emits ``asr_output`` shaped like a Models job's
own ``result.output``, and ``transcribe-speech`` consumes it in place of fetching a job.

A drift there is silent in the worst way. Every unit test on either side passes — one emits a
dict, the other reads a dict — and the pipeline fails at the far end with "no job_id in the
upstream output", or worse, succeeds with an empty transcript. So this asserts the handoff
itself, by running the real producer and feeding its real output to the real consumer.

The two nodes cannot import each other (separate Lambda packages, and both define a module
called ``handler``), so each is loaded from its own path under a distinct module name.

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

_WINDOW_SRC = _NODES_ROOT / "transcribe-window/1.0.0/src"
_COLLECT_SRC = _NODES_ROOT / "transcribe-speech/1.0.0/src"


def _load(name: str, path: Path, extra_paths: list[Path]) -> ModuleType:
    """Import a node's handler under a unique name, with its own src on sys.path.

    Both nodes ship a module called ``handler`` and import their siblings flat, exactly as
    they do at ``/var/task``. Loading them under distinct names with the right path prefix is
    what lets one process hold both.
    """
    for entry in [*extra_paths, _LAYER]:
        if str(entry) not in sys.path:
            sys.path.insert(0, str(entry))
    spec = importlib.util.spec_from_file_location(name, path / "handler.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def window_handler() -> ModuleType:
    return _load("_tw_handler", _WINDOW_SRC, [_WINDOW_SRC])


@pytest.fixture(scope="module")
def collect_handler() -> ModuleType:
    return _load("_ts_handler", _COLLECT_SRC, [_COLLECT_SRC])


def _otio_cue(start: float, end: float, text: str) -> dict[str, Any]:
    """A cue exactly as ``extensions/images/onnx-asr`` emits it."""
    return {
        "timeRange": {
            "startTime": {"value": round(start, 6), "rate": 1},
            "duration": {"value": round(end - start, 6), "rate": 1},
        },
        "text": text,
        "speaker": None,
        "confidence": 0.9,
    }


class _Models:
    """Answers a submit with a job id and a poll with cues inside the window's span."""

    def __init__(self) -> None:
        self.submitted: list[dict[str, Any]] = []

    def transcribe(self, model: str, audio_input: str, **kwargs: Any) -> dict[str, Any]:
        self.submitted.append(kwargs)
        return {"jobId": f"job-{len(self.submitted)}", "status": "queued"}

    def get_job(self, job_id: str) -> dict[str, Any]:
        index = int(job_id.rsplit("-", 1)[1]) - 1
        base = index * 400.0
        return {
            "status": "succeeded",
            "result": {
                "output": {
                    "language": "en",
                    "languageConfidence": 0.9999,
                    # The ASR's REAL shape: OTIO, where startTime is {value, rate} and
                    # not a number. Using bare start/end here would have made this test
                    # pass against a collector that drops every cue — `clamp_segments`
                    # reads `timeRange` and drops anything without it.
                    "segments": [
                        _otio_cue(base + 1.0, base + 3.0, f"window {index} one"),
                        _otio_cue(base + 4.0, base + 6.0, f"window {index} two"),
                    ],
                }
            },
        }


@dataclass
class _Ctx:
    config: dict[str, Any] = field(default_factory=dict)
    models: Any = None
    pipeline_id: str = "p-1"
    execution_id: str = "e-1"
    correlation_id: str = "corr-1"
    tenant_id: str = "default"
    node_id: str = "n"
    instance_id: str = "i"
    version: str = "1.0.0"
    logger: Any = field(default_factory=MagicMock)
    retry_attempt: int = 0


AUDIO = "s3://bucket/derived/asset/asr.wav"


def _planned_windows() -> list[dict[str, Any]]:
    """Three windows of a ~20-minute asset, as plan-time-windows would emit them."""
    windows = []
    for index in range(3):
        start = index * 400.0
        windows.append(
            {
                "index": index,
                "start": start,
                "end": start + 350.0,
                "extent_sec": 350.0,
                "content_sec": 350.0,
                "regions": [{"start": start + 1.0, "end": start + 351.0}],
            }
        )
    return windows


@pytest.fixture
def produced(window_handler: ModuleType) -> Any:
    from node_middleware import NodeInput

    models = _Models()
    run = window_handler.handler.__wrapped__
    return run(
        _Ctx(config={"audioS3Uri": AUDIO}, models=models),
        NodeInput(data={"items": _planned_windows(), "window_count": 3}),
    )


def test_the_producer_decoded_every_window(produced: Any) -> None:
    """Guard the fixture — a producer that silently did nothing would make the rest pass."""
    assert produced.data["window_count"] == 3
    assert produced.data["segment_count"] == 6


def test_the_producer_emits_the_key_the_collector_reads(produced: Any) -> None:
    block = produced.data["asr_output"]
    assert isinstance(block, dict)
    assert {"segments", "language", "languageConfidence"} <= set(block), (
        "asr_output must carry the same members a Models job's result.output does, or "
        "transcribe-speech reads a different shape than it was given"
    )


def test_the_collector_consumes_it_without_a_job(
    collect_handler: ModuleType, produced: Any
) -> None:
    """The whole point: no job id anywhere, and a real transcript out the far end."""
    from node_middleware import NodeInput

    assert "job_id" not in produced.data

    run = collect_handler.handler.__wrapped__
    # models=None proves it never reaches for a job: any call would raise AttributeError.
    out = run(
        _Ctx(config={"regionCount": produced.data["region_count"], "durationSeconds": 1215.7}),
        NodeInput(data=produced.data),
    )

    assert out.data["language"] == "en"
    assert out.data["language_confidence"] == 0.9999
    assert out.data["segment_count"] == 6
    assert out.data["region_count"] == 3
    assert "window 0 one" in out.data["text"]
    assert "window 2 two" in out.data["text"]


def test_the_collected_text_is_in_asset_time_order(
    collect_handler: ModuleType, produced: Any
) -> None:
    """Cues come back absolute from every window, so the joined text must read in order.

    This is the assertion that would catch a reintroduced per-window offset: with one, a
    later window's cues would land near zero and the text would interleave.
    """
    from node_middleware import NodeInput

    run = collect_handler.handler.__wrapped__
    out = run(_Ctx(config={"durationSeconds": 1215.7}), NodeInput(data=produced.data))

    text = out.data["text"]
    positions = [text.index(f"window {i} one") for i in range(3)]
    assert positions == sorted(positions), f"windows out of order in the transcript: {text}"


def test_the_collector_still_requires_a_job_id_on_the_whole_asset_path(
    collect_handler: ModuleType,
) -> None:
    """The inline branch must not become a way to silently accept an empty input."""
    from node_middleware import NodeContractError, NodeInput

    run = collect_handler.handler.__wrapped__
    with pytest.raises(NodeContractError, match="no job_id in the upstream output"):
        run(_Ctx(), NodeInput(data={"region_count": 2}))
