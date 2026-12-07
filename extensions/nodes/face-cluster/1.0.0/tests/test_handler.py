"""Tests for ``face-cluster``.

Three invariants, each of which fails silently if reversed:

* **The transient collection is deleted, including on the failure path.** It holds face
  vectors, so a leak is a privacy liability rather than a cost one. The sweeper is the
  backstop, not the plan.
* **Every crop is indexed before any crop is searched.** The by-image design had to
  search before indexing or a crop matched itself at 100% — and being forced, that
  ordering was also strictly sequential, which is what made the node time out on real
  content. Inverting it is safe because self-matches were never handled by the ordering:
  a match is discarded when its face belongs to the same track as the query.
* **A symmetric pair counts once.** Searching a complete collection finds each pair from
  both ends; counting both would halve the corroboration bar and merge two people on
  noise.
* **Cluster ids are stable within the run**, because the id is the join key through
  ``face-name`` → ``face-suggest`` → ``face-resolve`` and the thing the mint idempotency
  key is derived from. An id that depended on iteration order would make a retried
  ``face-resolve`` chunk mint duplicates.
"""

from __future__ import annotations

import gzip
import json
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock, patch

import handler as h
import pytest
from handler import handler

BUCKET = "mlake-dev-pipeline-data"
RUN_PREFIX = "tenants/t-1/runs/nr-1/artifacts"


class FakeImage:
    def __init__(self, width: int = 1920, height: int = 1080, body: bytes = b"") -> None:
        self.width = width
        self.height = height
        self.bands = 3
        # Carried through decode → crop → encode so a crop's bytes identify the FRAME it
        # came from. That is what lets FakeRekognition hand out a deterministic face id:
        # indexing now happens concurrently, so an id derived from call order would
        # differ run to run and no assertion about which crop matched which could hold.
        self.body = body

    def crop(self, *_args: Any) -> FakeImage:
        return self


class FakeImaging:
    CROP_JPEG_QUALITY = 95

    def decode(self, body: bytes) -> FakeImage:
        return FakeImage(body=body)

    def encode_jpeg(self, image: FakeImage, *, quality: int = 90) -> bytes:
        return image.body

    def crop(self, image: FakeImage, box: dict, *, padding: float = 0.25) -> FakeImage:
        return image


class FakeS3Client:
    def __init__(self, objects: dict[str, bytes] | None = None) -> None:
        self.objects = dict(objects or {})
        self.puts: list[str] = []

    def get_object(self, *, Bucket: str, Key: str) -> dict:  # noqa: N803
        if Key not in self.objects:
            raise RuntimeError(f"NoSuchKey: {Key}")
        return {"Body": _Bytes(self.objects[Key])}

    def put_object(self, *, Bucket: str, Key: str, Body: bytes, **kw: Any) -> dict:  # noqa: N803
        self.objects[Key] = Body
        self.puts.append(Key)
        return {}


class _Bytes:
    def __init__(self, raw: bytes) -> None:
        self._raw = raw

    def read(self) -> bytes:
        return self._raw


class FakeRekognition:
    """A transient collection whose face ids are derived from the crop, not from order.

    Every method is guarded by a lock and every id is a pure function of its input,
    because the node now indexes and searches through a thread pool. A fake that numbered
    faces by call count would hand out ids that depended on which thread won, and no test
    could then say "the crop of frame 5 matched the crop of frame 1".

    ``matches`` is keyed by the QUERY face id: ``{"face-frame-5": [...]}``.
    """

    def __init__(
        self,
        *,
        matches: dict[str, list[dict]] | None = None,
        fail_index: bool = False,
        unindexable: set[str] | None = None,
        index_box: dict[str, float] | None = None,
    ) -> None:
        #: The box ``index_faces`` reports for the face it indexed. Defaults to the
        #: subject's own footprint in a crop cut with ``CROP_PADDING`` — centred,
        #: ``1/1.5`` of each edge — because that is what a crop holding its subject
        #: looks like. Override it to model the crop whose largest face is a
        #: neighbour's: the node accepts a face id only when this box says the face is
        #: the crop's subject.
        self.index_box = index_box or {
            "Left": 1 / 6,
            "Top": 1 / 6,
            "Width": 2 / 3,
            "Height": 2 / 3,
        }
        self.order: list[str] = []
        self.created: list[str] = []
        self.deleted: list[str] = []
        self.matches = matches or {}
        self.searched: list[str] = []
        self.search_thresholds: list[float | None] = []
        self.indexed: list[str] = []
        self.fail_index = fail_index
        #: Crop bodies Rekognition refuses outright, as it does for a crop it cannot find
        #: a face in.
        self.unindexable = unindexable or set()
        self._lock = threading.Lock()
        #: Peak simultaneous calls, PER PHASE, which is how the concurrency knob is
        #: observed. A node that read the config but never passed it to the pool would
        #: otherwise look identical from the outside — and concurrency is the entire fix
        #: here. Per phase and not just overall, because parallelising one phase while
        #: leaving the other serial still leaves the node past its timeout.
        self.in_flight: dict[str, int] = {"index": 0, "search": 0}
        self.peak_in_flight: dict[str, int] = {"index": 0, "search": 0}
        #: Held while a call is "in progress" so overlap is real rather than incidental.
        self.hold = 0.0

    def _enter(self, phase: str) -> None:
        with self._lock:
            self.in_flight[phase] += 1
            self.peak_in_flight[phase] = max(self.peak_in_flight[phase], self.in_flight[phase])
        if self.hold:
            time.sleep(self.hold)

    def _exit(self, phase: str) -> None:
        with self._lock:
            self.in_flight[phase] -= 1

    @staticmethod
    def face_id(crop: bytes) -> str:
        return f"face-{crop.decode()}"

    def create_collection(self, *, CollectionId: str) -> dict:  # noqa: N803
        with self._lock:
            self.order.append("create")
            self.created.append(CollectionId)
        return {"FaceModelVersion": "7.0"}

    def index_faces(self, *, Image: dict, **_kwargs: Any) -> dict:  # noqa: N803
        crop = Image["Bytes"]
        self._enter("index")
        try:
            with self._lock:
                self.order.append("index")
                if self.fail_index:
                    raise RuntimeError("throttled")
                if crop.decode() in self.unindexable:
                    raise _InvalidParameterException(
                        "An error occurred (InvalidParameterException) when calling the "
                        "IndexFaces operation: There are no faces in the image. "
                        "Should be at least 1."
                    )
                self.indexed.append(self.face_id(crop))
            return {
                "FaceRecords": [
                    {
                        "Face": {
                            "FaceId": self.face_id(crop),
                            # The box of a crop's own SUBJECT (1.1.1). A crop is cut
                            # around one face with CROP_PADDING on each side, so a
                            # subject re-detected in it is centred and covers
                            # 1/(1+2*0.25) of each edge. Returning this by default is
                            # what makes the fake a crop that holds its subject;
                            # `index_box` overrides it to model one that does not.
                            "BoundingBox": dict(self.index_box),
                        }
                    }
                ]
            }
        finally:
            self._exit("index")

    def search_faces(self, *, FaceId: str, **_kwargs: Any) -> dict:  # noqa: N803
        self._enter("search")
        try:
            with self._lock:
                self.order.append("search")
                self.searched.append(FaceId)
                self.search_thresholds.append(_kwargs.get("FaceMatchThreshold"))
            return {"FaceMatches": self.matches.get(FaceId, [])}
        finally:
            self._exit("search")

    def delete_collection(self, *, CollectionId: str) -> dict:  # noqa: N803
        with self._lock:
            self.order.append("delete")
            self.deleted.append(CollectionId)
        return {}


