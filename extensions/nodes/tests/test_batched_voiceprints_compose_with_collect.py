"""``voice-embed-batches`` → ``voice-embed`` must actually compose.

The batched path exists so an asset with more than 256 utterances gets voiceprints through the
SAME accounting as a short one — ``merge_results`` reconciles every submitted id against what
came back, and the artifact it writes is what ``cluster-speakers`` reads. That reuse is carried
by one key: the batched node emits ``items_artifact``, and the collector reads it in place of
fetching a job.

A drift there is silent in the worst way. Each node's own tests pass — one writes a reference,
the other reads a dict — and the pipeline fails at the far end with "nothing to collect", or
worse, succeeds with zero embeddings and a transcript where nobody is attributed.

So this runs the real producer, feeds its real output to the real consumer, and checks the thing
that actually matters: that all 441 utterances survive the round trip with their tiers and times.

The two nodes cannot import each other (separate Lambda packages, both defining ``handler``), so
each is loaded from its own path under a distinct module name.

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

_BATCHES_SRC = _NODES_ROOT / "voice-embed-batches/1.0.0/src"
_COLLECT_SRC = _NODES_ROOT / "voice-embed/1.0.0/src"

UTTERANCES = 441
DIMENSION = 256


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
def batches_handler() -> ModuleType:
    return _load("_veb_handler", _BATCHES_SRC)


@pytest.fixture(scope="module")
def collect_handler() -> ModuleType:
    return _load("_ve_handler", _COLLECT_SRC)


class _Models:
    """Echoes back a vector for every region it was sent, per batch."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []

    def invoke(self, model: Any, payload: dict[str, Any], **kwargs: Any) -> dict[str, Any]:
        self.calls.append(payload)
        return {"jobId": f"job-{len(self.calls)}", "status": "queued"}

    def get_job(self, job_id: str) -> dict[str, Any]:
        sent = self.calls[int(job_id.rsplit("-", 1)[1]) - 1]["regions"]
        return {
            "status": "succeeded",
            "result": {
                "items": [
                    {"id": r["id"], "embedding": [0.01 * (i % 7)] * DIMENSION}
                    for i, r in enumerate(sent)
                ]
            },
        }


@dataclass
class _Ctx:
    config: dict[str, Any] = field(default_factory=dict)
    models: Any = None
    s3: Any = None
    data_bucket: str = "bucket"
    tenant_id: str = "default"
    node_run_id: str = "run-1"
    pipeline_id: str = "p-1"
    execution_id: str = "e-1"
    correlation_id: str = "corr-1"
    node_id: str = "n"
    instance_id: str = "i"
    version: str = "1.0.0"
    logger: Any = field(default_factory=MagicMock)
    retry_attempt: int = 0


@pytest.fixture
def artifact_store(monkeypatch: pytest.MonkeyPatch, batches_handler, collect_handler):
    """An in-memory stand-in for the artifact round trip, keyed by uri.

    Both halves are stubbed against the SAME dict, so the producer writing and the consumer
    reading is a real hand-off of real items rather than two independent fakes agreeing.
    """
    store: dict[str, list[dict[str, Any]]] = {}

    class Ref:
        def __init__(self, uri: str) -> None:
            self.uri = uri

        def to_payload(self) -> dict[str, Any]:
            return {"uri": self.uri, "stage": "voiceprint-batches"}

    def fake_write(client, *, bucket, tenant_id, run_id, stage, items, producer):
        uri = f"s3://{bucket}/{tenant_id}/{run_id}/{stage}/items.jsonl"
        store[uri] = list(items)
        return Ref(uri)

    def fake_read(client, reference):
        uri = reference["uri"] if isinstance(reference, dict) else reference.uri
        if uri not in store:
            raise KeyError(uri)
        return iter(store[uri])

    monkeypatch.setattr(batches_handler, "write_artifact", fake_write)
    monkeypatch.setattr(collect_handler, "read_artifact", fake_read)
    # The collector writes its OWN artifact at the end; capture it separately.
    final: dict[str, Any] = {}

    def fake_final_write(client, *, bucket, tenant_id, run_id, stage, items, producer):
        final.update(stage=stage, items=list(items), producer=producer)
        return Ref(f"s3://{bucket}/{stage}/final.jsonl")

    monkeypatch.setattr(collect_handler, "write_artifact", fake_final_write)
    return {"handover": store, "final": final}


