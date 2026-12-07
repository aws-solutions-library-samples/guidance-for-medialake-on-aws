"""Tests for ``face-suggest``.

This is the only node that reads a tenant's persistent collection, so the tests are about
the rules governing what it does with a match:

* **Negative constraints are consulted before any reuse**, and a FAILED lookup stops the
  step. Treating an unreadable constraint set as "no constraints" would let automation
  override a human's keep-these-distinct decision — the one thing the unattended path may
  not do.
* **The collection id comes from the route**, never re-derived. A node computing it itself
  would diverge silently the moment the derivation changed.
* **A collection that does not exist yet is an empty tenant, not an error.**
* **Band routing**, including that ``review_mode: off`` folds the review band into
  evidence rather than promoting it to an acceptance.
* **Below-floor matches are retained as evidence**, because they are still information.
"""

from __future__ import annotations

import gzip
import hashlib
import json
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import pytest
from handler import handler
from node_middleware.faces import (
    IDENTITY_AUTO_ACCEPT,
    IDENTITY_REVIEW_FLOOR,
    REVIEW_MODE_CONFIDENCE,
    REVIEW_MODE_OFF,
    REVIEW_MODE_REQUIRED,
    ROUTE_EVIDENCE,
    ROUTE_REVIEW,
)

BUCKET = "mlake-dev-pipeline-data"
DERIVED_BUCKET = "mlake-dev-derived"
RUN_PREFIX = "tenants/t-1/runs/nr-1/artifacts"
COLLECTION = "mlake-dev-t-tenant-1-a1a1a1a1"


class FakeImage:
    width = 1920
    height = 1080
    bands = 3

    def crop(self, *_args: Any) -> FakeImage:
        return self


class FakeImaging:
    CROP_JPEG_QUALITY = 95

    def decode(self, body: bytes) -> FakeImage:
        return FakeImage()

    def encode_jpeg(self, image: FakeImage, *, quality: int = 90) -> bytes:
        return b"crop"

    def crop(self, image: FakeImage, box: dict, *, padding: float = 0.25) -> FakeImage:
        return image


class FakeS3Client:
    def __init__(self) -> None:
        self.objects: dict[str, bytes] = {}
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


@dataclass
class FakeResponse:
    status_code: int = 200
    body: dict = field(default_factory=dict)

    def json(self) -> dict:
        return self.body


class FakeHttp:
    """Answers the two route calls this node makes (identify + constraints), and records them.

    ``identify`` answers are built from ``matches`` in the wire shape the Entity Service
    returns (camelCase candidates, ``collectionExists``, ``searchedCollections``). An
    ``identify_status`` of 422 models "no face in this crop"; anything else >= 300 is a
    route failure.
    """

    def __init__(
        self,
        *,
        matches: list[dict] | None = None,
        exists: bool = True,
        searched: list[str] | None = None,
        constraints: list[dict] | None = None,
        identify_status: int = 200,
        constraints_status: int = 200,
        model: str = "7.0",
        matches_by_cluster: dict[str, list[dict]] | None = None,
    ) -> None:
        #: 1.2.0: per-cluster answers, keyed by the cluster id in the probe's crop key.
        self.matches_by_cluster = matches_by_cluster or {}
        self.calls: list[str] = []
        self.posts: list[dict] = []
        self.matches = matches or []
        self.exists = exists
        self.searched = searched if searched is not None else [COLLECTION]
        self.constraints = constraints or []
        self.identify_status = identify_status
        self.constraints_status = constraints_status
        self.model = model

    def get(self, url: str, **kwargs: Any) -> FakeResponse:
        self.calls.append(url)
        if url.endswith("/match-exclusions"):
            return FakeResponse(self.constraints_status, {"data": {"items": self.constraints}})
        raise AssertionError(f"unexpected GET {url}")

    def post(self, url: str, *, json: dict | None = None, **kwargs: Any) -> FakeResponse:
        self.calls.append(url)
        if url.endswith("/entities/identify"):
            self.posts.append(json or {})
            if self.identify_status == 409:
                return FakeResponse(
                    409, {"error": {"code": "FACES_NOT_PERSISTENT", "message": "faces off"}}
                )
            if self.identify_status >= 300:
                return FakeResponse(self.identify_status, {"error": {"message": "refused"}})
            matches = self.matches
            probe = str((json or {}).get("probeKey") or "")
            for cluster_id, per_cluster in self.matches_by_cluster.items():
                if f"/{cluster_id}/" in probe:
                    matches = per_cluster
            # The route filters vectors with no ExternalImageId before answering — a
            # similarity against nobody is not an identification.
            candidates = [
                {
                    "entityId": m["Face"]["ExternalImageId"],
                    "faceId": m["Face"]["FaceId"],
                    "similarity": m["Similarity"],
                    "faceModelVersion": self.model,
                    "collectionId": self.searched[0] if self.searched else "",
                    "name": "",
                    "lifecycleState": "active",
                }
                for m in matches
                if m.get("Face", {}).get("ExternalImageId")
            ]
            return FakeResponse(
                200,
                {
                    "data": {
                        "modality": "face",
                        "candidates": candidates if self.exists else [],
                        "collectionExists": self.exists,
                        "searchedCollections": self.searched if self.exists else [],
                    }
                },
            )
        raise AssertionError(f"unexpected POST {url}")