class _InvalidParameterException(Exception):
    """Named to match what botocore synthesises, which is how the node recognises it."""

    __name__ = "InvalidParameterException"


# botocore's generated classes are matched by `type(exc).__name__`, so the CLASS must
# carry the name — setting it on the instance is not enough.
_InvalidParameterException.__name__ = "InvalidParameterException"


class _Response:
    def __init__(self, status_code: int, body: dict) -> None:
        self.status_code = status_code
        self._body = body

    def json(self) -> dict:
        return self._body


class FakeEntitiesHttp:
    """The entities transient-collections routes (1.2.0), recording into the fake
    Rekognition so the lifecycle assertions read one list."""

    def __init__(self, rekognition: Any, *, mode_code: str = "") -> None:
        self.rekognition = rekognition
        self.mode_code = mode_code
        self.posts: list[dict] = []
        self.deletes: list[str] = []
        self.fail_delete = False

    def post(self, url: str, json: dict | None = None, **_kwargs: Any) -> _Response:
        assert url.endswith("/v1/entities/faces/transient-collections")
        self.posts.append(json or {})
        if self.mode_code:
            return _Response(409, {"error": {"code": self.mode_code}})
        collection_id = f"mlake-dev-ft-run-abcd1234-{json['key']}"
        self.rekognition.create_collection(CollectionId=collection_id)
        return _Response(200, {"data": {"collectionId": collection_id, "created": True}})

    def delete(self, url: str, **_kwargs: Any) -> _Response:
        collection_id = url.rsplit("/", 1)[-1]
        self.deletes.append(collection_id)
        if self.fail_delete:
            raise RuntimeError("denied")
        self.rekognition.delete_collection(CollectionId=collection_id)
        return _Response(200, {"data": {"collectionId": collection_id, "deleted": True}})


@dataclass
class FakeS3Helpers:
    client: Any = None


@dataclass
class FakeNodeContext:
    pipeline_id: str = "p-1"
    execution_id: str = "e-1"
    correlation_id: str = "c-1"
    tenant_id: str = "t-1"
    node_id: str = "face-cluster"
    instance_id: str = "n_face_cluster"
    version: str = "1.0.0"
    node_run_id: str = "nr-1"
    config: dict = field(default_factory=dict)
    s3: Any = None
    http: Any = None
    logger: Any = None
    rekognition: Any = None
    data_bucket: str = BUCKET


@dataclass
class FakeNodeInput:
    data: dict = field(default_factory=dict)


def _write_artifact(client: FakeS3Client, stage: str, rows: list[dict]) -> dict[str, Any]:
    """Put a real gzipped-JSONL artifact into the fake S3 and return its reference."""
    import hashlib

    prefix = f"{RUN_PREFIX}/{stage}/"
    body = b"".join(
        json.dumps(row, sort_keys=True, separators=(",", ":")).encode("utf-8") + b"\n"
        for row in rows
    )
    parts = []
    if rows:
        payload = gzip.compress(body)
        client.objects[f"{prefix}part-00000.jsonl.gz"] = payload
        parts.append(
            {
                "name": "part-00000.jsonl.gz",
                "items": len(rows),
                "sha256": hashlib.sha256(payload).hexdigest(),
                "bytes": len(payload),
            }
        )
    manifest = {
        "schema_version": 1,
        "stage": stage,
        "run_id": "nr-1",
        "tenant_id": "t-1",
        "producer": {},
        "parts": parts,
        "total_items": len(rows),
        "created_at": "2026-08-13T00:00:00+00:00",
    }
    manifest_bytes = json.dumps(manifest, sort_keys=True).encode("utf-8")
    client.objects[f"{prefix}manifest.json"] = manifest_bytes
    return {
        "uri": f"s3://{BUCKET}/{prefix}manifest.json",
        "schema_version": 1,
        "total_items": len(rows),
        "parts": len(parts),
        "sha256": hashlib.sha256(manifest_bytes).hexdigest(),
    }


def _track(track_id: str, *, frames: list[int], screen_time: int = 3000) -> dict:
    return {
        "track_id": track_id,
        "frame_start": min(frames),
        "frame_end": max(frames),
        "frame_count": len(frames),
        "screen_time_ms": screen_time,
        "pose_ok_count": len(frames),
        "best_frames": [
            {
                "frame_index": frame,
                "box": {"Left": 0.1, "Top": 0.1, "Width": 0.2, "Height": 0.2},
                "quality_rank": rank + 1,
            }
            for rank, frame in enumerate(frames)
        ],
    }


def _setup(
    tracks: list[dict],
    config_extra: dict | None = None,
    *,
    mode_code: str = "",
    **kwargs: Any,
):
    kwargs_mode = mode_code
    client = FakeS3Client()
    frames = [
        {"frame_index": index, "key": f"frames/frame_{index:07d}.jpg"} for index in range(1, 20)
    ]
    for frame in frames:
        # Distinct per frame, and carried through the imaging stub, so a crop's face id
        # says which frame it came from: frame 5 becomes "face-frame-5".
        client.objects[frame["key"]] = f"frame-{frame['frame_index']}".encode()
    tracks_ref = _write_artifact(client, "track", tracks)
    frames_ref = _write_artifact(client, "frames", frames)
    rekognition = FakeRekognition(**kwargs)
    ctx = FakeNodeContext(
        config={
            "assetId": "asset-1",
            "tracksArtifact": tracks_ref,
            "framesArtifact": frames_ref,
            **(config_extra or {}),
        },
        s3=FakeS3Helpers(client=client),
        logger=MagicMock(),
        rekognition=rekognition,
        http=FakeEntitiesHttp(rekognition, mode_code=kwargs_mode),
    )
    return ctx, client, rekognition


def _cluster_rows(client: FakeS3Client) -> list[dict[str, Any]]:
    manifest_key = next(
        key for key in client.puts if key.endswith("manifest.json") and "/cluster/" in key
    )
    manifest = json.loads(client.objects[manifest_key])
    prefix = manifest_key[: -len("manifest.json")]
    rows: list[dict[str, Any]] = []
    for part in manifest["parts"]:
        decoded = gzip.decompress(client.objects[prefix + part["name"]]).decode("utf-8")
        rows.extend(json.loads(line) for line in decoded.splitlines() if line.strip())
    return rows


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("RESOURCE_PREFIX", "mlake")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("ENTITIES_SERVICE_URL", "https://api.example")
    monkeypatch.setattr("handler._load_imaging", lambda: FakeImaging())


