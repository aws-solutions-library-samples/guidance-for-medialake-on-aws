"""Tests for ``face-track``.

The invariants under test, in order of what they cost when broken:

* **A cut terminates every open track.** Without it a track continues across a shot
  change and two different people who stand in the same part of frame become one track,
  then one cluster, then one identity.
* **Quality ranking has no absolute floor.** The fairness measurement on a two-hour broadcast:
  the sharpness floor rejected 86.8% of faces and the brightness ceiling rejected
  98-100% of the lightest-lit people's faces while passing 89% of a dark-skinned
  anchor's. A very dark and a very bright track must both still produce best frames.
* **An empty reference list is a broken wire, not an empty asset.** Treating it as the
  latter would publish an empty appearances lane over a real one.
* **Screen time counts sampled frames**, not the span, or the rollups that decide who a
  video is about get inflated by every gap.
"""

from __future__ import annotations

import gzip
import hashlib
import json
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import pytest
import handler as handler_module
from handler import handler

BUCKET = "mlake-dev-pipeline-data"
RUN_PREFIX = "tenants/t-1/runs/nr-1/artifacts"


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
class FakeS3Helpers:
    client: Any = None


@dataclass
class FakeNodeContext:
    pipeline_id: str = "p-1"
    execution_id: str = "e-1"
    correlation_id: str = "c-1"
    tenant_id: str = "t-1"
    node_id: str = "face-track"
    instance_id: str = "n_face_track"
    version: str = "1.0.0"
    node_run_id: str = "nr-1"
    config: dict = field(default_factory=dict)
    s3: Any = None
    http: Any = None
    logger: Any = None
    data_bucket: str = BUCKET


@dataclass
class FakeNodeInput:
    data: dict = field(default_factory=dict)