class FakeRekognition:
    def __init__(self, matches: list[dict] | None = None, model: str = "7.0") -> None:
        self.matches = matches or []
        self.calls = 0
        self.model = model

    def search_faces_by_image(self, **_kwargs: Any) -> dict:  # pragma: no cover
        self.calls += 1
        raise AssertionError(
            "face-suggest 1.1.0 must never call Rekognition on a tenant collection"
        )


@dataclass
class FakeS3Helpers:
    client: Any = None

    def __post_init__(self) -> None:
        #: (destination_uri, staged name, content_type, byte length) per publish.
        self.published: list[tuple[str, str, str, int]] = []

    def publish_managed_bytes(
        self,
        *,
        instance_id: str,
        name: str,
        body: bytes,
        content_type: str,
        destination_uri: str,
    ) -> str:
        """The real helper stages in the step folder then copies to the derived bucket.

        Recorded rather than simulated: what these tests are about is WHERE the crop lands
        and what key the candidate record then carries, not the staging mechanics (which
        the middleware's own tests cover).
        """
        self.published.append((destination_uri, name, content_type, len(body)))
        return destination_uri


@dataclass
class FakeNodeContext:
    pipeline_id: str = "p-1"
    execution_id: str = "e-1"
    correlation_id: str = "c-1"
    tenant_id: str = "t-1"
    node_id: str = "face-suggest"
    instance_id: str = "n_face_suggest"
    version: str = "1.0.0"
    node_run_id: str = "nr-1"
    config: dict = field(default_factory=dict)
    s3: Any = None
    http: Any = None
    logger: Any = None
    rekognition: Any = None
    data_bucket: str = BUCKET
    derived_bucket: str = DERIVED_BUCKET


@dataclass
class FakeNodeInput:
    data: dict = field(default_factory=dict)


def _write_artifact(client: FakeS3Client, stage: str, rows: list[dict]) -> dict:
    prefix = f"{RUN_PREFIX}/{stage}/"
    parts = []
    if rows:
        payload = gzip.compress(
            b"".join(
                json.dumps(row, sort_keys=True, separators=(",", ":")).encode("utf-8") + b"\n"
                for row in rows
            )
        )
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
    body = json.dumps(manifest, sort_keys=True).encode("utf-8")
    client.objects[f"{prefix}manifest.json"] = body
    return {
        "uri": f"s3://{BUCKET}/{prefix}manifest.json",
        "schema_version": 1,
        "total_items": len(rows),
        "parts": len(parts),
        "sha256": hashlib.sha256(body).hexdigest(),
    }


def _cluster(cluster_id: str = "cl-0000", tracks: int = 3) -> dict:
    return {
        "cluster_id": cluster_id,
        "track_ids": [f"t{index}" for index in range(tracks)],
        "track_count": tracks,
        "total_screen_time_ms": 12000,
        "frame_start": 1,
        "frame_end": 12,
        "recurring": tracks >= 3,
        "best_frames": [
            {
                "frame_index": 1,
                "box": {"Left": 0.1},
                "quality_rank": 1,
                "track_id": "t0",
            }
        ],
    }


def _match(entity_id: str, similarity: float) -> dict:
    return {
        "Face": {"FaceId": f"face-{entity_id}", "ExternalImageId": entity_id},
        "Similarity": similarity,
    }


def _run(clusters: list[dict], *, http=None, matches=None, **config: Any):
    client = FakeS3Client()
    frames = [{"frame_index": 1, "key": "f1.jpg"}]
    client.objects["f1.jpg"] = b"jpeg"
    clusters_ref = _write_artifact(client, "cluster", clusters)
    frames_ref = _write_artifact(client, "frames", frames)
    merged = {
        "assetId": "asset-1",
        "clustersArtifact": clusters_ref,
        "framesArtifact": frames_ref,
    }
    merged.update(config)
    rekognition = FakeRekognition()
    if http is None:
        http = FakeHttp(matches=matches)
    elif matches:
        http.matches = matches
    ctx = FakeNodeContext(
        config=merged,
        s3=FakeS3Helpers(client=client),
        http=http,
        logger=MagicMock(),
        rekognition=rekognition,
    )
    result = handler.__wrapped__(ctx, FakeNodeInput())
    # `ctx` is returned as a fourth element so the crop-publishing tests can read what was
    # published. Existing callers unpack three and are unaffected.
    return _RunResult(result, client, rekognition, ctx)


class _RunResult(tuple):
    """A 3-tuple for existing callers that also carries ``ctx`` as ``.ctx``."""

    def __new__(cls, result, client, rekognition, ctx):
        self = super().__new__(cls, (result, client, rekognition))
        self.ctx = ctx
        return self