class TestTransientCollectionLifecycle:
    def test_the_collection_is_created_and_deleted(self):
        ctx, _client, rekognition = _setup([_track("t1", frames=[1, 2])])
        result = handler.__wrapped__(ctx, FakeNodeInput())
        assert rekognition.created == rekognition.deleted
        assert result.data["transient_collection_id"] == rekognition.created[0]

    def test_the_collection_is_opened_through_the_entities_route(self):
        """1.2.0: the entities domain creates and registers the per-run collection; the
        node sends scope run, its run id as the key and a policyRef + runId."""
        ctx, _client, rekognition = _setup([_track("t1", frames=[1])])
        handler.__wrapped__(ctx, FakeNodeInput())
        body = ctx.http.posts[0]
        assert body["scope"] == "run"
        assert body["key"] == "nr-1"
        assert body["authorization"] == {"policyRef": h.POLICY_REF, "runId": "nr-1"}
        assert rekognition.created[0].startswith("mlake-dev-ft-run-")
        assert ctx.http.deletes == rekognition.created

    def test_the_node_never_calls_create_or_delete_collection_itself(self):
        source = Path(h.__file__).read_text()
        assert "create_collection(" not in source
        assert ".delete_collection(" not in source

    def test_the_collection_is_deleted_even_when_indexing_fails(self):
        """A leaked collection holds face vectors. The sweeper is the backstop, not the
        plan."""
        ctx, _client, rekognition = _setup([_track("t1", frames=[1])], fail_index=True)
        with pytest.raises(RuntimeError, match="throttled"):
            handler.__wrapped__(ctx, FakeNodeInput())
        assert rekognition.deleted == rekognition.created

    def test_a_failed_delete_does_not_mask_the_run_outcome(self):
        ctx, _client, _rekognition = _setup([_track("t1", frames=[1])])
        ctx.http.fail_delete = True
        result = handler.__wrapped__(ctx, FakeNodeInput())
        assert result.data["cluster_count"] == 1

    def test_faces_off_skips_with_an_empty_clusters_artifact(self):
        """A 409 FACES_OFF from the open: nothing is indexed, nothing is created."""
        ctx, client, rekognition = _setup([_track("t1", frames=[1])], mode_code="FACES_OFF")
        result = handler.__wrapped__(ctx, FakeNodeInput())
        assert result.data["skipped"] == "faces_off"
        assert result.data["cluster_count"] == 0
        assert rekognition.created == []
        assert rekognition.indexed == []
        assert _cluster_rows(client) == []

    def test_a_missing_entities_url_is_refused(self, monkeypatch):
        monkeypatch.delenv("ENTITIES_SERVICE_URL", raising=False)
        monkeypatch.delenv("ASSET_SERVICE_URL", raising=False)
        ctx, _client, _rek = _setup([_track("t1", frames=[1])])
        with pytest.raises(RuntimeError, match="ENTITIES_SERVICE_URL"):
            handler.__wrapped__(ctx, FakeNodeInput())


class TestIndexBeforeSearch:
    """The dependency the sequential design could not escape, and how it was removed.

    Search-by-image had to precede index or a crop matched itself at 100%. That forced
    strict sequencing, and the work is ~2 Rekognition round-trips per crop — so a
    53-minute drama that yielded 1,773 tracks needed ~79 minutes of serial calls against
    Lambda's 15-minute ceiling and timed out three times.

    Indexing everything FIRST and then searching by face id inverts the order, which is
    safe because self-matches were never handled by the ordering: they are discarded
    because the matched face belongs to the same track as the query.
    """

    def test_every_crop_is_indexed_before_any_crop_is_searched(self):
        ctx, _client, rekognition = _setup(
            [_track("t1", frames=[1, 2]), _track("t2", frames=[5, 6])]
        )
        handler.__wrapped__(ctx, FakeNodeInput())
        assert rekognition.order[0] == "create"
        assert rekognition.order[-1] == "delete"
        phases = [stage for stage in rekognition.order if stage in ("index", "search")]
        assert phases == ["index"] * 4 + ["search"] * 4

    def test_the_search_is_by_face_id_not_by_image(self):
        """No image bytes, so a crop is freed as soon as it is indexed instead of being
        held for a second pass; no second face detection per crop; and it cannot fail on
        detectability, which is what made the by-image search unreliable here."""
        ctx, _client, rekognition = _setup([_track("t1", frames=[3])])
        handler.__wrapped__(ctx, FakeNodeInput())
        assert rekognition.searched == ["face-frame-3"]
        assert not hasattr(rekognition, "search_faces_by_image")

    def test_every_indexed_crop_is_also_searched(self):
        ctx, _client, rekognition = _setup([_track("t1", frames=[1, 2, 3])])
        handler.__wrapped__(ctx, FakeNodeInput())
        assert sorted(rekognition.searched) == sorted(rekognition.indexed)

    def test_a_crop_rekognition_refuses_is_never_searched(self):
        """IndexFaces is the one detectability gate. The by-image design paid for a
        search first and learned the same thing one call later."""
        ctx, _client, rekognition = _setup([_track("t1", frames=[1, 2])], unindexable={"frame-1"})
        result = handler.__wrapped__(ctx, FakeNodeInput())
        assert rekognition.searched == ["face-frame-2"]
        assert result.data["unsearchable_crop_count"] == 1

    def test_a_crop_that_finds_only_its_own_track_is_not_a_merge(self):
        """The guard that makes inverting the order safe. Both crops of t1 are in the
        collection when either searches, so each finds the other — and itself."""
        ctx, _client, _rek = _setup(
            [_track("t1", frames=[1, 2])],
            matches={
                "face-frame-1": [
                    {"Face": {"FaceId": "face-frame-1"}, "Similarity": 100.0},
                    {"Face": {"FaceId": "face-frame-2"}, "Similarity": 99.0},
                ],
                "face-frame-2": [
                    {"Face": {"FaceId": "face-frame-1"}, "Similarity": 99.0},
                ],
            },
        )
        result = handler.__wrapped__(ctx, FakeNodeInput())
        assert result.data["cluster_count"] == 1
        assert result.data["track_count"] == 1


class TestConcurrency:
    def test_calls_really_do_overlap(self):
        """The fix IS the concurrency: ~79 minutes of serial Rekognition round-trips had
        to fit inside a 15-minute ceiling. A node that read the config and then called
        sequentially would look identical in every other assertion here."""
        tracks = [_track(f"t{n}", frames=[n]) for n in range(1, 9)]
        ctx, _client, rekognition = _setup(tracks)
        ctx.config["concurrency"] = 8
        rekognition.hold = 0.02
        handler.__wrapped__(ctx, FakeNodeInput())
        # BOTH phases, separately: leaving either one serial leaves the node past its
        # timeout, and an overall peak would be satisfied by whichever phase was fixed.
        assert rekognition.peak_in_flight["index"] > 1
        assert rekognition.peak_in_flight["search"] > 1

    def test_the_configured_concurrency_is_the_ceiling(self):
        """Not decorative: `IndexFaces` and `SearchFaces` share one account-wide TPS quota
        with every other execution, so an operator lowering this must actually lower it."""
        tracks = [_track(f"t{n}", frames=[n]) for n in range(1, 9)]
        ctx, _client, rekognition = _setup(tracks)
        ctx.config["concurrency"] = 1
        rekognition.hold = 0.01
        handler.__wrapped__(ctx, FakeNodeInput())
        assert rekognition.peak_in_flight == {"index": 1, "search": 1}

    def test_the_result_does_not_depend_on_the_thread_count(self):
        """Concurrency is what brings the node inside its timeout, so it must not also
        change the answer. Cluster ids are positional and are the join key downstream."""
        tracks = [_track(f"t{n}", frames=[n]) for n in range(1, 8)]
        matches = {
            "face-frame-2": [{"Face": {"FaceId": "face-frame-1"}, "Similarity": 97.0}],
            "face-frame-6": [{"Face": {"FaceId": "face-frame-4"}, "Similarity": 96.0}],
        }
        outcomes = []
        for concurrency in (1, 4, 16):
            ctx, client, _rek = _setup(tracks, matches=matches)
            ctx.config["concurrency"] = concurrency
            handler.__wrapped__(ctx, FakeNodeInput())
            outcomes.append(
                [
                    (row["cluster_id"], tuple(sorted(row["track_ids"])))
                    for row in _cluster_rows(client)
                ]
            )
        assert outcomes[0] == outcomes[1] == outcomes[2]
        assert outcomes[0] == [
            ("cl-0000", ("t1", "t2")),
            ("cl-0001", ("t3",)),
            ("cl-0002", ("t4", "t6")),
            ("cl-0003", ("t5",)),
            ("cl-0004", ("t7",)),
        ]

    def test_a_symmetric_pair_counts_once_not_twice(self):
        """Searching a COMPLETE collection is symmetric: A finds B and B finds A. Counting
        both would double every pair's weak-observation count and so halve the
        corroboration bar merge_clusters applies — two people would merge on noise.

        One weak observation must not merge; it does not, even though the fake returns the
        pair in both directions.
        """
        weak = 78.0
        ctx, _client, _rek = _setup(
            [_track("t1", frames=[1]), _track("t2", frames=[5])],
            matches={
                "face-frame-1": [{"Face": {"FaceId": "face-frame-5"}, "Similarity": weak}],
                "face-frame-5": [{"Face": {"FaceId": "face-frame-1"}, "Similarity": weak}],
            },
        )
        result = handler.__wrapped__(ctx, FakeNodeInput())
        assert result.data["cluster_count"] == 2

    def test_distinct_crop_pairs_still_corroborate(self):
        """Deduplication is per CROP PAIR, not per track pair — repetition across
        different crops is exactly the evidence the weak tier is built on."""
        ctx, _client, _rek = _setup(
            [_track("t1", frames=[1, 2, 3]), _track("t2", frames=[5, 6, 7])],
            matches={
                f"face-frame-{a}": [
                    {"Face": {"FaceId": f"face-frame-{b}"}, "Similarity": 78.0} for b in (5, 6, 7)
                ]
                for a in (1, 2, 3)
            },
        )
        result = handler.__wrapped__(ctx, FakeNodeInput())
        assert result.data["cluster_count"] == 1