def _write_artifact(
    client: FakeS3Client, stage: str, rows: list[dict], *, sub: str = ""
) -> dict:
    prefix = f"{RUN_PREFIX}/{stage}/{sub}"
    parts = []
    if rows:
        payload = gzip.compress(
            b"".join(
                json.dumps(row, sort_keys=True, separators=(",", ":")).encode("utf-8")
                + b"\n"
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


def _detection(frame: int, *, left: float = 0.1, **kw: Any) -> dict:
    return {
        "frame_index": frame,
        "box": {"Left": left, "Top": 0.1, "Width": 0.2, "Height": 0.2},
        "confidence": kw.get("confidence", 99.0),
        "yaw": kw.get("yaw", 0.0),
        "pitch": kw.get("pitch", 0.0),
        "sharpness": kw.get("sharpness", 50.0),
        "brightness": kw.get("brightness", 50.0),
    }


def _hash_row(frame: int, digest: str) -> dict:
    return {
        "frame_hash": {"frame_index": frame, "key": f"f{frame}.jpg", "dhash": digest}
    }


SAME = "0" * 16
DIFFERENT = "f" * 16


def _run(rows: list[dict], **config: Any):
    client = FakeS3Client()
    reference = _write_artifact(client, "detect", rows, sub="w00000/")
    merged = {"assetId": "asset-1", "detectionArtifacts": [reference]}
    merged.update(config)
    ctx = FakeNodeContext(
        config=merged, s3=FakeS3Helpers(client=client), logger=MagicMock()
    )
    return handler.__wrapped__(ctx, FakeNodeInput()), client


def _track_rows(client: FakeS3Client) -> list[dict[str, Any]]:
    manifest_key = next(
        key for key in client.puts if key.endswith("manifest.json") and "/track/" in key
    )
    manifest = json.loads(client.objects[manifest_key])
    prefix = manifest_key[: -len("manifest.json")]
    rows: list[dict[str, Any]] = []
    for part in manifest["parts"]:
        decoded = gzip.decompress(client.objects[prefix + part["name"]]).decode("utf-8")
        rows.extend(json.loads(line) for line in decoded.splitlines() if line.strip())
    return rows


class TestTrackAssembly:
    def test_overlapping_detections_across_frames_form_one_track(self):
        rows = [_detection(1), _detection(2), _detection(3)] + [
            _hash_row(index, SAME) for index in (1, 2, 3)
        ]
        result, client = _run(rows)
        assert result.data["track_count"] == 1
        assert _track_rows(client)[0]["frame_count"] == 3

    def test_a_cut_terminates_the_track(self):
        """Continuing across a cut is how two people who stand in the same part of frame
        become one track and then one identity."""
        rows = [_detection(1), _detection(2), _detection(3)] + [
            _hash_row(1, SAME),
            _hash_row(2, SAME),
            _hash_row(3, DIFFERENT),
        ]
        result, _client = _run(rows)
        assert result.data["cut_count"] == 1
        assert result.data["track_count"] == 2

    def test_two_people_in_frame_get_two_tracks(self):
        rows = [
            _detection(1, left=0.0),
            _detection(1, left=0.7),
            _detection(2, left=0.0),
            _detection(2, left=0.7),
        ] + [_hash_row(1, SAME), _hash_row(2, SAME)]
        result, _client = _run(rows)
        assert result.data["track_count"] == 2

    def test_a_missing_hash_is_treated_as_a_cut(self):
        """Unknown continuity is not continuity; assuming it would merge two shots."""
        rows = [_detection(1), _detection(2)] + [_hash_row(1, SAME), _hash_row(2, "")]
        result, _client = _run(rows)
        assert result.data["cut_count"] == 1

    def test_screen_time_counts_sampled_frames_not_the_span(self):
        """A track that skipped frames was not on screen during the gap, and charging it
        for that time would inflate the rollups that decide who a video is about."""
        rows = [_detection(1), _detection(3)] + [
            _hash_row(index, SAME) for index in (1, 2, 3)
        ]
        _result, client = _run(rows, frameIntervalSec=1)
        row = _track_rows(client)[0]
        assert row["frame_start"] == 1
        assert row["frame_end"] == 3
        assert row["screen_time_ms"] == 2000


class TestQualityRanking:
    def test_a_very_dark_track_still_produces_best_frames(self):
        """An absolute brightness ceiling rejected 98-100% of the lightest-lit
        people's faces while passing 89% of a dark-skinned anchor's. The failure mode was
        "this person has no usable frames"."""
        rows = [_detection(1, brightness=4.0), _detection(2, brightness=6.0)] + [
            _hash_row(index, SAME) for index in (1, 2)
        ]
        _result, client = _run(rows)
        assert len(_track_rows(client)[0]["best_frames"]) == 2

    def test_a_very_soft_track_still_produces_best_frames(self):
        rows = [_detection(1, sharpness=0.4), _detection(2, sharpness=0.9)] + [
            _hash_row(index, SAME) for index in (1, 2)
        ]
        _result, client = _run(rows)
        assert len(_track_rows(client)[0]["best_frames"]) == 2

    def test_best_frames_are_ranked(self):
        rows = [_detection(1, sharpness=10.0), _detection(2, sharpness=90.0)] + [
            _hash_row(index, SAME) for index in (1, 2)
        ]
        _result, client = _run(rows)
        best = _track_rows(client)[0]["best_frames"]
        assert best[0]["frame_index"] == 2
        assert [frame["quality_rank"] for frame in best] == [1, 2]

    def test_a_profile_only_track_still_produces_a_best_frame(self):
        """Losing a person entirely is worse than showing a reviewer an imperfect crop."""
        rows = [_detection(1, yaw=80.0), _detection(2, yaw=75.0)] + [
            _hash_row(index, SAME) for index in (1, 2)
        ]
        _result, client = _run(rows)
        row = _track_rows(client)[0]
        assert len(row["best_frames"]) == 2
        assert row["pose_ok_count"] == 0

    def test_frontal_frames_sort_ahead_of_profiles(self):
        rows = [
            _detection(1, yaw=80.0, sharpness=99.0),
            _detection(2, yaw=0.0, sharpness=1.0),
        ] + [_hash_row(index, SAME) for index in (1, 2)]
        _result, client = _run(rows)
        assert _track_rows(client)[0]["best_frames"][0]["frame_index"] == 2

    def test_the_best_frame_count_is_capped(self):
        rows = [_detection(index) for index in range(1, 16)] + [
            _hash_row(index, SAME) for index in range(1, 16)
        ]
        _result, client = _run(rows, bestFramesPerTrack=3)
        assert len(_track_rows(client)[0]["best_frames"]) == 3


class TestInputHandling:
    def test_an_empty_reference_list_is_a_broken_wire_not_an_empty_asset(self):
        """Treating it as the latter would publish an empty appearances lane over a real
        one."""
        client = FakeS3Client()
        ctx = FakeNodeContext(
            config={"assetId": "asset-1"},
            s3=FakeS3Helpers(client=client),
            logger=MagicMock(),
        )
        with pytest.raises(ValueError, match="broken wire"):
            handler.__wrapped__(ctx, FakeNodeInput())

    def test_multiple_window_artifacts_are_all_read(self):
        client = FakeS3Client()
        first = _write_artifact(
            client, "detect", [_detection(1), _hash_row(1, SAME)], sub="w00000/"
        )
        second = _write_artifact(
            client, "detect", [_detection(2), _hash_row(2, SAME)], sub="w00001/"
        )
        ctx = FakeNodeContext(
            config={"assetId": "asset-1"},
            s3=FakeS3Helpers(client=client),
            logger=MagicMock(),
        )
        result = handler.__wrapped__(
            ctx,
            FakeNodeInput(
                data={
                    "results": [
                        {"asset_id": "asset-1", "detections": first},
                        {"asset_id": "asset-1", "detections": second},
                    ]
                }
            ),
        )
        assert result.data["detection_count"] == 2
        assert result.data["track_count"] == 1

    def test_the_asset_id_comes_from_the_map_result_when_absent_from_config(self):
        client = FakeS3Client()
        reference = _write_artifact(
            client, "detect", [_detection(1), _hash_row(1, SAME)]
        )
        ctx = FakeNodeContext(
            config={}, s3=FakeS3Helpers(client=client), logger=MagicMock()
        )
        result = handler.__wrapped__(
            ctx,
            FakeNodeInput(
                data={
                    "results": [{"asset_id": "asset-from-map", "detections": reference}]
                }
            ),
        )
        assert result.data["asset_id"] == "asset-from-map"

    def test_a_corrupt_window_artifact_is_never_absorbed(self):
        """A truncated detection set would produce tracks that look complete."""
        from node_middleware.artifact_io import ArtifactIntegrityError

        client = FakeS3Client()
        reference = _write_artifact(
            client, "detect", [_detection(1), _hash_row(1, SAME)]
        )
        prefix = f"{RUN_PREFIX}/detect/"
        client.objects[f"{prefix}part-00000.jsonl.gz"] = gzip.compress(
            b'{"tampered": true}\n'
        )
        ctx = FakeNodeContext(
            config={"assetId": "asset-1", "detectionArtifacts": [reference]},
            s3=FakeS3Helpers(client=client),
            logger=MagicMock(),
        )
        with pytest.raises(ArtifactIntegrityError):
            handler.__wrapped__(ctx, FakeNodeInput())

    def test_no_detections_yields_no_tracks_without_failing(self):
        """An artifact that genuinely holds zero detections is an asset with no faces."""
        result, _client = _run([_hash_row(1, SAME)])
        assert result.data["track_count"] == 0
        assert result.data["detection_count"] == 0


class _MapAwareS3Helpers(FakeS3Helpers):
    """``FakeS3Helpers`` plus the ``get_json`` the map-manifest path reads through."""

    def __init__(self, client: FakeS3Client, documents: dict[str, Any]) -> None:
        super().__init__(client=client)
        self.documents = documents
        self.reads: list[str] = []

    def get_json(self, uri: str) -> Any:
        self.reads.append(uri)
        if uri not in self.documents:
            raise RuntimeError(f"NoSuchKey: {uri}")
        return self.documents[uri]


class TestDetectionsAreCollectedThroughTheMapManifest:
    """``map-items`` keeps per-chunk outputs OUT of its own output, deliberately.

    A Map result that accumulated a broadcast's 7,327 detections inline is exactly what the
    artifact contract exists to prevent, so the finalize step reports counts and a manifest
    URI and nothing else. That makes the manifest the only route to each window's detect
    reference — and before this path existed, wiring the shipped fan-out to this node found
    no references at all and raised "broken wire" on a perfectly healthy run.
    """

    @staticmethod
    def _map_run(
        client: FakeS3Client, window_rows: list[list[dict]]
    ) -> tuple[str, dict[str, Any]]:
        manifest_uri = f"s3://{BUCKET}/executions/t-1/p-1/e-1/nodes/n_windows/map-runs/mr-1/manifest.json"
        chunks = []
        documents: dict[str, Any] = {}
        for index, rows in enumerate(window_rows):
            reference = _write_artifact(client, "detect", rows, sub=f"w{index:05d}/")
            output_uri = (
                f"s3://{BUCKET}/executions/t-1/p-1/e-1/nodes/n_windows/"
                f"map-runs/mr-1/chunks/{index}/output.json"
            )
            documents[output_uri] = {
                "data": {
                    "asset_id": "asset-1",
                    "window_index": index,
                    "detections": reference,
                    "frame_count": len(rows),
                },
                "source_instance_id": "n_detect",
                "source_handle": "",
                "artifacts": {},
            }
            chunks.append({"index": index, "output_uri": output_uri})
        documents[manifest_uri] = {
            "manifest_version": 1,
            "map_run_id": "mr-1",
            "item_count": len(window_rows),
            "chunk_count": len(window_rows),
            "chunks": chunks,
        }
        return manifest_uri, documents

    def _run(self, window_rows: list[list[dict]], **config: Any):
        client = FakeS3Client()
        manifest_uri, documents = self._map_run(client, window_rows)
        merged = {"assetId": "asset-1"}
        merged.update(config)
        ctx = FakeNodeContext(
            config=merged,
            s3=_MapAwareS3Helpers(client, documents),
            logger=MagicMock(),
        )
        data = {"manifest_uri": manifest_uri, "chunk_count": len(window_rows)}
        return handler.__wrapped__(ctx, FakeNodeInput(data=data)), client, ctx

    def test_every_window_in_the_manifest_contributes_its_detections(self):
        result, client, _ = self._run(
            [
                [_detection(1), _hash_row(1, SAME)],
                [_detection(2), _hash_row(2, SAME)],
            ]
        )
        assert result.data["detection_count"] == 2
        assert result.data["track_count"] == 1

    def test_chunks_are_read_in_index_order(self):
        """Track assembly walks frames in order; reading window 3 before window 1 would
        put a cut where the picture did not change and split one person into two tracks."""
        _, _, ctx = self._run(
            [
                [_detection(1), _hash_row(1, SAME)],
                [_detection(2), _hash_row(2, SAME)],
                [_detection(3), _hash_row(3, SAME)],
            ]
        )
        chunk_reads = [uri for uri in ctx.s3.reads if "/chunks/" in uri]
        assert chunk_reads == sorted(
            chunk_reads, key=lambda uri: int(uri.split("/chunks/")[1].split("/")[0])
        )

    def test_an_explicit_detection_artifact_list_still_wins(self):
        """The escape hatch, for driving this node outside the shipped wiring."""
        client = FakeS3Client()
        reference = _write_artifact(
            client, "detect", [_detection(1), _hash_row(1, SAME)], sub="w00000/"
        )
        ctx = FakeNodeContext(
            config={"assetId": "asset-1", "detectionArtifacts": [reference]},
            s3=_MapAwareS3Helpers(client, {}),
            logger=MagicMock(),
        )
        result = handler.__wrapped__(
            ctx, FakeNodeInput(data={"manifest_uri": "s3://nowhere/manifest.json"})
        )
        assert result.data["detection_count"] == 1
        assert not [uri for uri in ctx.s3.reads if "nowhere" in uri]

    def test_an_explicit_manifest_uri_config_is_honoured(self):
        client = FakeS3Client()
        manifest_uri, documents = self._map_run(
            client, [[_detection(1), _hash_row(1, SAME)]]
        )
        ctx = FakeNodeContext(
            config={"assetId": "asset-1", "mapManifestUri": manifest_uri},
            s3=_MapAwareS3Helpers(client, documents),
            logger=MagicMock(),
        )
        result = handler.__wrapped__(ctx, FakeNodeInput())
        assert result.data["detection_count"] == 1

    def test_a_missing_chunk_output_raises_rather_than_shortening_the_timeline(self):
        """map-items under fail_fast already failed the run if a chunk failed, so a missing
        output means the manifest and the map run disagree. Skipping it would publish an
        appearances lane with a hole in it and report success."""
        client = FakeS3Client()
        manifest_uri, documents = self._map_run(
            client,
            [[_detection(1), _hash_row(1, SAME)], [_detection(2), _hash_row(2, SAME)]],
        )
        missing = next(uri for uri in documents if "/chunks/1/" in uri)
        del documents[missing]
        ctx = FakeNodeContext(
            config={"assetId": "asset-1"},
            s3=_MapAwareS3Helpers(client, documents),
            logger=MagicMock(),
        )
        with pytest.raises(ValueError, match="hole in it"):
            handler.__wrapped__(ctx, FakeNodeInput(data={"manifest_uri": manifest_uri}))

    def test_a_manifest_with_no_chunks_is_a_broken_wire(self):
        client = FakeS3Client()
        manifest_uri = "s3://b/manifest.json"
        ctx = FakeNodeContext(
            config={"assetId": "asset-1"},
            s3=_MapAwareS3Helpers(
                client, {manifest_uri: {"manifest_version": 1, "chunks": []}}
            ),
            logger=MagicMock(),
        )
        with pytest.raises(ValueError, match="lists no chunks"):
            handler.__wrapped__(ctx, FakeNodeInput(data={"manifest_uri": manifest_uri}))

    def test_a_chunk_output_without_the_data_envelope_is_refused(self):
        """A node output document is always ``{data, source_instance_id, ...}``. Reading a
        bare payload would silently find no ``detections`` key and lose the window."""
        client = FakeS3Client()
        manifest_uri, documents = self._map_run(
            client, [[_detection(1), _hash_row(1, SAME)]]
        )
        chunk_uri = next(uri for uri in documents if "/chunks/" in uri)
        documents[chunk_uri] = {"asset_id": "asset-1", "detections": {}}
        ctx = FakeNodeContext(
            config={"assetId": "asset-1"},
            s3=_MapAwareS3Helpers(client, documents),
            logger=MagicMock(),
        )
        with pytest.raises(ValueError, match="no 'data' envelope"):
            handler.__wrapped__(ctx, FakeNodeInput(data={"manifest_uri": manifest_uri}))

    def test_a_chunk_naming_no_output_document_is_refused(self):
        client = FakeS3Client()
        manifest_uri = "s3://b/manifest.json"
        ctx = FakeNodeContext(
            config={"assetId": "asset-1"},
            s3=_MapAwareS3Helpers(
                client,
                {manifest_uri: {"chunks": [{"index": 0}]}},
            ),
            logger=MagicMock(),
        )
        with pytest.raises(ValueError, match="names no output document"):
            handler.__wrapped__(ctx, FakeNodeInput(data={"manifest_uri": manifest_uri}))

    def test_the_asset_id_error_names_where_it_has_to_come_from(self):
        """It is NOT derivable from a map-items output — that node reports counts and a
        manifest URI, not the per-window payloads — so the message must send an author to
        the template rather than to the upstream node."""
        client = FakeS3Client()
        manifest_uri, documents = self._map_run(
            client, [[_detection(1), _hash_row(1, SAME)]]
        )
        ctx = FakeNodeContext(
            config={}, s3=_MapAwareS3Helpers(client, documents), logger=MagicMock()
        )
        with pytest.raises(ValueError) as excinfo:
            handler.__wrapped__(ctx, FakeNodeInput(data={"manifest_uri": manifest_uri}))
        assert "map-items" in str(excinfo.value)
        assert "assetId" in str(excinfo.value)



class TestShotContainment:
    """Shot boundaries as containment cuts.

    `assemble_tracks` already terminates every open track at a cut, so containment needed
    no new mechanism — only the boundaries. What the tests pin is the two decisions around
    that:

    **Unioned, not substituted.** The dHash detector and the shot lane fail in opposite
    directions: dHash misses a cut between two similarly-lit shots, and the shot lane can be
    coarser than the frame grid. Taking either alone silently drops the cuts only the other
    finds, and a MISSED cut is the expensive direction — it lets two people standing in the
    same part of frame become one track and then one identity. An extra cut only splits one
    person's presence in two, which the cluster step reunites by vector similarity.

    **Tolerant of junk, and absent by default.** A shots lane is an OPTIONAL input, so
    refusing a run over a malformed boundary list would let an optional enhancement break
    the pipeline it was meant to improve.
    """

    class _Inputs:
        def __init__(self, data=None):
            self.data = data or {}

    def test_boundaries_come_from_the_config(self):
        assert handler_module._shot_boundaries({"shotBoundaries": "0,120,240"}, self._Inputs()) == {
            0,
            120,
            240,
        }

    def test_boundaries_fall_back_to_the_upstream_output(self):
        """The shape `shot-detect` emits, so one producer feeds both face-plan and
        face-track with no adapter."""
        assert handler_module._shot_boundaries({}, self._Inputs({"shot_boundaries": "7,14"})) == {7, 14}

    def test_the_config_wins_over_the_upstream_output(self):
        assert handler_module._shot_boundaries(
            {"shotBoundaries": "1"}, self._Inputs({"shot_boundaries": "99"})
        ) == {1}

    def test_absent_boundaries_yield_an_empty_set(self):
        """Shots stay OPTIONAL for faces: with no lane the node behaves exactly as
        it did before."""
        assert handler_module._shot_boundaries({}, self._Inputs()) == set()

    def test_an_empty_string_yields_an_empty_set(self):
        assert handler_module._shot_boundaries({"shotBoundaries": ""}, self._Inputs()) == set()

    def test_whitespace_and_blank_entries_are_tolerated(self):
        assert handler_module._shot_boundaries({"shotBoundaries": " 5 , ,10 "}, self._Inputs()) == {
            5,
            10,
        }

    def test_unparseable_entries_are_dropped_not_fatal(self):
        """Refusing the run would make an optional enhancement able to break the pipeline
        it was meant to improve. A dropped boundary costs one containment cut, which dHash
        may catch anyway."""
        assert handler_module._shot_boundaries(
            {"shotBoundaries": "5,junk,10"}, self._Inputs()
        ) == {5, 10}

    def test_negative_frame_numbers_are_dropped(self):
        """There is no frame before zero, and a negative index would never match a frame
        so it would sit in the cut set doing nothing."""
        assert handler_module._shot_boundaries({"shotBoundaries": "-3,5"}, self._Inputs()) == {5}

    def test_a_list_is_accepted_as_well_as_a_string(self):
        """A template substitutes a string; a node wired directly may pass a list."""
        assert handler_module._shot_boundaries({"shotBoundaries": [1, 2, "3"]}, self._Inputs()) == {
            1,
            2,
            3,
        }

    def test_a_shot_boundary_terminates_a_track_that_dhash_would_have_continued(self):
        """The containment property itself, through the real tracker.

        Two detections in the SAME position on consecutive frames would otherwise be one
        track — which is exactly how two people who stand in the same part of frame become
        one identity.
        """
        from node_middleware.faces import BoundingBox, Detection, assemble_tracks

        box = BoundingBox(left=0.4, top=0.4, width=0.2, height=0.2)
        detections = [
            Detection(frame_index=0, box=box, confidence=99.0),
            Detection(frame_index=1, box=box, confidence=99.0),
        ]
        assert len(assemble_tracks(detections, cuts=())) == 1
        assert len(assemble_tracks(detections, cuts=(1,))) == 2


# ---------------------------------------------------------------------------
# 1.0.1 — the declared output_schema holds against the real handler
# ---------------------------------------------------------------------------
from pathlib import Path  # noqa: E402

from medialake_node_core.output_contract import (  # noqa: E402
    assert_output_matches_manifest,
    load_manifest,
)

_MANIFEST = load_manifest(Path(__file__).resolve().parents[1] / "node-manifest.json")


class TestTheDeclarationMatchesTheHandler:
    """G15 checks every shipped `{{nodes.face_track.output.…}}` reference against this
    declaration, and treats it as EXHAUSTIVE — so it is declared from the handler's real
    return and held there in both directions."""

    def test_a_run_with_tracks_emits_exactly_what_is_declared(self):
        rows = [_detection(1), _detection(2)] + [_hash_row(index, SAME) for index in (1, 2)]
        result, _client = _run(rows)
        assert result.data["track_count"] == 1
        assert_output_matches_manifest(result.data, _MANIFEST, label="tracks")

    def test_a_run_with_no_detections_emits_the_same_shape(self):
        result, _client = _run([_hash_row(1, SAME)])
        assert result.data["track_count"] == 0
        assert_output_matches_manifest(result.data, _MANIFEST, label="empty")
