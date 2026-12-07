"""End-to-end I/O for the shot trio, through REAL artifacts.

**Why this file exists.** All three shot nodes had zero coverage of their own I/O — every
test called only the pure functions (`fold_batches`, `detect_shots`, `lane_rows`). Nothing
ever called `handler()`, and as a result four `write_artifact` calls and two
`read_artifact` calls were written against signatures that do not exist:

* ``write_artifact(context, stage=..., rows=..., metadata=...)`` — the real signature is
  ``write_artifact(s3_client, *, bucket, tenant_id, run_id, stage, items, producer)``.
  There is no ``rows`` and no ``metadata`` parameter at all.
* ``read_artifact(context, uri)`` returning a dict — it takes ``(s3_client, reference)``
  and returns an *iterator*, so ``.get("chunks")`` on the result could never work.
* The map manifest was read with ``read_artifact`` rather than ``ctx.s3.get_json``, and
  chunk outputs were looked for under ``uri`` rather than the ``output_uri`` that map-items
  actually writes.

Every one of those is a first-invocation ``TypeError`` or ``AttributeError``. The lane was
unwritable. Pure-function tests could not see it because both sides of each seam were only
ever tested against themselves.

So this file uses a fake S3 that really stores bytes, and lets the real
``ArtifactWriter``/``ArtifactReader`` do the gzip, the sha256 and the manifest. The
assertion that matters is not any particular value — it is that the chain runs at all and
that the bytes one node wrote are the bytes the next one reads.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

_REPO = Path(__file__).resolve().parents[3]
_NODES = _REPO / "extensions" / "nodes"
_LAYER = _REPO / "layers" / "node-middleware-python" / "python"

BUCKET = "ml-data-bucket"
TENANT = "t-1"
RUN = "nr-1"


def _load(name: str, path: Path):
    if str(_LAYER) not in sys.path:
        sys.path.insert(0, str(_LAYER))
    src = path.parent
    if str(src) not in sys.path:
        sys.path.insert(0, str(src))
    spec = importlib.util.spec_from_file_location(name, path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


class _Body:
    def __init__(self, raw: bytes) -> None:
        self._raw = raw

    def read(self) -> bytes:
        return self._raw


class FakeS3Client:
    """Stores real bytes, so the real writer/reader do real work over them."""

    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, **_: Any) -> dict:  # noqa: N803
        self.objects[Key] = Body if isinstance(Body, bytes) else str(Body).encode()
        return {}

    def get_object(self, *, Bucket: str, Key: str) -> dict:  # noqa: N803
        if Key not in self.objects:
            raise RuntimeError(f"NoSuchKey: {Key}")
        return {"Body": _Body(self.objects[Key])}

    def list_objects_v2(self, **kwargs: Any) -> dict:
        prefix = kwargs.get("Prefix") or ""
        keys = sorted(k for k in self.objects if k.startswith(prefix))
        return {"Contents": [{"Key": k} for k in keys], "IsTruncated": False}

    def get_paginator(self, _name: str):
        outer = self

        class _Paginator:
            def paginate(self, **kwargs: Any):
                yield outer.list_objects_v2(**kwargs)

        return _Paginator()


@dataclass
class FakeS3Helpers:
    client: Any = None
    documents: dict = field(default_factory=dict)

    def get_json(self, uri: str) -> Any:
        """Reads a JSON document by s3:// URI, from the same object store."""
        if uri in self.documents:
            return self.documents[uri]
        assert uri.startswith("s3://"), uri
        _, _, rest = uri.partition("s3://")
        _bucket, _, key = rest.partition("/")
        if key not in self.client.objects:
            raise RuntimeError(f"no document at {uri}")
        return json.loads(self.client.objects[key].decode())