class TestClustering:
    def test_unrelated_tracks_stay_separate(self):
        ctx, client, _rek = _setup([_track("t1", frames=[1]), _track("t2", frames=[5])])
        result = handler.__wrapped__(ctx, FakeNodeInput())
        assert result.data["cluster_count"] == 2
        assert {row["cluster_id"] for row in _cluster_rows(client)} == {
            "cl-0000",
            "cl-0001",
        }

    def test_a_strong_match_merges_two_tracks(self):
        ctx, client, _rek = _setup(
            [_track("t1", frames=[1]), _track("t2", frames=[5])],
            # t2's crop finds t1's indexed vector.
            matches={"face-frame-5": [{"Face": {"FaceId": "face-frame-1"}, "Similarity": 96.0}]},
        )
        result = handler.__wrapped__(ctx, FakeNodeInput())
        assert result.data["cluster_count"] == 1
        row = _cluster_rows(client)[0]
        assert sorted(row["track_ids"]) == ["t1", "t2"]
        assert row["total_screen_time_ms"] == 6000

    def test_a_single_weak_match_does_not_merge(self):
        ctx, _client, _rek = _setup(
            [_track("t1", frames=[1]), _track("t2", frames=[5])],
            matches={"face-frame-5": [{"Face": {"FaceId": "face-frame-1"}, "Similarity": 78.0}]},
        )
        result = handler.__wrapped__(ctx, FakeNodeInput())
        assert result.data["cluster_count"] == 2

    def test_cluster_ids_are_positional_and_stable(self):
        """The id is the join key through face-name → face-suggest → face-resolve, and
        what the mint idempotency key is derived from. An order-dependent id would make
        a retried chunk mint duplicates."""
        ctx, client, _rek = _setup(
            [
                _track("t1", frames=[1]),
                _track("t2", frames=[5]),
                _track("t3", frames=[9]),
            ]
        )
        handler.__wrapped__(ctx, FakeNodeInput())
        rows = _cluster_rows(client)
        assert [row["cluster_id"] for row in rows] == ["cl-0000", "cl-0001", "cl-0002"]

    def test_recurrence_is_flagged_by_track_count(self):
        """Tracks, not frames: 200 consecutive frames of one person standing still is one
        appearance, and counting frames would mint an identity from a single shot."""
        ctx, client, _rek = _setup(
            [
                _track("t1", frames=[1]),
                _track("t2", frames=[5]),
                _track("t3", frames=[9]),
            ],
            matches={
                "face-frame-5": [{"Face": {"FaceId": "face-frame-1"}, "Similarity": 96.0}],
                "face-frame-9": [{"Face": {"FaceId": "face-frame-1"}, "Similarity": 96.0}],
            },
        )
        result = handler.__wrapped__(ctx, FakeNodeInput())
        assert result.data["recurring_cluster_count"] == 1
        assert _cluster_rows(client)[0]["recurring"] is True

    def test_a_two_track_cluster_is_not_recurring(self):
        ctx, client, _rek = _setup(
            [_track("t1", frames=[1]), _track("t2", frames=[5])],
            matches={"face-frame-5": [{"Face": {"FaceId": "face-frame-1"}, "Similarity": 96.0}]},
        )
        result = handler.__wrapped__(ctx, FakeNodeInput())
        assert result.data["recurring_cluster_count"] == 0
        assert _cluster_rows(client)[0]["recurring"] is False


class TestEmptyAsset:
    def test_zero_tracks_writes_a_real_empty_artifact(self):
        """ "This asset has no faces in it" is a legitimate result, and a real artifact
        with zero rows says so — distinctly from "this stage did not run"."""
        ctx, client, rekognition = _setup([])
        result = handler.__wrapped__(ctx, FakeNodeInput())
        assert result.data["cluster_count"] == 0
        assert result.data["clusters"]["total_items"] == 0
        # No collection is created for an asset with nothing to cluster.
        assert rekognition.created == []


class TestACropRekognitionRejectsCostsOneCropNotTheRun:
    """`DetectFaces` on the packed grid and the detection inside `IndexFaces` are
    different calls on different images, and they do not have to agree: a face found at
    grid scale can be too small or too oblique to re-detect once it is cut out alone.
    Rekognition then answers
    ``InvalidParameterException: There are no faces in the image. Should be at least 1``.

    Unhandled, that ended a real 30-minute execution *after* detection and tracking had
    already succeeded — the most expensive possible moment to learn that one frame of one
    track was unusable.

    The tolerance sits on ``IndexFaces`` because that is now the single detectability
    gate: a crop refused here is never searched at all. The earlier by-image design paid
    for a search first and learned the same thing one call later.
    """

    class InvalidParameterException(Exception):
        """Named exactly as botocore synthesises it — the node matches on the class NAME
        because it cannot import a runtime-generated type."""

    @staticmethod
    def _mod():
        import importlib.util
        import sys
        from pathlib import Path

        path = Path(__file__).resolve().parents[1] / "src" / "handler.py"
        spec = importlib.util.spec_from_file_location("fc_handler_probe", path)
        assert spec and spec.loader
        module = importlib.util.module_from_spec(spec)
        sys.modules["fc_handler_probe"] = module
        spec.loader.exec_module(module)
        return module

    def test_an_invalid_parameter_exception_returns_none(self) -> None:
        mod = self._mod()

        class Rek:
            def index_faces(self, **_):
                raise TestACropRekognitionRejectsCostsOneCropNotTheRun.InvalidParameterException(
                    "There are no faces in the image. Should be at least 1."
                )

        assert mod._index_tolerant(Rek(), "c", b"crop") is None

    def test_an_indexable_crop_returns_its_face_id_and_box(self) -> None:
        """The BOX comes back with the id (1.1.1). It arrives in the same response, and
        it is the only evidence available that the face stored under this track's id is
        this track's face rather than a neighbour who was larger in the crop."""
        mod = self._mod()
        box = {"Left": 0.2, "Top": 0.2, "Width": 0.6, "Height": 0.6}

        class Rek:
            def index_faces(self, **_):
                return {"FaceRecords": [{"Face": {"FaceId": "f-1", "BoundingBox": box}}]}

        assert mod._index_tolerant(Rek(), "c", b"crop") == ("f-1", box)

    def test_an_empty_face_record_is_distinct_from_a_refusal(self) -> None:
        """An empty id is "the call succeeded and found nothing"; `None` is "Rekognition
        refused the image". Only the second is counted as an unsearchable crop, so the
        reported count means what it says."""
        mod = self._mod()

        class Rek:
            def index_faces(self, **_):
                return {"FaceRecords": []}

        assert mod._index_tolerant(Rek(), "c", b"crop") == ("", {})

    def test_any_other_error_still_ends_the_run(self) -> None:
        """A throttle or a permissions failure is the run's real outcome. Swallowing it
        would turn a broken deployment into a silently empty clustering result — clusters
        built from no evidence, with nothing to show why."""
        mod = self._mod()

        class Throttled(Exception):
            pass

        class Rek:
            def index_faces(self, **_):
                raise Throttled("Rate exceeded")

        with pytest.raises(Throttled):
            mod._index_tolerant(Rek(), "c", b"crop")

    def test_it_is_matched_by_exception_name_not_by_message(self) -> None:
        """botocore synthesises these classes at runtime, so the node cannot import the
        type. Matching the NAME is the available check; matching the message would break
        the first time AWS reworded it."""
        mod = self._mod()

        class InvalidParameterException(Exception):
            pass

        class Rek:
            def index_faces(self, **_):
                raise InvalidParameterException("some other wording entirely")

        assert mod._index_tolerant(Rek(), "c", b"crop") is None