def _utterances(count: int) -> list[dict[str, Any]]:
    return [{"id": i, "start": i * 3.0, "end": i * 3.0 + 2.0} for i in range(count)]


@pytest.fixture
def produced(batches_handler, artifact_store) -> Any:
    from node_middleware import NodeInput

    run = batches_handler.handler.__wrapped__
    return run(
        _Ctx(config={}, models=_Models(), s3=MagicMock()),
        NodeInput(
            data={
                "audio_uri": "s3://bucket/asr.wav",
                "sentences": _utterances(UTTERANCES),
                "overlap_regions": [],
            }
        ),
    )


def test_the_producer_used_more_than_one_request(produced: Any) -> None:
    """Guard the fixture — a single-batch run would not exercise the thing under test."""
    assert produced.data["batch_count"] == 3, "441 utterances at the API cap of 200"
    assert produced.data["embedded_items"] == UTTERANCES


def test_the_producer_emits_the_key_the_collector_reads(produced: Any) -> None:
    assert isinstance(produced.data["items_artifact"], dict)
    assert "job_id" not in produced.data, "there is no single job on the batched path"


def test_the_collector_accounts_for_every_utterance(
    collect_handler, produced: Any, artifact_store
) -> None:
    """The whole point: 441 utterances in, 441 voiceprints out, no job fetched."""
    from node_middleware import NodeInput

    run = collect_handler.handler.__wrapped__
    # models=None proves it never reaches for a job: any call would raise AttributeError.
    out = run(_Ctx(config={}, s3=MagicMock()), NodeInput(data=produced.data))

    assert out.data["num_embedded"] == UTTERANCES
    assert out.data["num_unembeddable"] == 0
    assert out.data["dimension"] == DIMENSION
    assert out.data["embeddings_artifact"] is not None
    assert len(artifact_store["final"]["items"]) == UTTERANCES


def test_the_tiers_and_times_survive_the_round_trip(
    collect_handler, produced: Any, artifact_store
) -> None:
    """`cluster-speakers` clusters the high tier and orders labels by first utterance, so a
    vector arriving without its tier or its time is a vector it cannot use correctly."""
    from node_middleware import NodeInput

    run = collect_handler.handler.__wrapped__
    run(_Ctx(config={}, s3=MagicMock()), NodeInput(data=produced.data))

    items = artifact_store["final"]["items"]
    assert all(item.get("quality") in ("high", "low") for item in items)
    assert all(isinstance(item.get("start"), (int, float)) for item in items)
    # Times must match what was submitted, not be re-derived.
    by_id = {item["id"]: item for item in items}
    assert by_id[0]["start"] == 0.0
    assert by_id[440]["start"] == 440 * 3.0


def test_an_unreadable_handover_is_a_transport_failure_not_an_empty_result(
    collect_handler, produced: Any, artifact_store
) -> None:
    """Every batch job succeeded, so "no embeddings" would send the reader to the model."""
    from node_middleware import NodeContractError, NodeInput

    artifact_store["handover"].clear()
    run = collect_handler.handler.__wrapped__
    with pytest.raises(NodeContractError, match="transport or integrity failure"):
        run(_Ctx(config={}, s3=MagicMock()), NodeInput(data=produced.data))


def test_the_one_job_path_is_unaffected(collect_handler) -> None:
    """A submit step that embedded nothing must still take the empty path, not the batched one."""
    from node_middleware import NodeInput

    run = collect_handler.handler.__wrapped__
    out = run(
        _Ctx(config={}, s3=MagicMock()),
        NodeInput(data={"skipped": [{"id": 1, "reason": "too short"}], "metadata": {}}),
    )
    assert out.data["num_embedded"] == 0
    assert out.data["num_unembeddable"] == 1
    assert out.data["embeddings_artifact"] is None