@dataclass
class FakeContext:
    s3: Any = None
    http: Any = None
    tenant_id: str = TENANT
    node_run_id: str = RUN
    data_bucket: str = BUCKET
    node_id: str = "shot-node"
    version: str = "1.0.0"
    pipeline_id: str = "p-1"
    execution_id: str = "e-1"
    correlation_id: str = "c-1"
    instance_id: str = "n-1"
    config: dict = field(default_factory=dict)
    logger: Any = None
    execution_prefix: str = f"executions/{TENANT}/p-1/e-1/"


@dataclass
class FakeInput:
    # Mirrors the REAL `NodeInput`, which carries data / source_instance_id /
    # source_handle / artifacts and NO config. Config lives on the CONTEXT. Keeping a
    # `config` field here is what let all three shot handlers read `node_input.config`
    # and still pass their tests, while every real invocation raised
    # "'NodeInput' object has no attribute 'config'".
    data: dict = field(default_factory=dict)


@pytest.fixture
def s3() -> FakeS3Client:
    return FakeS3Client()


@pytest.fixture
def artifact_io():
    return _load("_io_artifact_io", _LAYER / "medialake_node_core" / "artifact_io.py")


# ---------------------------------------------------------------------------
# The nodes, loaded once each.
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def shot_plan():
    return _load("_io_shot_plan", _NODES / "shot-plan/1.0.0/src/handler.py")


@pytest.fixture(scope="module")
def shot_embed():
    return _load("_io_shot_embed", _NODES / "shot-embed/1.0.0/src/handler.py")


@pytest.fixture(scope="module")
def shot_detect():
    return _load("_io_shot_detect", _NODES / "shot-detect/1.0.0/src/handler.py")


def _seed_frames(s3: FakeS3Client, count: int, *, prefix: str = "frames/") -> str:
    for index in range(count):
        s3.objects[f"{prefix}f{index:05d}.jpg"] = b"jpeg"
    return f"s3://{BUCKET}/{prefix}"


def _write_chunk_output(
    s3: FakeS3Client,
    artifact_io,
    *,
    index: int,
    first_coarse_index: int,
    vectors: list[list[float]],
    black: list[str] | None = None,
) -> str:
    """A shot-embed output document, exactly as map-items would store one."""
    reference = artifact_io.write_artifact(
        s3,
        bucket=BUCKET,
        tenant_id=TENANT,
        run_id=RUN,
        stage="shot-embed",
        items=[
            {
                "coarse_index": first_coarse_index + offset,
                "frame_key": f"frames/f{first_coarse_index + offset:05d}.jpg",
                "embedding": vector,
            }
            for offset, vector in enumerate(vectors)
        ],
        producer={"node_id": "shot-embed"},
        attempt=f"b{first_coarse_index}",
    )
    key = f"map/out-{index}.json"
    s3.objects[key] = json.dumps(
        {
            "data": {
                # The BARE block, which is what `shot-embed` actually emits
                # (`to_payload()["artifact"]`). This fixture previously wrote the WRAPPED
                # payload — `read_artifact` accepts either, so the test passed against a
                # shape production does not produce, and it therefore could not catch the
                # real defect: the node was emitting the raw dataclass, which serialized
                # to its repr.
                "embeddings": reference.to_payload()["artifact"]
                if hasattr(reference, "to_payload")
                else {"uri": reference.uri},
                "first_coarse_index": first_coarse_index,
                "black_frames": black or [],
            },
            "source_instance_id": f"n_embed_{index}",
        }
    ).encode()
    return f"s3://{BUCKET}/{key}"


def _write_map_manifest(s3: FakeS3Client, output_uris: list[str]) -> str:
    key = "map/manifest.json"
    s3.objects[key] = json.dumps(
        {"chunks": [{"index": index, "output_uri": uri} for index, uri in enumerate(output_uris)]}
    ).encode()
    return f"s3://{BUCKET}/{key}"