class TestTheConfiguredSearchThresholdReachesRekognition:
    """The search decides what the merge is even allowed to see.

    `merge_clusters` filters weak observations at `searchThreshold`, but the `SearchFaces`
    call was pinned to `SANDBOX_SEARCH_THRESHOLD`. Raising the setting was merely wasteful
    — the merge discarded what the search over-returned. LOWERING it did nothing at all:
    Rekognition never returned matches beneath the default, so the merge could not see
    them, and an operator who widened the net got exactly the old behaviour back.
    """

    def test_the_default_is_used_when_nothing_is_configured(self):
        ctx, _client, rekognition = _setup([_track("t1", frames=[1, 2])])
        handler.__wrapped__(ctx, FakeNodeInput())
        assert rekognition.search_thresholds
        assert set(rekognition.search_thresholds) == {h.SANDBOX_SEARCH_THRESHOLD}

    def test_a_LOWERED_threshold_actually_reaches_the_search(self):
        """The case that silently did nothing before."""
        lowered = h.SANDBOX_SEARCH_THRESHOLD - 15
        ctx, _client, rekognition = _setup(
            [_track("t1", frames=[1, 2])], config_extra={"searchThreshold": lowered}
        )
        handler.__wrapped__(ctx, FakeNodeInput())
        assert set(rekognition.search_thresholds) == {lowered}

    def test_a_RAISED_threshold_also_reaches_the_search(self):
        raised = h.SANDBOX_SEARCH_THRESHOLD + 5
        ctx, _client, rekognition = _setup(
            [_track("t1", frames=[1, 2])], config_extra={"searchThreshold": raised}
        )
        handler.__wrapped__(ctx, FakeNodeInput())
        assert set(rekognition.search_thresholds) == {raised}

    def test_the_search_and_the_merge_are_given_the_SAME_value(self):
        """The invariant, not just the plumbing: one resolved value feeds both, so they
        cannot drift apart the way a second `config_number` call would allow."""
        configured = h.SANDBOX_SEARCH_THRESHOLD - 7
        ctx, _client, rekognition = _setup(
            [_track("t1", frames=[1, 2])], config_extra={"searchThreshold": configured}
        )
        with patch.object(h, "merge_clusters", wraps=h.merge_clusters) as spy:
            handler.__wrapped__(ctx, FakeNodeInput())
        assert spy.call_args.kwargs["weak_threshold"] == configured
        assert set(rekognition.search_thresholds) == {configured}


class TestPresenceIsNotTheSpan:
    """`frame_intervals` — WHEN the person is on screen, not the span they are inside.

    `frame_start`/`frame_end` are a bounding box over the member tracks, and on real
    material they overstate presence badly: measured on a 719 s programme one cluster
    spanned 349 s for 22 s of footage (6.3%), two others ran 42.8% and 21.9%. Anything
    correlating a cluster to a timeline by the span alone attributes the person to
    footage they never appear in — 8 of 21 scene-person links on that programme.

    These tests pin the two properties a consumer actually relies on: the intervals are
    DISJOINT and SORTED (so they can be summed and bisected), and their union never
    exceeds the span (so the field can only ever narrow a claim, never widen it).
    """

    def test_a_gap_between_tracks_is_not_claimed_as_presence(self):
        """The whole point. One cluster, two tracks, nothing in between."""
        ctx, client, _rek = _setup(
            [_track("t1", frames=[1, 2]), _track("t2", frames=[14, 15])],
            matches={"face-frame-14": [{"Face": {"FaceId": "face-frame-1"}, "Similarity": 96.0}]},
        )
        result = handler.__wrapped__(ctx, FakeNodeInput())
        assert result.data["cluster_count"] == 1
        row = _cluster_rows(client)[0]
        # The span says 1..15 — fifteen frames. The presence is four.
        assert [row["frame_start"], row["frame_end"]] == [1, 15]
        assert row["frame_intervals"] == [[1, 2], [14, 15]]

    def test_adjacent_tracks_are_one_interval(self):
        """A track ends at the last frame the face was SEEN in, so a track ending at 2
        and one starting at 3 are continuous presence interrupted by a shot cut.
        Reporting them separately would be arithmetically defensible and would
        misdescribe the footage."""
        assert h._merge_frame_ranges(
            [_track("t1", frames=[1, 2]), _track("t2", frames=[3, 4])]
        ) == [[1, 4]]

    def test_a_one_frame_hole_is_still_a_hole(self):
        """The adjacency rule is `next_start <= end + 1`, so end+2 does NOT merge.
        Without this the rule would creep into closing real absences."""
        assert h._merge_frame_ranges(
            [_track("t1", frames=[1, 2]), _track("t2", frames=[4, 5])]
        ) == [[1, 2], [4, 5]]

    def test_overlapping_and_nested_tracks_collapse(self):
        """Two detectors on the same face, and a short track wholly inside a long one.
        A naive merge that only extends the end would emit the nested range twice."""
        assert h._merge_frame_ranges(
            [
                _track("t1", frames=[1, 10]),
                _track("t2", frames=[4, 6]),
                _track("t3", frames=[8, 20]),
            ]
        ) == [[1, 20]]

    def test_out_of_order_tracks_still_produce_sorted_intervals(self):
        """Track order in a cluster follows the merge, not the timeline. A consumer
        bisecting the list would silently miss matches if it were not sorted."""
        merged = h._merge_frame_ranges(
            [
                _track("t3", frames=[30, 31]),
                _track("t1", frames=[1, 2]),
                _track("t2", frames=[15, 16]),
            ]
        )
        assert merged == [[1, 2], [15, 16], [30, 31]]

    def test_the_intervals_are_disjoint_and_within_the_span(self):
        """The invariant, stated as an invariant rather than an expected list: presence
        can narrow the span and never widen it. This is what makes the field safe to
        substitute for the span everywhere."""
        tracks = [
            _track("t1", frames=[1, 4]),
            _track("t2", frames=[3, 7]),
            _track("t3", frames=[12, 12]),
            _track("t4", frames=[13, 19]),
            _track("t5", frames=[25, 26]),
        ]
        merged = h._merge_frame_ranges(tracks)
        # strict=False on purpose: pairing a list with its own tail is one shorter.
        for (_, end), (next_start, _) in zip(merged, merged[1:], strict=False):
            assert next_start > end + 1, f"{merged} is not disjoint with a real gap"
        assert merged[0][0] == min(t["frame_start"] for t in tracks)
        assert merged[-1][1] == max(t["frame_end"] for t in tracks)
        covered = sum(end - start + 1 for start, end in merged)
        span = merged[-1][1] - merged[0][0] + 1
        assert covered <= span

    def test_a_single_track_cluster_is_its_own_interval(self):
        ctx, client, _rek = _setup([_track("t1", frames=[2, 3])])
        handler.__wrapped__(ctx, FakeNodeInput())
        assert _cluster_rows(client)[0]["frame_intervals"] == [[2, 3]]

    def test_no_members_is_an_empty_list_not_a_zero_interval(self):
        """`[[0, 0]]` would read as "present in frame 0", which is a claim. `[]` is the
        absence of one."""
        assert h._merge_frame_ranges([]) == []

    def test_every_row_carries_the_field(self):
        """A consumer branching on the field's presence to decide whether the upstream
        is 1.1.0 must not see it on some rows and not others."""
        ctx, client, _rek = _setup(
            [_track("t1", frames=[1]), _track("t2", frames=[5]), _track("t3", frames=[9])]
        )
        handler.__wrapped__(ctx, FakeNodeInput())
        rows = _cluster_rows(client)
        assert len(rows) == 3
        assert all(row["frame_intervals"] for row in rows)