def _rows(client: FakeS3Client, stage: str) -> list[dict[str, Any]]:
    manifest_key = next(
        key for key in client.puts if key.endswith("manifest.json") and f"/{stage}/" in key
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
    monkeypatch.setenv("FACES_SUGGESTION_ENABLED", "true")
    monkeypatch.setenv("ENTITIES_SERVICE_URL", "https://api.test")
    monkeypatch.setattr("handler._load_imaging", lambda: FakeImaging())


class TestIdentifyThroughTheEntityService:
    """The search is a route call, never Rekognition."""

    def test_each_cluster_is_identified_through_the_route_on_its_published_crop(self):
        http = FakeHttp(matches=[_match("e-1", 97.0)])
        result, client, rekognition = _run([_cluster()], http=http)
        assert rekognition.calls == 0
        assert any(url.endswith("/entities/identify") for url in http.calls)
        post = http.posts[0]
        assert post["modality"] == "face"
        # The probe is the PUBLISHED crop — the derived-bucket key the route can read.
        assert post["probeKey"].startswith("tenants/t-1/faces/")
        assert post["minSimilarity"] == 80
        # This node acts on the answer, so an ambiguous crop must be refused, not
        # searched by its largest face — which may be the bystander.
        assert post["singleFaceProbe"] is True
        assert result.data["collection_exists"] is True
        assert result.data["collection_id"] == COLLECTION
        match = _rows(client, "candidate")[0]["collection_matches"][0]
        assert match["entity_id"] == "e-1"
        assert match["collection_id"] == COLLECTION
        assert match["face_model_version"] == "7.0"

    def test_no_searchable_index_is_an_empty_tenant_and_stops_searching(self):
        """Not an error. Nothing has been enrolled, so there is nothing to search — and
        the answer is per tenant, so one call is enough for every cluster."""
        http = FakeHttp(exists=False)
        result, _client, rekognition = _run([_cluster("cl-0000"), _cluster("cl-0001")], http=http)
        assert result.data["collection_exists"] is False
        assert rekognition.calls == 0
        assert sum(1 for url in http.calls if url.endswith("/entities/identify")) == 1
        # The candidate records still exist — every cluster is still a candidate.
        assert result.data["cluster_count"] == 2

    def test_the_searched_indexes_are_reported(self):
        http = FakeHttp(searched=[COLLECTION, f"{COLLECTION}-archive"])
        result, _client, _rek = _run([_cluster()], http=http)
        assert result.data["collection_id"] == f"{COLLECTION},{COLLECTION}-archive"

    def test_a_no_face_crop_tries_the_next_frame_and_leaves_the_cluster_unsearched(self):
        http = FakeHttp(identify_status=422)
        result, client, _rek = _run([_cluster()], http=http)
        assert _rows(client, "candidate")[0]["collection_matches"] == []
        assert result.data["matched_count"] == 0

    def test_a_failed_identify_call_raises(self):
        """An unsearched cluster would be minted as a new identity — the duplicate
        match-before-mint exists to prevent — so a route failure stops the step."""
        http = FakeHttp(identify_status=503)
        with pytest.raises(RuntimeError, match="could not identify"):
            _run([_cluster()], http=http)

    def test_a_cluster_with_no_published_crop_is_not_searched(self):
        """The route reads the probe from the derived bucket; a crop that could not be
        published has nothing to search with."""
        http = FakeHttp(matches=[_match("e-1", 97.0)])
        cluster = _cluster()
        cluster["best_frames"] = []  # nothing to publish
        result, client, _rek = _run([cluster], http=http)
        assert not any(url.endswith("/entities/identify") for url in http.calls)
        assert _rows(client, "candidate")[0]["collection_matches"] == []

    def test_suggestion_disabled_skips_identify_entirely(self, monkeypatch):
        monkeypatch.delenv("FACES_SUGGESTION_ENABLED", raising=False)
        http = FakeHttp()
        result, _client, rekognition = _run([_cluster()], http=http)
        assert result.data["suggestion_enabled"] is False
        assert http.calls == []
        assert rekognition.calls == 0

    def test_the_handler_source_holds_no_rekognition_client(self):
        """The whole point of 1.1.0. A boto3 rekognition client in this node would be a
        grant somebody would then try to add back to the pipeline role."""
        import inspect

        import handler as module

        source = inspect.getsource(module)
        assert 'boto3.client("rekognition")' not in source
        assert "search_faces_by_image" not in source
        # The old route is mentioned in the module docstring (as history); it must not
        # be CALLED.
        assert 'f"{entities_url}/v1/entities/face-collection"' not in source


class TestNegativeConstraints:
    def test_constraints_are_consulted_before_any_reuse(self):
        http = FakeHttp()
        _run([_cluster()], http=http, matches=[_match("e-1", 99.5)])
        assert any(url.endswith("/entities/match-exclusions") for url in http.calls)

    def test_a_suppressed_match_is_demoted_to_evidence(self):
        """A human's keep-these-distinct decision is never overridden by automation.

        1.2.0: the exclusion pairs e-1 with e-2, and another cluster of the run resolves to
        e-2, so both matches collapse to evidence."""
        http = FakeHttp(
            constraints=[{"entityId": "e-1", "otherEntityId": "e-2"}],
            matches_by_cluster={
                "cl-0000": [_match("e-1", 99.9)],
                "cl-0001": [_match("e-2", 99.9)],
            },
        )
        result, client, _rek = _run(
            [_cluster("cl-0000"), _cluster("cl-0001")],
            http=http,
            reviewMode=REVIEW_MODE_CONFIDENCE,
        )
        assert result.data["accepted_count"] == 0
        rows = {r["cluster_id"]: r for r in _rows(client, "candidate")}
        assert rows["cl-0000"]["collection_matches"][0]["route"] == ROUTE_EVIDENCE
        assert rows["cl-0000"]["collection_matches"][0]["suppressed"] is True
        assert _rows(client, "identity-overlay") == []

    def test_an_exclusion_against_someone_not_in_the_run_suppresses_nothing(self):
        """D-4: 1.1.1 suppressed e-1 here and the unattended path minted a duplicate."""
        http = FakeHttp(constraints=[{"entityId": "e-1", "otherEntityId": "e-elsewhere"}])
        result, client, _rek = _run(
            [_cluster()],
            http=http,
            matches=[_match("e-1", 99.9)],
            reviewMode=REVIEW_MODE_CONFIDENCE,
        )
        assert result.data["accepted_count"] == 1
        match = _rows(client, "candidate")[0]["collection_matches"][0]
        assert match["suppressed"] is False
        assert [r["person_id"] for r in _rows(client, "identity-overlay")] == ["e-1"]

    def test_a_failed_constraint_lookup_stops_the_step(self):
        """Treating it as "no constraints" would let automation override a human
        decision — the one thing the unattended path may not do."""
        http = FakeHttp(constraints_status=500)
        with pytest.raises(RuntimeError, match="match exclusions"):
            _run([_cluster()], http=http, matches=[_match("e-1", 99.5)])

    def test_no_matches_means_no_constraint_call(self):
        http = FakeHttp()
        _run([_cluster()], http=http, matches=[])
        assert not any(url.endswith("/match-exclusions") for url in http.calls)


class TestBandRouting:
    def test_a_below_floor_match_is_evidence_only_but_is_retained(self):
        """Below the floor a match is not an identity — but it is still information."""
        result, client, _rek = _run(
            [_cluster()],
            matches=[_match("e-1", IDENTITY_REVIEW_FLOOR - 1)],
            reviewMode=REVIEW_MODE_CONFIDENCE,
        )
        match = _rows(client, "candidate")[0]["collection_matches"][0]
        assert match["route"] == ROUTE_EVIDENCE
        assert match["entity_id"] == "e-1"
        assert result.data["accepted_count"] == 0
        assert result.data["review_count"] == 0

    def test_a_review_band_match_becomes_a_review(self):
        result, client, _rek = _run(
            [_cluster()],
            matches=[_match("e-1", IDENTITY_REVIEW_FLOOR + 1)],
            reviewMode=REVIEW_MODE_CONFIDENCE,
        )
        assert result.data["review_count"] == 1
        assert _rows(client, "candidate")[0]["collection_matches"][0]["route"] == ROUTE_REVIEW

    def test_an_accept_band_match_produces_an_overlay_row(self):
        result, client, _rek = _run(
            [_cluster()],
            matches=[_match("e-1", IDENTITY_AUTO_ACCEPT)],
            reviewMode=REVIEW_MODE_CONFIDENCE,
        )
        assert result.data["accepted_count"] == 1
        overlay = _rows(client, "identity-overlay")[0]
        assert overlay["person_id"] == "e-1"
        assert overlay["cluster_id"] == "cl-0000"
        assert overlay["name_source"] == "collection_match"

    def test_required_mode_reviews_even_a_perfect_match(self):
        result, client, _rek = _run(
            [_cluster()],
            matches=[_match("e-1", 100.0)],
            reviewMode=REVIEW_MODE_REQUIRED,
        )
        assert result.data["accepted_count"] == 0
        assert result.data["review_count"] == 1
        assert _rows(client, "identity-overlay") == []

    def test_off_mode_folds_the_review_band_into_evidence_not_acceptance(self):
        """Turning reviews off must not promote matches that needed one."""
        result, client, _rek = _run(
            [_cluster()],
            matches=[_match("e-1", IDENTITY_AUTO_ACCEPT - 1)],
            reviewMode=REVIEW_MODE_OFF,
        )
        assert result.data["accepted_count"] == 0
        assert result.data["review_count"] == 0
        assert _rows(client, "candidate")[0]["collection_matches"][0]["route"] == ROUTE_EVIDENCE

    def test_off_mode_still_accepts_above_the_accept_threshold(self):
        result, _client, _rek = _run(
            [_cluster()],
            matches=[_match("e-1", IDENTITY_AUTO_ACCEPT)],
            reviewMode=REVIEW_MODE_OFF,
        )
        assert result.data["accepted_count"] == 1

    def test_a_raised_accept_threshold_is_honoured(self):
        result, _client, _rek = _run(
            [_cluster()],
            matches=[_match("e-1", 99.5)],
            reviewMode=REVIEW_MODE_CONFIDENCE,
            identityAutoAccept=99.9,
        )
        assert result.data["accepted_count"] == 0
        assert result.data["review_count"] == 1

    def test_an_accept_threshold_below_the_floor_is_refused(self):
        with pytest.raises(ValueError, match="below the"):
            _run(
                [_cluster()],
                matches=[_match("e-1", 99.0)],
                reviewMode=REVIEW_MODE_CONFIDENCE,
                identityAutoAccept=90,
            )


class TestCandidateRecord:
    def test_every_match_records_the_model_and_the_matched_vector(self):
        """A similarity score is meaningless without the model that produced it, and an
        audit needs the specific vector that matched."""
        _result, client, _rek = _run([_cluster()], matches=[_match("e-1", 91.4)])
        match = _rows(client, "candidate")[0]["collection_matches"][0]
        assert match["face_model_version"] == "7.0"
        assert match["matched_face_id"] == "face-e-1"

    def test_matches_are_ranked_highest_first(self):
        _result, client, _rek = _run(
            [_cluster()], matches=[_match("e-low", 86.0), _match("e-high", 97.0)]
        )
        matches = _rows(client, "candidate")[0]["collection_matches"]
        assert [row["entity_id"] for row in matches] == ["e-high", "e-low"]

    def test_a_vector_with_no_entity_id_is_ignored(self):
        """It cannot be attributed to an identity, so proposing it proposes nothing
        actionable."""
        _result, client, _rek = _run(
            [_cluster()], matches=[{"Face": {"FaceId": "orphan"}, "Similarity": 99.9}]
        )
        assert _rows(client, "candidate")[0]["collection_matches"] == []

    def test_the_record_carries_the_run_and_cluster_identity(self):
        _result, client, _rek = _run([_cluster("cl-0003")])
        record = _rows(client, "candidate")[0]
        assert record["run_id"] == "nr-1"
        assert record["cluster_id"] == "cl-0003"
        assert record["asset_id"] == "asset-1"

    def test_both_artifacts_are_written_even_with_no_matches(self):
        """A real artifact with zero rows says "ran and found nothing", which is a
        different fact from "did not run"."""
        result, _client, _rek = _run([_cluster()], matches=[])
        assert result.data["candidates"]["total_items"] == 1
        assert result.data["identity_overlay"]["total_items"] == 0

    def test_zero_clusters_writes_both_artifacts_empty(self):
        result, _client, _rek = _run([])
        assert result.data["candidates"]["total_items"] == 0
        assert result.data["identity_overlay"]["total_items"] == 0


class TestTheResolvePlanIsEmittedHere:
    """``face-resolve`` runs at ``API_PARALLEL`` — 35 SECONDS.

    Each cluster it resolves is up to four sequential SigV4 round-trips plus an
    ``IndexFaces`` inside the last one, so a broadcast hour's 15–40 clusters unchunked is
    ~160 calls and does not fit. And a node that times out PART WAY THROUGH MINTING
    IDENTITIES is the worst available failure shape.

    The plan is emitted here rather than derived there because this node is the only one
    holding both halves — which clusters could resolve, and the candidate artifact they
    resolve from. ``face-resolve`` reading the artifact to decide how to chunk reading the
    artifact is precisely the work it was chunked to avoid.
    """

    def test_recurring_clusters_are_grouped_into_bounded_chunks(self):
        clusters = [_cluster(f"cl-{index:04d}") for index in range(12)]
        result, _, _ = _run(clusters, clustersPerResolveChunk=5)

        chunks = result.data["resolve_chunks"]
        assert result.data["resolve_chunk_count"] == 3
        assert [len(chunk["cluster_ids"]) for chunk in chunks] == [5, 5, 2]
        assert [chunk["chunk_index"] for chunk in chunks] == [0, 1, 2]

    def test_every_chunk_carries_the_asset_and_the_candidate_artifact(self):
        """The descriptor is the whole input to a resolve invocation — it cannot look
        anything up, because the map feeds it one chunk document and nothing else."""
        result, _, _ = _run([_cluster()])
        chunk = result.data["resolve_chunks"][0]
        assert chunk["asset_id"] == "asset-1"
        assert chunk["candidates"] == result.data["candidates"]

    def test_a_cluster_that_could_not_resolve_is_left_out(self):
        """face-resolve reuses an identity on an accepted match and mints for a recurring
        cluster; a cluster that is neither would be sent an invocation, skipped, and
        counted as a chunk. Filtering keeps the chunk count proportional to real work, so
        max_concurrency means what it says."""
        clusters = [_cluster("cl-0000", tracks=3), _cluster("cl-0001", tracks=1)]
        result, _, _ = _run(clusters)
        assert [
            cluster_id
            for chunk in result.data["resolve_chunks"]
            for cluster_id in chunk["cluster_ids"]
        ] == ["cl-0000"]

    def test_a_matched_but_non_recurring_cluster_is_included(self):
        """Reuse is not recurrence-gated: a one-appearance face that matches an existing
        person at the accept band still resolves to that person."""
        result, _, _ = _run(
            [_cluster("cl-0000", tracks=1)],
            matches=[_match("ent-1", 99.5)],
            reviewMode="off",
        )
        included = [
            cluster_id
            for chunk in result.data["resolve_chunks"]
            for cluster_id in chunk["cluster_ids"]
        ]
        assert included == ["cl-0000"]

    def test_nobody_resolvable_yields_an_empty_plan_not_one_empty_chunk(self):
        """A landscape shot, or an asset whose faces all appeared once, is a legitimate
        outcome — the Map should iterate nothing rather than pay for an invocation that
        resolves nobody."""
        result, _, _ = _run([_cluster("cl-0000", tracks=1)])
        assert result.data["resolve_chunks"] == []
        assert result.data["resolve_chunk_count"] == 0

    def test_no_clusters_at_all_yields_an_empty_plan(self):
        result, _, _ = _run([])
        assert result.data["resolve_chunks"] == []

    def test_a_chunk_size_of_one_is_honoured(self):
        result, _, _ = _run(
            [_cluster(f"cl-{index:04d}") for index in range(3)],
            clustersPerResolveChunk=1,
        )
        assert [len(chunk["cluster_ids"]) for chunk in result.data["resolve_chunks"]] == [
            1,
            1,
            1,
        ]

    def test_an_explicit_zero_is_refused_rather_than_becoming_the_default(self):
        """`config.get(k) or default` makes an explicit 0 the default because 0 is falsy —
        the bug the shared config helpers exist to prevent. Zero clusters per chunk is a
        caller who meant something and got it wrong, so it is refused by name rather than
        quietly turned into five."""
        with pytest.raises(ValueError, match="clustersPerResolveChunk must be at least 1"):
            _run(
                [_cluster(f"cl-{index:04d}") for index in range(3)],
                clustersPerResolveChunk=0,
            )


class TestReviewChunkPlan:
    """The fan-out plan for ``identity-review``.

    Separate from the resolve plan and shaped differently on purpose. A review asks a
    person about ONE identity, and the ``.waitForTaskToken`` integration hands out one
    task token per invocation — so a descriptor carrying two clusters could open only one
    review and would silently abandon the other. There is deliberately no chunk size.

    Which clusters need a person is entirely a function of ``review_mode``, and being
    wrong in either direction is expensive: too few and a run resolves nobody, too many
    and reviewers get queued work for identities already resolved unattended.
    """

    def test_a_review_band_match_becomes_one_review_per_cluster(self):
        result, _, _ = _run(
            [_cluster("cl-0000"), _cluster("cl-0001")],
            matches=[_match("ent-1", 91.0)],
            reviewMode="confidence",
        )
        chunks = result.data["review_chunks"]
        assert result.data["review_chunk_count"] == 2
        # One cluster each, named singularly — not a `cluster_ids` list.
        assert [chunk["cluster_id"] for chunk in chunks] == ["cl-0000", "cl-0001"]
        assert [chunk["chunk_index"] for chunk in chunks] == [0, 1]

    def test_every_descriptor_carries_the_asset_and_the_candidate_artifact(self):
        """The descriptor is the whole input to a review invocation — it cannot look
        anything up, because the map feeds it one chunk document and nothing else."""
        result, _, _ = _run([_cluster()], matches=[_match("ent-1", 91.0)], reviewMode="confidence")
        chunk = result.data["review_chunks"][0]
        assert chunk["asset_id"] == "asset-1"
        assert chunk["candidates"] == result.data["candidates"]

    def test_confidence_mode_leaves_an_unnamed_recurring_cluster_to_face_resolve(self):
        """That is what the mode MEANS: no match, so no band, so it is minted unattended.
        Queueing a review for it as well would ask a person about something already
        resolved."""
        result, _, _ = _run([_cluster("cl-0000", tracks=3)], reviewMode="confidence")
        assert result.data["review_chunks"] == []
        # And it IS going to face-resolve, so the work is not simply dropped.
        assert [
            cluster_id
            for chunk in result.data["resolve_chunks"]
            for cluster_id in chunk["cluster_ids"]
        ] == ["cl-0000"]

    def test_required_mode_reviews_an_unnamed_recurring_cluster(self):
        """In this mode an unnamed recurring person is exactly what a human is for."""
        result, _, _ = _run([_cluster("cl-0000", tracks=3)], reviewMode="required")
        assert [chunk["cluster_id"] for chunk in result.data["review_chunks"]] == ["cl-0000"]

    def test_required_mode_reviews_a_high_confidence_match_too(self):
        """Nothing auto-accepts in this mode, so a 99.5 match is a pre-filled review
        rather than a resolution."""
        result, _, _ = _run(
            [_cluster("cl-0000", tracks=1)],
            matches=[_match("ent-1", 99.5)],
            reviewMode="required",
        )
        assert [chunk["cluster_id"] for chunk in result.data["review_chunks"]] == ["cl-0000"]

    def test_off_mode_plans_no_reviews_at_all(self):
        """No reviews exist in this mode, so an empty plan is the correct answer rather
        than a reason to fail."""
        result, _, _ = _run(
            [_cluster("cl-0000"), _cluster("cl-0001", tracks=1)],
            matches=[_match("ent-1", 91.0)],
            reviewMode="off",
        )
        assert result.data["review_chunks"] == []
        assert result.data["review_chunk_count"] == 0

    def test_an_accepted_match_is_not_also_reviewed(self):
        """Otherwise confidence mode would both resolve a cluster and queue a review for
        it, and whichever landed second would contradict the first."""
        result, _, _ = _run(
            [_cluster("cl-0000", tracks=1)],
            matches=[_match("ent-1", 99.6)],
            reviewMode="confidence",
        )
        assert result.data["review_chunks"] == []

    def test_a_suppressed_match_does_not_become_a_review(self):
        """A live keep-distinct decision collapses the match to evidence, and re-asking
        the pairing is exactly what the constraint exists to stop (1.2.0: pairwise, so
        the other cluster's top match is the other side of the exclusion)."""
        http = FakeHttp(
            constraints=[{"entityId": "ent-2", "otherEntityId": "ent-1", "scope": "tenant"}],
            matches_by_cluster={
                "cl-0000": [_match("ent-1", 91.0)],
                "cl-0001": [_match("ent-2", 91.0)],
            },
        )
        result, _, _ = _run(
            [_cluster("cl-0000"), _cluster("cl-0001")],
            reviewMode="confidence",
            http=http,
        )
        assert result.data["review_chunks"] == []

    def test_no_clusters_at_all_yields_an_empty_plan(self):
        result, _, _ = _run([], reviewMode="required")
        assert result.data["review_chunks"] == []


class TestClusterCropsArePublishedSomewhereDurable:
    """The candidate artifact's crops must outlive the run, and something must write them.

    ``face-resolve`` and ``identity-review`` both read ``published_key`` off a candidate's
    best frames, the Entity Service's face route takes a ``cropKey`` in the derived bucket,
    ``POST /media/sign-url`` will sign exactly the ``tenants/{tenant}/faces/…`` prefix, and
    the review UI renders it. Every consumer existed; no producer did.

    On a test deployment that read as success twice over: ``person-identity-pipeline`` minted 32
    identities and attached 0 vectors ("no published crop for this cluster" × 32), so the
    tenant collection stayed empty, ``collection_exists`` stayed false and match-before-mint
    could never reuse an identity — every asset would mint its people again. And every
    review in ``person-identity-review-pipeline`` would open asking a human to name a face
    it had no image of.
    """

    def test_a_crop_is_published_for_each_cluster(self):
        run = _run([_cluster("cl-0000"), _cluster("cl-0001")])
        assert len(run.ctx.s3.published) == 2

    def test_it_lands_in_the_derived_bucket(self):
        """Not the execution prefix: that is on a 90-day clock while a face vector is
        permanent and a review can sit in a queue for weeks."""
        run = _run([_cluster("cl-0000")])
        destination, _name, _ct, _size = run.ctx.s3.published[0]
        assert destination.startswith(f"s3://{DERIVED_BUCKET}/")

    def test_the_key_is_under_the_tenants_faces_prefix(self):
        """The one prefix `POST /media/sign-url` signs for a caller with no representation
        row. A crop anywhere else could never be shown to the reviewer naming it."""
        run = _run([_cluster("cl-0000")])
        destination = run.ctx.s3.published[0][0]
        assert f"/tenants/{run.ctx.tenant_id}/faces/" in destination

    def test_the_key_is_unique_per_run(self):
        """`cl-0000` is positional WITHIN a run, so a key of
        `tenants/{t}/faces/{cluster_id}/…` would have every asset's first cluster overwrite
        every other asset's."""
        run = _run([_cluster("cl-0000")])
        destination = run.ctx.s3.published[0][0]
        assert f"/{run.ctx.node_run_id}/" in destination

    def test_the_candidate_record_carries_the_published_key(self):
        """The whole point: the consumers read this field, and it was never written."""
        run, client, _rek = _run([_cluster("cl-0000")])
        frame = _rows(client, "candidate")[0]["best_frames"][0]
        assert frame["published_key"].startswith("tenants/t-1/faces/")
        assert frame["published_key"].endswith(".jpg")

    def test_the_published_key_is_a_key_not_a_uri(self):
        """`POST /entities/{id}/faces` takes a derived-bucket object KEY; an `s3://` URI
        there would be stored verbatim and never resolve."""
        run, client, _rek = _run([_cluster("cl-0000")])
        key = _rows(client, "candidate")[0]["best_frames"][0]["published_key"]
        assert not key.startswith("s3://")

    def test_it_is_published_as_a_jpeg(self):
        run = _run([_cluster("cl-0000")])
        _dest, _name, content_type, size = run.ctx.s3.published[0]
        assert content_type == "image/jpeg"
        assert size > 0

    def test_the_count_is_reported_on_the_output(self):
        """A run that published nothing produced unanswerable reviews and vector-less
        identities. That has to be visible without reading logs."""
        run = _run([_cluster("cl-0000"), _cluster("cl-0001")])
        assert run[0].data["published_crop_count"] == 2

    def test_crops_are_published_even_with_suggestion_disabled(self, monkeypatch):
        """Publishing is not part of collection search. The review-gated pipeline never
        searches the collection — `collection_exists` is false on a fresh tenant — and it is
        the pipeline that needs the crops most."""
        monkeypatch.delenv("FACES_SUGGESTION_ENABLED", raising=False)
        run = _run([_cluster("cl-0000")])
        assert run[0].data["suggestion_enabled"] is False
        assert len(run.ctx.s3.published) == 1
        assert run[0].data["published_crop_count"] == 1

    def test_a_cluster_whose_frame_is_unknown_still_yields_a_candidate(self):
        """A frame index absent from the frame manifest: nothing to fetch, so nothing to
        publish. The candidate record is still complete evidence."""
        cluster = _cluster("cl-0000")
        cluster["best_frames"] = [
            {"frame_index": 999, "box": {"Left": 0.1}, "quality_rank": 1, "track_id": "t0"}
        ]
        run, client, _rek = _run([cluster])
        rows = _rows(client, "candidate")
        assert len(rows) == 1
        assert "published_key" not in rows[0]["best_frames"][0]
        assert run.data["published_crop_count"] == 0

    def test_a_crop_that_raises_mid_publish_does_not_sink_the_run(self):
        """The frame is IN the manifest but its object is gone, so the fetch raises. One
        unusable crop costs that crop; the other clusters still publish and the run still
        produces candidates."""
        client = FakeS3Client()
        # `f1.jpg` is deliberately NOT put into the fake bucket, so get_object raises.
        frames = [{"frame_index": 1, "key": "f1.jpg"}]
        clusters_ref = _write_artifact(client, "cluster", [_cluster("cl-0000")])
        frames_ref = _write_artifact(client, "frames", frames)
        ctx = FakeNodeContext(
            config={
                "assetId": "asset-1",
                "clustersArtifact": clusters_ref,
                "framesArtifact": frames_ref,
            },
            s3=FakeS3Helpers(client=client),
            http=FakeHttp(),
            logger=MagicMock(),
            rekognition=FakeRekognition(None),
        )
        result = handler.__wrapped__(ctx, FakeNodeInput())
        assert result.data["cluster_count"] == 1
        assert result.data["published_crop_count"] == 0
        assert ctx.s3.published == []
        assert ctx.logger.warning.called

    def test_no_derived_bucket_does_not_fail_the_run(self):
        """Degrades rather than raising — but says so, once, rather than per cluster."""
        client = FakeS3Client()
        frames = [{"frame_index": 1, "key": "f1.jpg"}]
        client.objects["f1.jpg"] = b"jpeg"
        clusters_ref = _write_artifact(client, "cluster", [_cluster("cl-0000")])
        frames_ref = _write_artifact(client, "frames", frames)
        ctx = FakeNodeContext(
            config={
                "assetId": "asset-1",
                "clustersArtifact": clusters_ref,
                "framesArtifact": frames_ref,
            },
            s3=FakeS3Helpers(client=client),
            http=FakeHttp(),
            logger=MagicMock(),
            rekognition=FakeRekognition(None),
            derived_bucket="",
        )
        result = handler.__wrapped__(ctx, FakeNodeInput())
        assert result.data["published_crop_count"] == 0
        assert ctx.s3.published == []
        assert ctx.logger.warning.called


class TestFaceSwitch:
    def test_a_face_mode_refusal_is_a_skip_with_empty_outputs(self):
        """1.2.0 (U1): the tenant's face switch below persistent answers 409."""
        http = FakeHttp(identify_status=409)
        result, client, _ = _run(
            [_cluster()], http=http, matches=[_match("e-1", 99.9)], reviewMode="confidence"
        )
        assert result.data["skipped"] == "faces_not_persistent"
        assert result.data["resolve_chunks"] == [] and result.data["review_chunks"] == []
        assert _rows(client, "candidate") == []
        assert _rows(client, "identity-overlay") == []

    def test_only_the_structured_code_counts_as_a_refusal(self):
        import handler as module

        assert module._error_code(FakeResponse(409, {"error": {"code": "FACES_OFF"}})) == (
            "FACES_OFF"
        )
        assert module._error_code(FakeResponse(409, {"code": "FACES_NOT_PERSISTENT"})) == (
            "FACES_NOT_PERSISTENT"
        )
        flat = FakeResponse(409, {"code": "CONFLICT", "message": "mentions FACES_OFF"})
        assert not module._is_face_mode_refusal(flat)