class TestShotPlanWritesAReadableArtifact:
    def test_the_plan_artifact_can_be_read_back(self, s3, shot_plan, artifact_io) -> None:
        """The call that was impossible before: `write_artifact` with the real signature."""
        prefix = _seed_frames(s3, 40)
        ctx = FakeContext(
            s3=FakeS3Helpers(client=s3),
            config={
                "framesPrefix": prefix,
                "sourceFps": 4.0,
                "acknowledgeUncalibratedGrid": False,
            },
        )
        out = shot_plan.handler.__wrapped__(ctx, FakeInput(data={}))
        batches = list(artifact_io.read_artifact(s3, out.data["plan"]))
        assert batches, "the plan artifact round-tripped empty"
        assert all("frame_keys" in batch for batch in batches)
        assert all("first_coarse_index" in batch for batch in batches)

    def test_the_producer_block_records_whether_the_grid_was_calibrated(
        self, s3, shot_plan
    ) -> None:
        """There is no `metadata` parameter, so this had to move to `producer`.

        It is the one thing worth being able to answer after the fact about a stored plan:
        a 1 fps grid does not fail, it over-cuts.
        """
        prefix = _seed_frames(s3, 20)
        ctx = FakeContext(
            s3=FakeS3Helpers(client=s3),
            config={"framesPrefix": prefix, "sourceFps": 4.0},
        )
        out = shot_plan.handler.__wrapped__(ctx, FakeInput())
        # `plan` is an ArtifactReference dataclass, which is what every other
        # artifact-producing node emits too; the middleware serialises it.
        # `["uri"]`, not `.uri`: the node emits `to_payload()["artifact"]` — the bare
        # block every other node emits — because `ArtifactReference` is a dataclass and
        # is not JSON-serializable across a Step Functions step boundary.
        manifest_key = out.data["plan"]["uri"].split(f"{BUCKET}/", 1)[1]
        manifest = json.loads(s3.objects[manifest_key].decode())
        assert manifest["producer"]["grid_is_calibrated"] is True