# ---------------------------------------------------------------------------
# The declared output_schema holds against the real handler (both directions)
# ---------------------------------------------------------------------------
from pathlib import Path  # noqa: E402

from medialake_node_core.output_contract import (  # noqa: E402
    assert_output_matches_manifest,
    load_manifest,
)

_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")


class TestTheDeclarationMatchesTheHandler:
    """1.1.0 declares an `output_schema` where 1.0.0 declared none, and that is what
    makes G15 able to check a reference into this version at all. An EMPTY schema is not
    a neutral default: the gate fails every reference into the node unless the version
    sits on its frozen backlog, and cutting a new version takes it off that list.

    Both directions, because a one-directional check rots in the easy direction: a
    declaration nobody emits reads as a promise, and a key nobody declared is invisible
    to the canvas picker and to every reference check.
    """

    def test_a_clustered_run_emits_exactly_what_is_declared(self):
        ctx, _client, _rek = _setup([_track("t1", frames=[1, 2]), _track("t2", frames=[5, 6])])
        result = handler.__wrapped__(ctx, FakeNodeInput())
        assert_output_matches_manifest(result.data, _MANIFEST, label="clustered")

    def test_the_no_tracks_branch_emits_the_SAME_shape(self):
        """The branch that regressed: it omitted `unsearchable_crop_count`, so the output
        had two shapes and a consumer branching on the key's presence had to know which
        one ran."""
        ctx, _client, _rek = _setup([])
        result = handler.__wrapped__(ctx, FakeNodeInput())
        assert_output_matches_manifest(result.data, _MANIFEST, label="no tracks")


def _track_at(track_id: str, *, frame: int, box: dict[str, float], extra_frames: int = 0) -> dict:
    """A track whose best frames all sit at one place in the picture.

    The gate is about WHERE faces are in a frame, so these tests need boxes they
    choose rather than `_track`'s single fixed box.
    """
    frames = [frame + offset for offset in range(1 + extra_frames)]
    return {
        "track_id": track_id,
        "frame_start": frames[0],
        "frame_end": frames[-1],
        "frame_count": len(frames),
        "screen_time_ms": 3000,
        "pose_ok_count": len(frames),
        "best_frames": [
            {
                "frame_index": index,
                "box": dict(box),
                "quality_rank": rank + 1,
                "pose_ok": True,
            }
            for rank, index in enumerate(frames)
        ],
    }


class TestTheCropGateLooksAtOtherTracks:
    """The crop gate, which 1.1.0 declared and could not reach.

    `IndexFaces(MaxFaces=1)` stores the LARGEST face in the image. A crop holding a
    neighbour therefore enrols the neighbour's vector under this track's id, and a
    later match against it joins two people at genuine high similarity — a strong
    edge, which no amount of corroboration can undo. 1.1.0 scanned the SAME track's
    best frames for a rival detection; a track is a temporal chain of one face and
    holds at most one detection per frame, so it fired on 0 of 2118 real tracks while
    68% of them had a best frame on a frame shared with another track. One cluster
    ended up holding 1410 of those 2118.
    """

    def test_a_neighbour_inside_the_crop_rectangle_refuses_the_frame(self):
        """The defect, reproduced at the unit the node can decide: two faces side by
        side, close enough that one crop contains both."""
        mod = TestACropRekognitionRejectsCostsOneCropNotTheRun._mod()
        subject = {"Left": 0.40, "Top": 0.40, "Width": 0.10, "Height": 0.10}
        neighbour = {"Left": 0.51, "Top": 0.40, "Width": 0.10, "Height": 0.10}
        tracks = [
            _track_at("t1", frame=1, box=subject),
            _track_at("t2", frame=1, box=neighbour),
        ]
        frame_tracks = mod._frame_track_boxes(tracks)
        ordered, refused, fell_back = mod._ordered_frames(tracks[0], frame_tracks)
        assert refused == 1
        # Refused AND falling back: this track has nothing else, and a track that is
        # never indexed cannot be clustered at all.
        assert fell_back is True
        assert [flag for _frame, flag in ordered] == [True]

    def test_a_distant_face_of_the_same_size_does_NOT_refuse_the_frame(self):
        """Why intersection is required and not only size.

        A size-only rule — which is all 1.1.0's comparison was, applied to the wrong
        population — refuses 2548 of 4189 real frames (60.8%), because a frame can hold
        93 distinct tracks and almost none of them are near this crop. Requiring the
        rectangles to overlap brings it to 339 (8.1%).
        """
        mod = TestACropRekognitionRejectsCostsOneCropNotTheRun._mod()
        subject = {"Left": 0.05, "Top": 0.05, "Width": 0.10, "Height": 0.10}
        far_away = {"Left": 0.80, "Top": 0.80, "Width": 0.10, "Height": 0.10}
        tracks = [
            _track_at("t1", frame=1, box=subject),
            _track_at("t2", frame=1, box=far_away),
        ]
        frame_tracks = mod._frame_track_boxes(tracks)
        _ordered, refused, fell_back = mod._ordered_frames(tracks[0], frame_tracks)
        assert refused == 0
        assert fell_back is False

    def test_a_tiny_face_inside_the_crop_does_NOT_refuse_the_frame(self):
        """Overlap alone is not contamination either. `MaxFaces=1` picks the largest
        face, so a face far smaller than the subject cannot win and the crop is still
        this track's."""
        mod = TestACropRekognitionRejectsCostsOneCropNotTheRun._mod()
        subject = {"Left": 0.40, "Top": 0.40, "Width": 0.20, "Height": 0.20}
        speck = {"Left": 0.61, "Top": 0.41, "Width": 0.02, "Height": 0.02}
        tracks = [
            _track_at("t1", frame=1, box=subject),
            _track_at("t2", frame=1, box=speck),
        ]
        frame_tracks = mod._frame_track_boxes(tracks)
        _ordered, refused, _fell_back = mod._ordered_frames(tracks[0], frame_tracks)
        assert refused == 0

    def test_a_tracks_own_detections_never_refuse_each_other(self):
        """The population 1.1.0 looked at, kept harmless. One track's frames are the
        same face by construction; comparing them to each other is what made the gate
        dead code, and must not now make it fire."""
        mod = TestACropRekognitionRejectsCostsOneCropNotTheRun._mod()
        box = {"Left": 0.40, "Top": 0.40, "Width": 0.20, "Height": 0.20}
        tracks = [_track_at("t1", frame=1, box=box, extra_frames=3)]
        frame_tracks = mod._frame_track_boxes(tracks)
        ordered, refused, fell_back = mod._ordered_frames(tracks[0], frame_tracks)
        assert refused == 0
        assert fell_back is False
        assert len(ordered) == 4

    def test_the_gate_never_leaves_a_track_with_nothing(self):
        """A gate that empties the pool trades the blob for a tail of singletons.

        Measured: the gate alone would starve 179 of 2118 tracks. The fallback is also
        ORDERED — least contaminated first — because that ordering is the only thing
        separating a usable fallback from an unusable one.
        """
        mod = TestACropRekognitionRejectsCostsOneCropNotTheRun._mod()
        subject = {"Left": 0.40, "Top": 0.40, "Width": 0.10, "Height": 0.10}
        track = _track_at("t1", frame=1, box=subject, extra_frames=1)
        # Frame 1 holds a face twice the subject's area; frame 2 one merely equal to it.
        # Both contaminate; the second is the lesser evil and must come first.
        others = [
            {
                "track_id": "t2",
                "frame_start": 1,
                "frame_end": 2,
                "frame_count": 2,
                "screen_time_ms": 1000,
                "pose_ok_count": 2,
                "best_frames": [
                    {
                        "frame_index": 1,
                        "box": {
                            "Left": 0.51,
                            "Top": 0.40,
                            "Width": 0.1414,
                            "Height": 0.1414,
                        },
                        "quality_rank": 1,
                        "pose_ok": True,
                    },
                    {
                        "frame_index": 2,
                        "box": {
                            "Left": 0.51,
                            "Top": 0.40,
                            "Width": 0.10,
                            "Height": 0.10,
                        },
                        "quality_rank": 2,
                        "pose_ok": True,
                    },
                ],
            }
        ]
        frame_tracks = mod._frame_track_boxes([track, *others])
        ordered, refused, fell_back = mod._ordered_frames(track, frame_tracks)
        assert refused == 2
        assert fell_back is True
        assert ordered, "a starved track cannot be clustered at all"
        assert [frame["frame_index"] for frame, _flag in ordered] == [2, 1]

    def test_a_frontal_frame_is_preferred_among_the_clean_ones(self):
        """A 3/4 profile is a poor probe, so the clean frames are ordered the way the
        reference's `best_faces` orders them. A preference, not a gate: a track with
        only profile views still gets indexed."""
        mod = TestACropRekognitionRejectsCostsOneCropNotTheRun._mod()
        box = {"Left": 0.40, "Top": 0.40, "Width": 0.10, "Height": 0.10}
        track = _track_at("t1", frame=1, box=box, extra_frames=1)
        track["best_frames"][0]["pose_ok"] = False  # the better-RANKED frame is oblique
        frame_tracks = mod._frame_track_boxes([track])
        ordered, _refused, _fell_back = mod._ordered_frames(track, frame_tracks)
        assert [frame["frame_index"] for frame, _flag in ordered] == [2, 1]

    def test_the_crop_rectangle_is_the_one_imaging_actually_cuts(self):
        """The gate reasons about the PADDED rectangle, clamped to the frame.

        A face at the edge loses padding on that side, so its crop is not centred on
        it. Assuming centring there would both miss intruders and, through
        `_subject_in_crop`, reject the subject's own re-detection.
        """
        mod = TestACropRekognitionRejectsCostsOneCropNotTheRun._mod()
        middle = mod._padded_rect({"Left": 0.40, "Top": 0.40, "Width": 0.20, "Height": 0.20})
        assert middle == pytest.approx((0.35, 0.35, 0.65, 0.65))
        edge = mod._padded_rect({"Left": 0.0, "Top": 0.0, "Width": 0.20, "Height": 0.20})
        assert edge == pytest.approx((0.0, 0.0, 0.25, 0.25))
        # And the subject is then NOT centred in its own crop.
        assert mod._subject_in_crop(
            {"Left": 0.0, "Top": 0.0, "Width": 0.20, "Height": 0.20}
        ) == pytest.approx((0.0, 0.0, 0.8, 0.8))


class TestTheIndexedFaceMustBeTheCropsSubject:
    """The second layer, which is what makes the fallback safe.

    The gate is cheap and runs before the call, but it only knows what the tracker
    found. The box `IndexFaces` returns is the direct evidence, and it costs nothing:
    it arrives in the same response as the face id.
    """

    @staticmethod
    def _mod():
        return TestACropRekognitionRejectsCostsOneCropNotTheRun._mod()

    def test_the_subjects_own_redetection_is_accepted(self):
        mod = self._mod()
        subject = mod._subject_in_crop({"Left": 0.40, "Top": 0.40, "Width": 0.20, "Height": 0.20})
        assert mod._subject_is_dominant(
            {"Left": 1 / 6, "Top": 1 / 6, "Width": 2 / 3, "Height": 2 / 3}, subject
        )

    def test_a_tighter_redetection_is_still_accepted(self):
        """The tracker's box and Rekognition's own detection are different detectors on
        different images and disagree about extent. They do not disagree about which
        face they are looking at, which is why the check is on the CENTRE."""
        mod = self._mod()
        subject = mod._subject_in_crop({"Left": 0.40, "Top": 0.40, "Width": 0.20, "Height": 0.20})
        assert mod._subject_is_dominant(
            {"Left": 0.30, "Top": 0.30, "Width": 0.40, "Height": 0.40}, subject
        )

    def test_a_face_in_the_crops_margin_is_refused(self):
        """The contamination this exists to catch: the largest face in the crop sits off
        to one side, where this track's face is not."""
        mod = self._mod()
        subject = mod._subject_in_crop({"Left": 0.40, "Top": 0.40, "Width": 0.20, "Height": 0.20})
        assert not mod._subject_is_dominant(
            {"Left": 0.74, "Top": 0.20, "Width": 0.26, "Height": 0.50}, subject
        )

    def test_a_small_central_face_is_refused_on_SHARE(self):
        """The case the centre check cannot see. When the subject is not detected at all
        — too soft, too oblique — the only face returned may be a small background one
        that happens to sit near the middle. The crop guarantees its subject 1/1.5 of
        each edge, so no real subject is this small."""
        mod = self._mod()
        subject = mod._subject_in_crop({"Left": 0.40, "Top": 0.40, "Width": 0.20, "Height": 0.20})
        assert not mod._subject_is_dominant(
            {"Left": 0.47, "Top": 0.47, "Width": 0.06, "Height": 0.06}, subject
        )

    def test_a_missing_box_is_refused_rather_than_assumed_fine(self):
        """No box is no evidence. Accepting on absence would make the whole check
        vanish the first time a response shape changed."""
        mod = self._mod()
        assert not mod._subject_is_dominant({}, (0.0, 0.0, 1.0, 1.0))

    def test_a_refused_crop_is_counted_and_not_attributed(self):
        """End to end: the face id exists in the collection, and no track claims it.

        It is deliberately NOT deleted. A vector is reachable only as a match, and
        `_search_all_crops` drops any match whose face id belongs to no track — so an
        unattributed face cannot reach `merge_clusters`.
        """
        ctx, _client, rek = _setup(
            [_track("t1", frames=[1]), _track("t2", frames=[5])],
            # Both crops' largest face sits in the margin: a neighbour, not the subject.
            index_box={"Left": 0.78, "Top": 0.10, "Width": 0.22, "Height": 0.40},
            matches={"face-frame-5": [{"Face": {"FaceId": "face-frame-1"}, "Similarity": 99.0}]},
        )
        result = handler.__wrapped__(ctx, FakeNodeInput())
        assert rek.indexed, "the crops were indexed; what is refused is the ATTRIBUTION"
        assert rek.searched == [], "an unattributed face is never used as a query"
        # Two tracks, no evidence connecting them: two clusters, not one.
        assert result.data["cluster_count"] == 2
        # And the count is on the journal event, not the output: see the note at the
        # handler's return for why this release adds no output field.
        assert "foreign_subject_crop_count" not in result.data

    def test_the_journal_event_carries_the_crop_tallies(self):
        """The numbers an operator needs to explain a run's clusters.

        On the journal event rather than the output, so this release stays a patch and
        reaches the templates that are pinned for unrelated reasons. All four are
        emitted on every clustered run, so a zero is a measurement and not an absence.
        """
        ctx, _client, _rek = _setup([_track("t1", frames=[1]), _track("t2", frames=[5])])
        handler.__wrapped__(ctx, FakeNodeInput())
        built = [
            call
            for call in ctx.logger.info.call_args_list
            if call.args and call.args[0] == h.JOURNAL_CLUSTERS_BUILT
        ]
        assert built, "the journal event is how the run is explained after the fact"
        extra = built[-1].kwargs["extra"]
        for tally in (
            "contaminated_crop_count",
            "fallback_crop_count",
            "foreign_subject_crop_count",
            "unsearchable_crop_count",
        ):
            assert tally in extra, tally

    def test_the_index_uses_the_sandbox_quality_filter(self):
        """`MEDIUM`, as the reference's sandbox uses (1.1.1).

        1.1.0 passed `NONE`, reasoning that the crop was single-face by construction so
        a filter could only reject a legitimate vector. Nothing was enforcing
        single-face-ness, so `NONE` admitted the blurred and oblique crops whose vectors
        match everything weakly — which the corroboration tier then reads as evidence.

        This is not one of the absolute brightness/sharpness windows removed because
        they penalised some skin tones: those were measured in the pipeline's own units and correlated
        with skin tone. This is Rekognition's own detectability judgement on the image
        it is about to store, applied to every crop alike.
        """
        seen: list[str] = []

        class Rek:
            def index_faces(self, **kwargs):
                seen.append(kwargs.get("QualityFilter"))
                return {"FaceRecords": []}

        mod = self._mod()
        mod._index(Rek(), "c", b"crop")
        assert seen == ["MEDIUM"]