class TestShotDetectReadsTheMapFanOut:
    """The seam that was broken in three separate ways."""

    def _run(self, s3, shot_detect, chunks, artifact_io, **config):
        uris = [
            _write_chunk_output(s3, artifact_io, index=i, **chunk) for i, chunk in enumerate(chunks)
        ]
        manifest_uri = _write_map_manifest(s3, uris)
        merged = {
            "mapManifestUri": manifest_uri,
            "frameStride": 1,
            "sourceFps": 4.0,
            "assetId": "asset-1",
        }
        merged.update(config)
        ctx = FakeContext(s3=FakeS3Helpers(client=s3), config=merged)
        return shot_detect.handler.__wrapped__(ctx, FakeInput()), ctx

    def test_the_whole_fan_out_folds_into_a_lane(self, s3, shot_detect, artifact_io) -> None:
        a, b = [1.0, 0.0], [0.0, 1.0]
        out, _ = self._run(
            s3,
            shot_detect,
            [
                {"first_coarse_index": 0, "vectors": [a, a, a, a]},
                {"first_coarse_index": 4, "vectors": [b, b, b, b]},
            ],
            artifact_io,
        )
        assert out.data["shot_count"] >= 1
        rows = list(artifact_io.read_artifact(s3, out.data["shots"]))
        assert rows, "the lane artifact round-tripped empty"
        # The shape the segment plane requires — a bare float here fails every row.
        assert isinstance(rows[0]["timeRange"]["start_time"], dict)

    def test_chunks_are_read_by_output_uri_not_by_uri(self, s3, shot_detect, artifact_io) -> None:
        """`map-items` writes `output_uri`. Looking for `uri` found nothing on every chunk."""
        a = [1.0, 0.0]
        uris = [
            _write_chunk_output(s3, artifact_io, index=0, first_coarse_index=0, vectors=[a, a, a])
        ]
        key = "map/manifest.json"
        s3.objects[key] = json.dumps(
            {"chunks": [{"index": 0, "uri": uris[0]}]}  # the WRONG field name
        ).encode()
        ctx = FakeContext(
            s3=FakeS3Helpers(client=s3),
            config={
                "mapManifestUri": f"s3://{BUCKET}/{key}",
                "frameStride": 1,
                "sourceFps": 4.0,
            },
        )
        with pytest.raises(shot_detect.ShotDetectError, match="names no output document"):
            shot_detect.handler.__wrapped__(ctx, FakeInput())

    def test_an_out_of_order_fan_out_still_folds(self, s3, shot_detect, artifact_io) -> None:
        """map-items makes no ordering promise; the global coarse index is the truth."""
        a, b = [1.0, 0.0], [0.0, 1.0]
        out, _ = self._run(
            s3,
            shot_detect,
            [
                {"first_coarse_index": 4, "vectors": [b, b, b, b]},
                {"first_coarse_index": 0, "vectors": [a, a, a, a]},
            ],
            artifact_io,
        )
        assert out.data["shot_count"] >= 1

    def test_an_empty_manifest_raises_rather_than_publishing_one_shot(
        self, s3, shot_detect
    ) -> None:
        key = "map/manifest.json"
        s3.objects[key] = json.dumps({"chunks": []}).encode()
        ctx = FakeContext(
            s3=FakeS3Helpers(client=s3),
            config={
                "mapManifestUri": f"s3://{BUCKET}/{key}",
                "frameStride": 1,
                "sourceFps": 4.0,
            },
        )
        with pytest.raises(shot_detect.ShotDetectError, match="names no chunks"):
            shot_detect.handler.__wrapped__(ctx, FakeInput())

    def test_a_missing_chunk_output_raises(self, s3, shot_detect) -> None:
        """Skipping would leave a gap and move every boundary after it."""
        manifest_uri = _write_map_manifest(s3, [f"s3://{BUCKET}/map/absent.json"])
        ctx = FakeContext(
            s3=FakeS3Helpers(client=s3),
            config={
                "mapManifestUri": manifest_uri,
                "frameStride": 1,
                "sourceFps": 4.0,
            },
        )
        with pytest.raises(shot_detect.ShotDetectError, match="has no output"):
            shot_detect.handler.__wrapped__(ctx, FakeInput())

    def test_a_chunk_output_with_no_data_envelope_raises(self, s3, shot_detect) -> None:
        s3.objects["map/out-0.json"] = json.dumps({"embeddings": {}}).encode()
        manifest_uri = _write_map_manifest(s3, [f"s3://{BUCKET}/map/out-0.json"])
        ctx = FakeContext(
            s3=FakeS3Helpers(client=s3),
            config={
                "mapManifestUri": manifest_uri,
                "frameStride": 1,
                "sourceFps": 4.0,
            },
        )
        with pytest.raises(shot_detect.ShotDetectError, match="no 'data' envelope"):
            shot_detect.handler.__wrapped__(ctx, FakeInput())

    def test_the_centroid_artifact_is_written_and_readable(
        self, s3, shot_detect, artifact_io
    ) -> None:
        """`store-embeddings` reads this; its rows must be service-entry shaped."""
        a, b = [1.0, 0.0], [0.0, 1.0]
        out, _ = self._run(
            s3,
            shot_detect,
            [
                {"first_coarse_index": 0, "vectors": [a, a, a, a]},
                {"first_coarse_index": 4, "vectors": [b, b, b, b]},
            ],
            artifact_io,
        )
        rows = list(artifact_io.read_artifact(s3, out.data["centroids"]))
        assert rows, "no centroids were written"
        assert set(rows[0]) == {"vector", "metadata"}
        assert "key" not in rows[0], "keys belong to store-embeddings"

    def test_the_asset_id_reaches_the_output_for_the_store_step(
        self, s3, shot_detect, artifact_io
    ) -> None:
        a = [1.0, 0.0]
        out, _ = self._run(
            s3,
            shot_detect,
            [{"first_coarse_index": 0, "vectors": [a, a, a]}],
            artifact_io,
        )
        assert out.data["asset_id"] == "asset-1"
        assert out.data["modality"] == "video"