class TestTheCohesionGuardIsOptedInto:
    """The layer leaves ``cohesion_coverage`` at 0.0 — single linkage — because it ships
    to every node at once while a node's behaviour is pinned by its own version. A
    default that enabled cohesion would have changed the already-deployed 1.1.1's output
    the moment the layer was rebuilt, with no node version to attribute it to.

    So the opt-in has to be here, and it has to be observable here: if this node stopped
    passing the argument, every mixed cluster the guard separates would silently fuse
    again and the only symptom would be a wrong NAME two stages downstream.
    """

    def test_the_calibrated_coverage_reaches_the_merge(self):
        ctx, _client, _rekognition = _setup([_track("t1", frames=[1, 2])])
        with patch.object(h, "merge_clusters", wraps=h.merge_clusters) as spy:
            handler.__wrapped__(ctx, FakeNodeInput())
        assert spy.call_args.kwargs["cohesion_coverage"] == h.SANDBOX_MERGE_COHESION

    def test_the_coverage_is_not_the_layers_inert_default(self):
        """Pins the opt-in as an opt-IN. Asserting only that the argument is passed
        would still hold if it were passed as 0.0, which is the behaviour this version
        exists to leave behind."""
        assert h.SANDBOX_MERGE_COHESION > 0.0

    def test_two_cohesive_groups_joined_by_one_track_stay_two_clusters(self):
        """End to end, in the shape that fused two actors on real content.

        Four tracks match each other, four others match each other, and exactly one
        pair bridges the two sets. Single linkage returns one cluster of eight; with the
        guard the node writes two of four. Driven through the real
        ``merge_clusters``, so it fails if the opt-in is dropped OR if the layer's
        guard regresses.
        """
        left = ["l1", "l2", "l3", "l4"]
        right = ["r1", "r2", "r3", "r4"]
        observations = [
            *[(a, b, 99.0) for i, a in enumerate(left) for b in left[i + 1 :]],
            *[(a, b, 99.0) for i, a in enumerate(right) for b in right[i + 1 :]],
            ("l1", "r1", 99.0),
        ]
        merges = h.merge_clusters(
            left + right, observations, cohesion_coverage=h.SANDBOX_MERGE_COHESION
        )
        assert sorted(len(group) for group in merges.groups) == [4, 4]
        single = h.merge_clusters(left + right, observations)
        assert sorted(len(group) for group in single.groups) == [8]


class TestTheMergeDoesNotDependOnArrivalOrder:
    """1.1.3. The observations arrive sorted by Rekognition FaceId pairs, which are new
    random uuids on every run, and 1.1.2's guard tried pairs in that order: two live runs
    of one episode fused two actors on one run and kept them apart on the other."""

    def test_the_refinements_reach_the_merge(self):
        ctx, _client, _rekognition = _setup([_track("t1", frames=[1, 2])])
        with patch.object(h, "merge_clusters", wraps=h.merge_clusters) as spy:
            handler.__wrapped__(ctx, FakeNodeInput())
        kwargs = spy.call_args.kwargs
        assert kwargs["cohesion_order"] == "shared_neighbours"
        assert kwargs["cohesion_both_sides"] is True

    def test_two_people_and_one_wrong_edge_stay_apart_in_every_order(self):
        """Through the real layer merge with this node's own settings. Tried first in
        arrival order, the wrong edge joins two singletons and both people follow."""
        import itertools

        a, b = ["a1", "a2", "a3"], ["b1", "b2", "b3"]

        def clique(tracks):
            return [(x, y, 99.0) for i, x in enumerate(tracks) for y in tracks[i + 1 :]]

        observations = [("a1", "b1", 99.0), *clique(a), *clique(b)]

        def merge(order, **refinements):
            return h.merge_clusters(
                a + b, list(order), cohesion_coverage=h.SANDBOX_MERGE_COHESION, **refinements
            ).groups

        assert merge(observations) == (("a1", "a2", "a3", "b1", "b2", "b3"),)
        results = {
            merge(
                order,
                cohesion_order=h.COHESION_ORDER,
                cohesion_both_sides=h.COHESION_BOTH_SIDES,
            )
            for order in itertools.permutations(observations)
        }
        assert results == {(("a1", "a2", "a3"), ("b1", "b2", "b3"))}

    def test_one_track_with_two_peoples_crops_does_not_join_their_groups(self):
        """The measured shape behind the lead actor's group swallowing a second actor:
        one track matched 30 of the lead's tracks and 22 of the other actor's."""
        a = ["a1", "a2", "a3", "a4"]
        b = ["b1", "b2", "b3", "b4"]

        def clique(tracks):
            return [(x, y, 99.0) for i, x in enumerate(tracks) for y in tracks[i + 1 :]]

        hub = [("h", t, 99.0) for t in a] + [("h", t, 99.0) for t in b[:3]]
        merges = h.merge_clusters(
            [*a, "h", *b],
            [*clique(a), *clique(b), *hub],
            cohesion_coverage=h.SANDBOX_MERGE_COHESION,
            cohesion_order=h.COHESION_ORDER,
            cohesion_both_sides=h.COHESION_BOTH_SIDES,
        )
        assert sorted(len(group) for group in merges.groups) == [4, 5]
