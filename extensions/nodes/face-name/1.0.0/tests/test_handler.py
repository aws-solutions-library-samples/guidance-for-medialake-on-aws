"""Tests for ``face-name``.

Two invariants carry the section, and both are about what the node must NOT do:

* **The rows carry no ``personId``.** This is the ``personId`` correction. ``personId`` means the
  canonical entity id; a cluster id is never one. Writing a run-local cluster id into
  that field would break erasure (which enumerates by entity) and the rollups (which fold
  by entity), and the damage would be invisible until somebody exercised a right to
  erasure. A test asserts the key is ABSENT rather than null, because a null would have to
  be special-cased by every consumer that reads the lane.
* **No persistent collection is touched.** ``RecognizeCelebrities`` takes no collection,
  and that is the capability boundary letting a deployment run appearance analysis without
  ever reading a tenant's stored biometrics.

Plus the vote's own rules, which decide whether a person gets named at all.
"""

from __future__ import annotations

import gzip
import hashlib
import json
import threading
import time
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import handler as handler_module
import pytest
from handler import (
    DEFAULT_VOTE_FRAMES,
    VOTE_COVERAGE_MIN_FRAMES,
    VOTE_INSTANT_MIN_COVERAGE,
    handler,
)
from node_middleware.faces import NAME_VOTE_INSTANT_SCORE, NAME_VOTE_MIN_DATAPOINTS

BUCKET = "mlake-dev-pipeline-data"

#: The cluster's face on every best frame, and — unless a test says otherwise — where
#: the fake provider reports the recognised celebrity. A vote only counts a celebrity
#: whose box overlaps the cluster's, so the two have to agree for a match to be a vote.
FACE_BOX = {"Left": 0.4, "Top": 0.2, "Width": 0.1, "Height": 0.2}
ELSEWHERE_BOX = {"Left": 0.75, "Top": 0.1, "Width": 0.1, "Height": 0.2}


def _celebrity(name: str, score: float, *, box: dict | None = None, **extra: Any) -> dict:
    return {
        "Name": name,
        "MatchConfidence": score,
        "Face": {"BoundingBox": box or FACE_BOX},
        **extra,
    }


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


class FakeRekognition:
    """Records every API name called, so a test can assert none touches a collection.

    Thread-safe: the handler calls it from a worker pool, and an unlocked ``+=`` can
    lose an increment — which would make the exact call-count assertions flaky.
    """

    def __init__(
        self,
        celebrities: list[dict] | None = None,
        *,
        delay: float = 0.0,
        on_call: Any = None,
    ) -> None:
        self.called: list[str] = []
        self.celebrities = celebrities or []
        self.calls = 0
        self.delay = delay
        self.on_call = on_call
        self.in_flight = 0
        self.max_in_flight = 0
        self._lock = threading.Lock()

    def recognize_celebrities(self, **_kwargs: Any) -> dict:
        celebrities = [
            celebrity if "Face" in celebrity else {**celebrity, "Face": {"BoundingBox": FACE_BOX}}
            for celebrity in self.celebrities
        ]
        with self._lock:
            self.called.append("recognize_celebrities")
            self.calls += 1
            self.in_flight += 1
            self.max_in_flight = max(self.max_in_flight, self.in_flight)
            if self.on_call is not None:
                self.on_call()
        try:
            if self.delay:
                time.sleep(self.delay)
            return {"CelebrityFaces": celebrities}
        finally:
            with self._lock:
                self.in_flight -= 1

    def __getattr__(self, name: str):
        def _fail(**_kwargs: Any):
            self.called.append(name)
            raise AssertionError(f"face-name must not call {name}")

        return _fail


@dataclass
class FakeS3Helpers:
    client: Any = None


@dataclass
class FakeNodeContext:
    pipeline_id: str = "p-1"
    execution_id: str = "e-1"
    correlation_id: str = "c-1"
    tenant_id: str = "t-1"
    node_id: str = "face-name"
    instance_id: str = "n_face_name"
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


def _cluster(cluster_id: str = "cl-0000", *, tracks: int = 3, frames: int = 10) -> dict:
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
                "frame_index": index,
                "box": dict(FACE_BOX),
                "quality_rank": index,
                "track_id": "t0",
            }
            for index in range(1, frames + 1)
        ],
    }


def _run(
    clusters: list[dict],
    *,
    celebrities: list[dict] | None = None,
    rekognition: FakeRekognition | None = None,
    **config: Any,
):
    client = FakeS3Client()
    frames = [{"frame_index": index, "key": f"f{index}.jpg"} for index in range(1, 20)]
    for frame in frames:
        client.objects[frame["key"]] = b"jpeg"
    clusters_ref = _write_artifact(client, "cluster", clusters)
    frames_ref = _write_artifact(client, "frames", frames)
    merged = {
        "assetId": "asset-1",
        "clustersArtifact": clusters_ref,
        "framesArtifact": frames_ref,
    }
    merged.update(config)
    rekognition = rekognition or FakeRekognition(celebrities)
    ctx = FakeNodeContext(
        config=merged,
        s3=FakeS3Helpers(client=client),
        logger=MagicMock(),
        rekognition=rekognition,
    )
    return handler.__wrapped__(ctx, FakeNodeInput()), client, rekognition


def _appearance_rows(client: FakeS3Client) -> list[dict[str, Any]]:
    manifest_key = next(
        key for key in client.puts if key.endswith("manifest.json") and "/appearance/" in key
    )
    manifest = json.loads(client.objects[manifest_key])
    prefix = manifest_key[: -len("manifest.json")]
    rows: list[dict[str, Any]] = []
    for part in manifest["parts"]:
        decoded = gzip.decompress(client.objects[prefix + part["name"]]).decode("utf-8")
        rows.extend(json.loads(line) for line in decoded.splitlines() if line.strip())
    return rows


@pytest.fixture(autouse=True)
def naming_on(monkeypatch):
    monkeypatch.setenv("FACES_CELEBRITY_NAMING_ENABLED", "true")


class TestNoPersonId:
    def test_the_rows_carry_no_person_id_key_at_all(self):
        """PersonId means the canonical entity id and a cluster id is never one.
        Absent rather than null — a null would have to be special-cased by every consumer
        that reads the lane."""
        _result, client, _rek = _run([_cluster()])
        payload = _appearance_rows(client)[0]["payload"]
        assert "personId" not in payload
        assert payload["clusterId"] == "cl-0000"

    def test_the_cluster_id_is_the_join_key_the_overlay_will_use(self):
        _result, client, _rek = _run([_cluster("cl-0007")])
        assert _appearance_rows(client)[0]["payload"]["clusterId"] == "cl-0007"

    def test_a_named_cluster_still_carries_no_person_id(self):
        """Even a confidently named public figure gets no personId here — naming is not
        identity resolution, and the entity may not exist yet."""
        _result, client, _rek = _run(
            [_cluster()], celebrities=[{"Name": "Jane Doe", "MatchConfidence": 99.0}]
        )
        payload = _appearance_rows(client)[0]["payload"]
        assert payload["label"] == "Jane Doe"
        assert "personId" not in payload


class TestNoCollectionAccess:
    def test_only_recognize_celebrities_is_called(self):
        """The capability boundary: RecognizeCelebrities takes no collection, so a
        deployment can run appearance analysis without reading stored biometrics."""
        _result, _client, rekognition = _run([_cluster()])
        assert set(rekognition.called) == {"recognize_celebrities"}

    def test_no_search_or_index_is_attempted(self):
        _result, _client, rekognition = _run([_cluster()])
        assert not any(
            name in rekognition.called
            for name in ("search_faces_by_image", "index_faces", "create_collection")
        )


class TestVote:
    def test_an_instant_score_names_from_one_datapoint(self):
        """An unambiguous public figure should not need ten frames; demanding them would
        leave a plainly recognisable person unnamed on short content."""
        result, client, _rek = _run(
            [_cluster(frames=1)],
            celebrities=[{"Name": "Jane Doe", "MatchConfidence": NAME_VOTE_INSTANT_SCORE}],
        )
        assert result.data["named_count"] == 1
        payload = _appearance_rows(client)[0]["payload"]
        assert payload["nameSource"] == "celebrity_vote"
        assert payload["celebrityVote"]["instant"] is True

    def test_the_provider_id_rides_the_vote(self):
        """1.1.0's reason to exist: ``celebrityVote.celebrityId`` is the lookup key
        that lets a reviewer's confirmation bind durable evidence downstream.
        The NAME alone cannot — it is a display
        string, not a key."""
        _result, client, _rek = _run(
            [_cluster(frames=1)],
            celebrities=[
                {
                    "Name": "Jane Doe",
                    "MatchConfidence": NAME_VOTE_INSTANT_SCORE,
                    "Id": "1JANE",
                }
            ],
        )
        vote = _appearance_rows(client)[0]["payload"]["celebrityVote"]
        assert vote["celebrityId"] == "1JANE"

    def test_an_id_less_vote_keeps_the_exact_one_zero_payload_shape(self):
        """A provider response with no Id must not grow the payload — 1.0.0
        consumers and this version must see byte-identical vote shapes there."""
        _result, client, _rek = _run(
            [_cluster(frames=1)],
            celebrities=[{"Name": "Jane Doe", "MatchConfidence": NAME_VOTE_INSTANT_SCORE}],
        )
        vote = _appearance_rows(client)[0]["payload"]["celebrityVote"]
        assert "celebrityId" not in vote
        assert set(vote) == {"name", "score", "datapoints", "instant"}

    def test_a_weak_plurality_below_the_datapoint_minimum_names_nothing(self):
        """This is what stops one lucky frame naming somebody."""
        result, client, _rek = _run(
            [_cluster(frames=2)],
            celebrities=[{"Name": "Jane Doe", "MatchConfidence": 91.0}],
        )
        assert result.data["named_count"] == 0
        assert _appearance_rows(client)[0]["payload"]["nameSource"] == "none"

    def test_enough_weak_datapoints_do_name(self):
        result, _client, rekognition = _run(
            [_cluster(frames=NAME_VOTE_MIN_DATAPOINTS)],
            celebrities=[{"Name": "Jane Doe", "MatchConfidence": 91.0}],
        )
        assert rekognition.calls == NAME_VOTE_MIN_DATAPOINTS
        assert result.data["named_count"] == 1

    def test_more_frames_are_asked_than_the_plurality_tier_requires(self):
        """1.3.1. Until now this was capped AT ``NAME_VOTE_MIN_DATAPOINTS``, on the
        reasoning that "more frames cannot change a decision the vote has already
        reached". That reasoning was wrong twice over.

        Structurally: reaching ``min_datapoints`` COUNTED votes out of
        ``min_datapoints`` ASKED frames requires every single frame to return a
        celebrity on the cluster's own face box, and frames routinely return none. The
        plurality tier was therefore unreachable, not merely strict, and the two-tier
        vote was a one-tier vote — whichever match scored highest decided.

        Empirically: a 556-track cluster of Billy Bob Thornton was named "Juan Gabriel
        Pareja" because 3 of its first 10 frames matched Pareja and none matched anyone
        else. Asked 24 frames the same cluster counts 15 matches, 12 of them Thornton,
        and both tiers answer Thornton.
        """
        assert DEFAULT_VOTE_FRAMES > NAME_VOTE_MIN_DATAPOINTS, (
            "a frame budget equal to the datapoint minimum makes the plurality tier unreachable"
        )
        _result, _client, rekognition = _run([_cluster(frames=50)])
        # The helper's frame artifact holds 19 resolvable keys, so that is the cap here;
        # what matters is that it is no longer clamped down to the datapoint minimum.
        assert rekognition.calls > NAME_VOTE_MIN_DATAPOINTS

    def test_the_frame_budget_is_still_bounded(self):
        """It is a wider bound, not an unbounded one — every frame is billable."""
        _result, _client, rekognition = _run([_cluster(frames=50)], voteFrames=6)
        assert rekognition.calls == 6

    def test_a_failed_call_for_one_frame_does_not_fail_the_vote(self):
        client = FakeS3Client()
        frames = [{"frame_index": index, "key": f"f{index}.jpg"} for index in range(1, 20)]
        # Only the second frame's object exists, so the first read fails.
        client.objects["f2.jpg"] = b"jpeg"
        clusters_ref = _write_artifact(client, "cluster", [_cluster(frames=2)])
        frames_ref = _write_artifact(client, "frames", frames)
        rekognition = FakeRekognition([{"Name": "Jane Doe", "MatchConfidence": 99.0}])
        ctx = FakeNodeContext(
            config={
                "assetId": "asset-1",
                "clustersArtifact": clusters_ref,
                "framesArtifact": frames_ref,
            },
            s3=FakeS3Helpers(client=client),
            logger=MagicMock(),
            rekognition=rekognition,
        )
        result = handler.__wrapped__(ctx, FakeNodeInput())
        assert result.data["named_count"] == 1


class TestGating:
    def test_the_deployment_flag_off_makes_no_call(self, monkeypatch):
        monkeypatch.delenv("FACES_CELEBRITY_NAMING_ENABLED", raising=False)
        result, client, rekognition = _run([_cluster()])
        assert rekognition.calls == 0
        assert result.data["celebrity_naming_enabled"] is False
        # The rows still exist: an unnamed cluster is still an appearance.
        assert len(_appearance_rows(client)) == 1

    def test_the_per_node_opt_out_makes_no_call(self):
        result, client, rekognition = _run([_cluster()], celebrityNaming=False)
        assert rekognition.calls == 0
        assert len(_appearance_rows(client)) == 1
        assert _appearance_rows(client)[0]["payload"]["nameSource"] == "none"


class TestLaneShape:
    def test_the_row_is_a_write_ready_segment(self):
        _result, client, _rek = _run([_cluster()], frameIntervalSec=2)
        row = _appearance_rows(client)[0]
        assert row["timeRange"]["start_time"]["value"] == 2.0
        assert row["timeRange"]["duration"]["value"] == 24.0
        assert "payload" in row

    def test_the_namespace_is_named_but_not_written_by_this_node(self):
        """Exactly two nodes may write scope-owner metadata; the point is that the
        write is a node you can see in the DAG."""
        result, _client, _rek = _run([_cluster()])
        assert result.data["segments_namespace"] == "appearances.people"

    def test_zero_clusters_writes_a_real_empty_artifact(self):
        result, _client, _rek = _run([])
        assert result.data["cluster_count"] == 0
        assert result.data["appearances"]["total_items"] == 0


class _FakeClock:
    """A monotonic clock that only moves when told to — the budget, made deterministic."""

    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now

    def advance(self, seconds: float = 1.0) -> None:
        self.now += seconds


class TestConcurrencyAndBudget:
    """The 244-cluster timeout: ~2,400 sequential calls against a 300 s Lambda failed
    the whole pipeline with no rows at all. The calls now run on a pool, and a budget
    turns "ran out of time" into "wrote the rows, named what it reached"."""

    def test_calls_run_concurrently_but_within_the_pool_bound(self):
        rekognition = FakeRekognition(delay=0.02)
        result, _client, _rek = _run(
            [_cluster(f"cl-{index:04d}") for index in range(6)],
            rekognition=rekognition,
            voteConcurrency=4,
        )
        assert rekognition.calls == 6 * NAME_VOTE_MIN_DATAPOINTS
        assert 1 < rekognition.max_in_flight <= 4
        assert result.data["vote_budget_exhausted"] is False
        assert result.data["voted_cluster_count"] == 6
        assert result.data["unvoted_cluster_count"] == 0

    def test_an_exhausted_budget_still_writes_every_row(self, monkeypatch):
        """The run succeeds and every cluster is still an appearance; only the clusters
        the budget reached carry a vote."""
        clock = _FakeClock()
        monkeypatch.setattr(handler_module, "_clock", clock)
        rekognition = FakeRekognition(
            [{"Name": "Jane Doe", "MatchConfidence": 91.0}], on_call=clock.advance
        )
        result, client, _rek = _run(
            [_cluster("cl-0000"), _cluster("cl-0001"), _cluster("cl-0002")],
            rekognition=rekognition,
            voteConcurrency=1,
            voteBudgetSeconds=NAME_VOTE_MIN_DATAPOINTS,
        )
        # Exactly one cluster's worth of calls fit; nothing started after the deadline.
        assert rekognition.calls == NAME_VOTE_MIN_DATAPOINTS
        assert result.data["celebrity_calls"] == NAME_VOTE_MIN_DATAPOINTS
        assert result.data["vote_budget_exhausted"] is True
        assert result.data["voted_cluster_count"] == 1
        assert result.data["unvoted_cluster_count"] == 2
        assert result.data["named_count"] == 1

        rows = {row["payload"]["clusterId"]: row["payload"] for row in _appearance_rows(client)}
        assert set(rows) == {"cl-0000", "cl-0001", "cl-0002"}
        assert rows["cl-0000"]["nameSource"] == "celebrity_vote"
        assert rows["cl-0001"]["nameSource"] == "none"
        assert rows["cl-0002"]["nameSource"] == "none"

    def test_a_partly_reached_cluster_votes_on_what_it_got(self, monkeypatch):
        """Fewer datapoints is a weaker vote, not a skipped one — the vote's own rules
        decide what they are worth, exactly as they do when a frame's call fails."""
        clock = _FakeClock()
        monkeypatch.setattr(handler_module, "_clock", clock)
        rekognition = FakeRekognition(
            [{"Name": "Jane Doe", "MatchConfidence": 91.0}], on_call=clock.advance
        )
        result, client, _rek = _run(
            [_cluster("cl-0000")],
            rekognition=rekognition,
            voteConcurrency=1,
            voteBudgetSeconds=3,
        )
        assert rekognition.calls == 3
        assert result.data["voted_cluster_count"] == 1
        # 3 weak datapoints is below the minimum: reached, voted, and undecided.
        assert result.data["named_count"] == 0
        assert _appearance_rows(client)[0]["payload"]["nameSource"] == "none"

    def test_recurring_clusters_are_asked_first(self, monkeypatch):
        """Only recurring clusters mint identities, so when the budget cannot cover
        everything, it is the one-off faces that go unasked."""
        clock = _FakeClock()
        monkeypatch.setattr(handler_module, "_clock", clock)
        rekognition = FakeRekognition(
            [{"Name": "Jane Doe", "MatchConfidence": 99.0}], on_call=clock.advance
        )
        one_off = _cluster("cl-0000", tracks=1)
        recurring = _cluster("cl-0001", tracks=3)
        result, client, _rek = _run(
            [one_off, recurring],
            rekognition=rekognition,
            voteConcurrency=1,
            voteBudgetSeconds=NAME_VOTE_MIN_DATAPOINTS,
        )
        rows = {row["payload"]["clusterId"]: row["payload"] for row in _appearance_rows(client)}
        assert rows["cl-0001"]["nameSource"] == "celebrity_vote"
        assert rows["cl-0000"]["nameSource"] == "none"
        assert result.data["unvoted_cluster_count"] == 1

    def test_an_instant_name_still_collects_every_capped_datapoint(self):
        """The cap is not cut short by an instant decision: the datapoint count rides
        the vote, and face-resolve only trusts a name with enough of them."""
        result, client, rekognition = _run(
            [_cluster(frames=NAME_VOTE_MIN_DATAPOINTS)],
            celebrities=[{"Name": "Jane Doe", "MatchConfidence": 99.0}],
        )
        assert rekognition.calls == NAME_VOTE_MIN_DATAPOINTS
        vote = _appearance_rows(client)[0]["payload"]["celebrityVote"]
        assert vote["instant"] is True
        assert vote["datapoints"] == NAME_VOTE_MIN_DATAPOINTS

    def test_naming_off_reports_no_unvoted_clusters(self, monkeypatch):
        """With naming off nothing was going to be asked, so nothing is "unreached"."""
        monkeypatch.delenv("FACES_CELEBRITY_NAMING_ENABLED", raising=False)
        result, _client, _rek = _run([_cluster(), _cluster("cl-0001")])
        assert result.data["unvoted_cluster_count"] == 0
        assert result.data["vote_budget_exhausted"] is False

    @pytest.mark.parametrize(
        ("key", "value"),
        [
            ("voteConcurrency", 0),
            ("voteConcurrency", handler_module.MAX_VOTE_CONCURRENCY + 1),
            ("voteBudgetSeconds", 0),
            ("voteBudgetSeconds", -5),
        ],
    )
    def test_out_of_range_settings_fail_before_any_call(self, key, value):
        rekognition = FakeRekognition()
        with pytest.raises(ValueError, match=key):
            _run([_cluster()], rekognition=rekognition, **{key: value})
        assert rekognition.calls == 0


class TestVoteIsBoundToTheClustersFace:
    """RecognizeCelebrities names everyone in the FRAME; a vote is about one FACE.

    Measured on test footage before this: four clusters voted for one public figure at 100
    with 10-11 datapoints each, and on one of them 29 of 30 matches had zero overlap with
    the cluster's own face. Another cluster — a different public figure, recognised on his
    own face every frame — tied with the figure beside him.
    """

    def test_a_celebrity_elsewhere_in_the_frame_is_not_a_vote(self):
        result, client, rekognition = _run(
            [_cluster(frames=NAME_VOTE_MIN_DATAPOINTS)],
            celebrities=[_celebrity("Jane Doe", 100.0, box=ELSEWHERE_BOX)],
        )
        assert rekognition.calls == NAME_VOTE_MIN_DATAPOINTS
        assert result.data["named_count"] == 0
        payload = _appearance_rows(client)[0]["payload"]
        assert payload["nameSource"] == "none"
        assert "celebrityVote" not in payload

    def test_the_celebrity_on_the_clusters_face_wins_over_a_bystander(self):
        """The tie observed live: the cluster's own face every frame, a more prominent
        figure beside it."""
        _result, client, _rek = _run(
            [_cluster(frames=NAME_VOTE_MIN_DATAPOINTS)],
            celebrities=[
                _celebrity("Bystander Famous", 100.0, box=ELSEWHERE_BOX),
                _celebrity("Jane Doe", 99.0),
            ],
        )
        vote = _appearance_rows(client)[0]["payload"]["celebrityVote"]
        assert vote["name"] == "Jane Doe"
        # Every frame is a datapoint for the face, and only for the face.
        assert vote["datapoints"] == NAME_VOTE_MIN_DATAPOINTS

    def test_a_frame_counts_at_most_one_match(self):
        """Two recognitions overlapping the face are one person seen twice, not two
        datapoints: the best-overlapping one is the vote."""
        near = {"Left": 0.41, "Top": 0.21, "Width": 0.1, "Height": 0.2}
        _result, client, _rek = _run(
            [_cluster(frames=1)],
            celebrities=[_celebrity("Jane Doe", 99.0), _celebrity("John Roe", 99.5, box=near)],
        )
        vote = _appearance_rows(client)[0]["payload"]["celebrityVote"]
        assert vote["name"] == "Jane Doe"
        assert vote["datapoints"] == 1

    def test_an_overlap_below_the_bar_is_not_a_vote(self):
        grazing = {"Left": 0.48, "Top": 0.35, "Width": 0.1, "Height": 0.2}
        result, _client, _rek = _run(
            [_cluster(frames=1)], celebrities=[_celebrity("Jane Doe", 100.0, box=grazing)]
        )
        assert result.data["named_count"] == 0

    def test_a_frame_without_a_face_box_is_not_asked(self):
        """Its matches could not be bound to the cluster, so the call would be pure cost."""
        cluster = _cluster(frames=3)
        cluster["best_frames"][0]["box"] = {}
        cluster["best_frames"][1].pop("box")
        result, _client, rekognition = _run([cluster], celebrities=[_celebrity("Jane Doe", 100.0)])
        assert rekognition.calls == 1
        assert result.data["named_count"] == 1


def _cluster_with_intervals(
    cluster_id: str = "cl-0000",
    *,
    intervals: list[list[int]],
    frames: int = 1,
    tracks: int = 3,
) -> dict:
    """A cluster as `face-cluster` 1.1.0 writes it: a span AND the real presence.

    The span is deliberately wider than the union of the intervals, because that is the
    whole situation this version exists for.
    """
    cluster = _cluster(cluster_id, tracks=tracks, frames=frames)
    cluster["frame_start"] = intervals[0][0]
    cluster["frame_end"] = intervals[-1][1]
    cluster["frame_intervals"] = [list(pair) for pair in intervals]
    return cluster


class TestPresenceIntervals:
    """`presenceIntervals` on the lane row — WHEN the person is on screen.

    `timeRange` is the cluster's BOUNDING span and always has been. On a 719 s
    programme one cluster declared 349 s for 22 s of actual footage (6.3%), and
    correlating three named actors to ten scenes by span gave 21 scene-person links
    against 13 by real presence: 8 of 21 false. These tests pin that the field is
    carried when it exists, is OMITTED rather than invented when it does not, and that
    `timeRange` itself is untouched so existing readers keep working.
    """

    def test_the_intervals_reach_the_lane_in_seconds(self):
        _result, client, _rek = _run(
            [_cluster_with_intervals(intervals=[[0, 1], [10, 11]])], frameIntervalSec=2
        )
        payload = _appearance_rows(client)[0]["payload"]
        # Half-open on the end, as `timeRange` is: frames 0..1 at 2 s/frame is 0 → 4 s.
        assert payload["presenceIntervals"] == [[0.0, 4.0], [20.0, 24.0]]

    def test_the_span_still_overstates_and_the_row_shows_both(self):
        """The two numbers must be readable side by side: that is how a consumer can
        tell it is now getting the narrower claim."""
        _result, client, _rek = _run(
            [_cluster_with_intervals(intervals=[[0, 0], [100, 100]])],
            frameIntervalSec=1,
        )
        row = _appearance_rows(client)[0]
        assert row["timeRange"]["duration"]["value"] == 101.0
        covered = sum(end - start for start, end in row["payload"]["presenceIntervals"])
        assert covered == 2.0

    def test_a_one_frame_presence_is_one_interval_long_not_zero(self):
        """Half-open on the end. A closed-end conversion would emit `[5.0, 5.0]`, a
        zero-length interval that every duration sum would silently drop."""
        _result, client, _rek = _run(
            [_cluster_with_intervals(intervals=[[5, 5]])], frameIntervalSec=1
        )
        assert _appearance_rows(client)[0]["payload"]["presenceIntervals"] == [[5.0, 6.0]]

    def test_an_upstream_without_intervals_omits_the_key_rather_than_faking_it(self):
        """The load-bearing negative. A `face-cluster` older than 1.1.0 writes no
        `frame_intervals`, and synthesising one interval equal to the span would make an
        absent measurement look like a taken one — exactly the failure this field exists
        to end. An absent key is legible as "this run cannot tell you"."""
        _result, client, _rek = _run([_cluster()])
        payload = _appearance_rows(client)[0]["payload"]
        assert "presenceIntervals" not in payload
        # And the row is otherwise unchanged, so the older pairing still works.
        assert payload["clusterId"] == "cl-0000"
        assert payload["nameSource"] == "none"

    def test_an_empty_interval_list_also_omits_the_key(self):
        """`frame_intervals: []` means the upstream computed presence and found none.
        `presenceIntervals: []` would be the honest encoding, but it reads as "measured
        zero" to a consumer that only checks for the key's presence, and a cluster with
        no presence has no business on a presence lane. Treated as absent."""
        cluster = _cluster()
        cluster["frame_intervals"] = []
        _result, client, _rek = _run([cluster])
        assert "presenceIntervals" not in _appearance_rows(client)[0]["payload"]

    def test_a_malformed_interval_is_skipped_not_fatal(self):
        """The upstream artifact is data, not a contract this node can enforce. One bad
        row must not lose the appearance lane for the whole asset."""
        cluster = _cluster_with_intervals(intervals=[[1, 2]])
        cluster["frame_intervals"] = [[1, 2], "nonsense", [5], [7, 8]]
        _result, client, _rek = _run([cluster], frameIntervalSec=1)
        assert _appearance_rows(client)[0]["payload"]["presenceIntervals"] == [
            [1.0, 3.0],
            [7.0, 9.0],
        ]

    def test_the_time_range_is_unchanged_by_the_new_field(self):
        """Additive means additive: the same cluster must produce the same `timeRange`
        with and without `frame_intervals`."""
        _bare, bare_client, _r1 = _run([_cluster()], frameIntervalSec=2)
        _rich, rich_client, _r2 = _run(
            [_cluster_with_intervals(intervals=[[1, 12]])], frameIntervalSec=2
        )
        assert (
            _appearance_rows(bare_client)[0]["timeRange"]
            == _appearance_rows(rich_client)[0]["timeRange"]
        )


class TestNamedClustersInline:
    """`named_clusters` on the output — what `collect-entities` can actually read.

    `collect-entities` is the sanctioned find-or-create node and it reads a list from
    its INPUT; it cannot open an artifact. So the handful of clusters a vote decided
    ride on the output, and the artifact stays the record of all of them.
    """

    def test_a_decided_cluster_appears_with_its_provider_id(self):
        """`celebrity_id` is the point of the list: Rekognition's id is a GLOBAL handle,
        so a package can declare `externalIdTemplate: "{celebrity_id}"` without the
        asset id and converge on ONE Person per public figure across the library."""
        result, _client, _rek = _run(
            [_cluster(frames=1)],
            celebrities=[
                {
                    "Name": "Jane Doe",
                    "MatchConfidence": NAME_VOTE_INSTANT_SCORE,
                    "Id": "1JANE",
                }
            ],
        )
        assert result.data["named_cluster_count"] == 1
        row = result.data["named_clusters"][0]
        assert row["celebrity_id"] == "1JANE"
        assert row["name"] == "Jane Doe"
        assert row["cluster_id"] == "cl-0000"

    def test_an_unnamed_cluster_is_absent_not_present_with_a_null_name(self):
        """The one that matters. `collect-entities` mints an entity for every row it is
        given, and a recurring UNIDENTIFIED face must not become a Person until
        something identifies it."""
        result, client, _rek = _run([_cluster()], celebrityNaming=False)
        assert result.data["named_clusters"] == []
        assert result.data["named_cluster_count"] == 0
        # The cluster is still on the lane — it is an appearance, just a nameless one.
        assert len(_appearance_rows(client)) == 1

    def test_only_the_decided_clusters_of_a_mixed_run_are_listed(self):
        """Two clusters, one recognisable. The vote is per cluster and the list must be
        too, or one named face drags an anonymous one into the entity graph with it.

        Separated by GEOMETRY rather than by call order: the one celebrity the provider
        returns sits on cl-0000's face box and nowhere near cl-0001's, so the outcome
        does not depend on which cluster the worker pool reaches first.
        """
        anonymous = _cluster("cl-0001", frames=1)
        for frame in anonymous["best_frames"]:
            frame["box"] = dict(ELSEWHERE_BOX)
        result, _client, _rek = _run(
            [_cluster("cl-0000", frames=1), anonymous],
            celebrities=[_celebrity("Jane Doe", NAME_VOTE_INSTANT_SCORE, Id="1JANE")],
        )
        assert result.data["cluster_count"] == 2
        assert [row["cluster_id"] for row in result.data["named_clusters"]] == ["cl-0000"]

    def test_the_count_equals_named_count_so_the_list_is_demonstrably_complete(self):
        """Both count the clusters a vote decided. Reporting the length next to the list
        is what lets a reader tell a complete list from a truncated one."""
        result, _client, _rek = _run(
            [_cluster(frames=1)],
            celebrities=[{"Name": "Jane Doe", "MatchConfidence": NAME_VOTE_INSTANT_SCORE}],
        )
        assert result.data["named_cluster_count"] == result.data["named_count"] == 1

    def test_named_count_is_still_an_integer(self):
        """A regression guard with a history: the inline list was first assigned to the
        same local that holds this count, which silently turned a declared number into
        a list for every consumer reading `named_count`."""
        result, _client, _rek = _run(
            [_cluster(frames=1)],
            celebrities=[{"Name": "Jane Doe", "MatchConfidence": NAME_VOTE_INSTANT_SCORE}],
        )
        assert isinstance(result.data["named_count"], int)
        assert isinstance(result.data["named_cluster_count"], int)

    def test_each_row_carries_the_real_presence_not_the_span(self):
        """This is what a correlation step uses to decide which scenes the person is in,
        without re-opening the appearance artifact."""
        result, _client, _rek = _run(
            [_cluster_with_intervals(intervals=[[0, 1], [10, 11]], frames=1)],
            frameIntervalSec=2,
            celebrities=[
                {
                    "Name": "Jane Doe",
                    "MatchConfidence": NAME_VOTE_INSTANT_SCORE,
                    "Id": "1JANE",
                }
            ],
        )
        row = result.data["named_clusters"][0]
        assert row["intervals"] == [[0.0, 4.0], [20.0, 24.0]]

    def test_an_id_less_vote_still_lists_the_cluster_with_an_empty_id(self):
        """A vote with no provider id cannot mint a library-wide Person, but dropping the
        row would lose a name the run DID establish. The empty id is what a package's
        `externalIdTemplate` can detect and refuse, rather than minting on a name."""
        result, _client, _rek = _run(
            [_cluster(frames=1)],
            celebrities=[{"Name": "Jane Doe", "MatchConfidence": NAME_VOTE_INSTANT_SCORE}],
        )
        row = result.data["named_clusters"][0]
        assert row["celebrity_id"] == ""
        assert row["name"] == "Jane Doe"

    def test_zero_clusters_is_an_empty_list(self):
        result, _client, _rek = _run([])
        assert result.data["named_clusters"] == []
        assert result.data["named_cluster_count"] == 0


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
    """A PARTIAL `output_schema` is worse than none, and 1.2.0 nearly shipped one.

    G15 treats a declaration as EXHAUSTIVE. Declaring only the four new 1.2.0 paths
    turned every pre-existing reference — `{{nodes.face_name.output.appearances}}` and
    `.appearances.uri`, read by four shipped pipelines — into a gate finding, because the
    node went from "unchecked" to "checked against an incomplete contract". So the whole
    return is declared, and this test is what stops the two drifting apart again.
    """

    def test_a_named_run_emits_exactly_what_is_declared(self):
        """Without `tracksArtifact` the on-screen check does not run, so its two row
        fields are absent by design (1.4.0) — excused here, and pinned PRESENT by
        `TestOnScreenCheck.test_a_checked_run_emits_exactly_what_is_declared`."""
        result, _client, _rek = _run(
            [_cluster_with_intervals(intervals=[[1, 2], [8, 9]], frames=1)],
            celebrities=[_celebrity("Jane Doe", NAME_VOTE_INSTANT_SCORE, Id="1JANE")],
        )
        assert_output_matches_manifest(
            result.data,
            _MANIFEST,
            label="named",
            absent_ok=[
                "named_clusters[].intervals_excluding_screens",
                "named_clusters[].screen_track_ids",
            ],
        )

    def test_a_run_that_named_nobody_emits_the_same_shape(self):
        """`named_clusters` is empty here, so its row paths cannot be present. They are
        excused EXPLICITLY rather than dropped from the declaration: a reader of the
        manifest still needs to know what a row carries when there is one."""
        result, _client, _rek = _run([_cluster()], celebrityNaming=False)
        assert result.data["named_clusters"] == []
        assert_output_matches_manifest(
            result.data,
            _MANIFEST,
            label="unnamed",
            absent_ok=[
                "named_clusters[].cluster_id",
                "named_clusters[].celebrity_id",
                "named_clusters[].name",
                "named_clusters[].confidence",
                "named_clusters[].datapoints",
                "named_clusters[].screen_time_ms",
                "named_clusters[].recurring",
                "named_clusters[].intervals",
                "named_clusters[].wikidata_qid",
                "named_clusters[].intervals_excluding_screens",
                "named_clusters[].screen_track_ids",
            ],
        )


# ---------------------------------------------------------------------------
# 1.3.0 — the provider's Wikidata item, carried off `Urls`
# ---------------------------------------------------------------------------

WIKIDATA_URLS = ["www.wikidata.org/wiki/Q942745", "www.imdb.com/name/nm0453273"]


class TestTheWikidataQid:
    """Why this field exists, stated as the defect it closes.

    `resolve-person-portrait` resolves a Person against Wikidata BY NAME, through three
    gates: human, name accountability, uniqueness. If two humans share the name it
    refuses with `ambiguous` rather than publish the more famous one on someone's
    profile. Measured on the reference programme: Rhys Sutton came back `ambiguous` and
    got no portrait, while Elara Lenoir — a rarer name — resolved to Q271482 and got
    one. A stated `wikidata:Q…` external id short-circuits all three gates, and
    Rekognition has been returning the QID on every recognised face all along.
    """

    def test_the_qid_is_extracted_from_the_providers_urls(self) -> None:
        assert handler_module._wikidata_qid(WIKIDATA_URLS) == "Q942745"

    def test_a_record_with_only_wikidata_still_resolves(self) -> None:
        """Rhys Sutton's real record, which is the case this version exists for."""
        assert handler_module._wikidata_qid(["www.wikidata.org/wiki/Q2139900"]) == "Q2139900"

    def test_no_wikidata_link_is_an_empty_string_not_a_guess(self) -> None:
        """An IMDb id is NOT converted: reaching a QID from one needs a P345 lookup that
        does not exist here, and inventing a QID would point the portrait node at the
        wrong item — the exact failure a stated identity is meant to prevent."""
        assert handler_module._wikidata_qid(["www.imdb.com/name/nm0453273"]) == ""
        assert handler_module._wikidata_qid([]) == ""
        assert handler_module._wikidata_qid(None) == ""
        assert handler_module._wikidata_qid("www.wikidata.org/wiki/Q1") == ""

    def test_a_wikidata_page_that_is_not_an_ITEM_is_refused(self) -> None:
        """`Property:P18` and `Lexeme:L1` live on the same host. Writing one as a stated
        identity would point the portrait node at something that is not a person."""
        assert handler_module._wikidata_qid(["www.wikidata.org/wiki/Property:P18"]) == ""
        assert handler_module._wikidata_qid(["www.wikidata.org/wiki/Lexeme:L1"]) == ""
        assert handler_module._wikidata_qid(["www.wikidata.org/wiki/Qsomething"]) == ""

    def test_a_scheme_and_trailing_path_are_tolerated(self) -> None:
        """Rekognition returns a bare host-and-path with no scheme, but a record that
        grows one later must not silently stop resolving."""
        assert handler_module._wikidata_qid(["https://www.wikidata.org/wiki/Q942745"]) == "Q942745"
        assert handler_module._wikidata_qid(["www.wikidata.org/wiki/Q942745/"]) == "Q942745"
        assert (
            handler_module._wikidata_qid(["www.wikidata.org/wiki/Q942745?uselang=en"]) == "Q942745"
        )

    def test_the_qid_reaches_the_named_cluster_row(self) -> None:
        result, _client, _rek = _run(
            [_cluster(frames=1)],
            celebrities=[
                {
                    "Name": "Jane Doe",
                    "MatchConfidence": NAME_VOTE_INSTANT_SCORE,
                    "Id": "1JANE",
                    "Urls": WIKIDATA_URLS,
                }
            ],
        )
        assert result.data["named_clusters"][0]["wikidata_qid"] == "Q942745"

    def test_the_row_carries_the_key_EMPTY_rather_than_omitting_it(self) -> None:
        """One shape for the row. A template binding it to an external id reads the empty
        string as "write none"; a missing key would make that a path resolution failure
        instead, which reads as a wiring fault."""
        result, _client, _rek = _run(
            [_cluster(frames=1)],
            celebrities=[
                {"Name": "Jane Doe", "MatchConfidence": NAME_VOTE_INSTANT_SCORE, "Id": "1JANE"}
            ],
        )
        row = result.data["named_clusters"][0]
        assert "wikidata_qid" in row
        assert row["wikidata_qid"] == ""

    def test_the_lane_row_carries_it_conditionally(self) -> None:
        """Same shape rule as 1.1.0's `celebrityId`: present when known, absent otherwise,
        so a 1.2.0 consumer sees a byte-identical payload when it is not."""
        _result, client, _rek = _run(
            [_cluster(frames=1)],
            celebrities=[
                {
                    "Name": "Jane Doe",
                    "MatchConfidence": NAME_VOTE_INSTANT_SCORE,
                    "Id": "1JANE",
                    "Urls": WIKIDATA_URLS,
                }
            ],
        )
        vote = _appearance_rows(client)[0]["payload"]["celebrityVote"]
        assert vote["wikidataQid"] == "Q942745"

    def test_a_vote_without_urls_keeps_the_exact_one_two_payload(self) -> None:
        _result, client, _rek = _run(
            [_cluster(frames=1)],
            celebrities=[
                {"Name": "Jane Doe", "MatchConfidence": NAME_VOTE_INSTANT_SCORE, "Id": "1JANE"}
            ],
        )
        vote = _appearance_rows(client)[0]["payload"]["celebrityVote"]
        assert "wikidataQid" not in vote
        assert set(vote) == {"name", "score", "datapoints", "instant", "celebrityId"}

    def test_the_mapping_is_keyed_on_the_FIGURE_not_the_cluster(self) -> None:
        """Two clusters that turn out to be the same public figure must resolve to one
        QID. The mapping is `celebrity_id -> qid`, so a cluster is not an input to it."""
        result, _client, _rek = _run(
            [_cluster("cl-0000", frames=1), _cluster("cl-0001", frames=1)],
            celebrities=[
                {
                    "Name": "Jane Doe",
                    "MatchConfidence": NAME_VOTE_INSTANT_SCORE,
                    "Id": "1JANE",
                    "Urls": WIKIDATA_URLS,
                }
            ],
        )
        rows = result.data["named_clusters"]
        assert len(rows) == 2
        assert {r["wikidata_qid"] for r in rows} == {"Q942745"}

    def test_the_vote_is_still_given_a_three_tuple(self) -> None:
        """`celebrity_vote` lives in the SHARED layer and reads indices 0-2. This version
        collects the QID beside the vote rather than widening that contract, and this is
        the test that keeps it that way."""
        import inspect

        source = inspect.getsource(handler_module._vote_all)
        assert "row[:3] for row in result" in source

    def test_naming_still_works_when_the_provider_sends_no_urls_at_all(self) -> None:
        """The whole addition is additive: an older-shaped response must still name."""
        result, _client, _rek = _run(
            [_cluster(frames=1)],
            celebrities=[{"Name": "Jane Doe", "MatchConfidence": NAME_VOTE_INSTANT_SCORE}],
        )
        assert result.data["named_count"] == 1
        assert result.data["named_clusters"][0]["name"] == "Jane Doe"


class _SequencedRekognition(FakeRekognition):
    """Answers a different celebrity per call, from a fixed sequence.

    The base fake returns the same celebrity for every frame, which cannot express the
    defect 1.3.1 fixes: a cluster whose EARLY frames name one person and whose later
    frames name another. The calls run on a worker pool, so which frame gets which
    answer is not deterministic — but the vote is a tally over the whole set, and the
    SET is exactly the sequence, so every assertion below is on a deterministic value.
    """

    def __init__(self, answers: list[list[dict]]) -> None:
        super().__init__([])
        self.answers = answers
        self._index = 0

    def recognize_celebrities(self, **_kwargs: Any) -> dict:
        with self._lock:
            self.called.append("recognize_celebrities")
            self.calls += 1
            answer = self.answers[self._index] if self._index < len(self.answers) else []
            self._index += 1
        return {
            "CelebrityFaces": [
                celebrity
                if "Face" in celebrity
                else {**celebrity, "Face": {"BoundingBox": FACE_BOX}}
                for celebrity in answer
            ]
        }


class TestTheStrongestMatchDoesNotOutvoteTheMajority:
    """The real incident, at the unit that decides it (1.3.1).

    `face-cluster` 1.1.1 cut the over-merge from 1410 tracks to 556 but left ~12.6% of
    that cluster foreign. The naming then went wrong for a reason of its own: the
    instant tier takes the single HIGHEST-scoring match and ignores how many votes any
    other name received, and `voteFrames` equalled `voteMinDatapoints` so the plurality
    tier could not be reached to contradict it.

    Measured on the real cluster: of its first 10 frames, 3 matched Juan Gabriel Pareja
    (97.48, 94.91, 91.33) and 7 matched nobody, so a 556-track cluster of Billy Bob
    Thornton took Pareja's name. Of 40 frames, 28 counted: 25 Thornton against 3
    Pareja.
    """

    def test_a_confident_minority_loses_to_a_clear_majority(self):
        """The case widening the frame budget alone would NOT have fixed.

        Here the intruder also scores highest, so the instant tier would still crown it
        however many frames are asked. A majority of confident frames has to outrank one
        more-confident frame, or the only protection is luck about which face
        Rekognition happens to like best.
        """
        rekognition = _SequencedRekognition(
            [[_celebrity("Intruder", 99.9)]] * 3 + [[_celebrity("The Lead", 96.0)]] * 12
        )
        result, _client, _rek = _run([_cluster(frames=15)], rekognition=rekognition)
        assert result.data["named_clusters"][0]["name"] == "The Lead"

    def test_the_majority_still_wins_when_it_also_scores_highest(self):
        """The shipped incident's own shape, once enough frames are asked. Both tiers
        agree here, and the vote must not have become harder to satisfy."""
        rekognition = _SequencedRekognition(
            [[_celebrity("Intruder", 97.48)]] * 3 + [[_celebrity("The Lead", 99.98)]] * 12
        )
        result, _client, _rek = _run([_cluster(frames=15)], rekognition=rekognition)
        assert result.data["named_clusters"][0]["name"] == "The Lead"

    def test_a_tie_is_not_treated_as_a_majority(self):
        """A tie has no majority, and `celebrity_vote` declines on one — so calling a
        tie a majority would suppress the instant tier into a guaranteed no-decision,
        losing a name the shipped behaviour would have produced."""
        rekognition = _SequencedRekognition(
            [[_celebrity("Alpha", 99.9)]] * 6 + [[_celebrity("Beta", 96.0)]] * 6
        )
        result, _client, _rek = _run([_cluster(frames=12)], rekognition=rekognition)
        # Instant is NOT suppressed, so the strongest match still decides — the same
        # answer 1.3.0 would have given.
        assert result.data["named_clusters"][0]["name"] == "Alpha"

    def test_one_confident_frame_still_names_a_short_cluster(self):
        """The instant tier's reason for existing, which must survive all of this: a
        plainly recognisable public figure on content too short to vote on."""
        result, _client, _rek = _run(
            [_cluster(frames=1)],
            celebrities=[_celebrity("Jane Doe", 99.4)],
        )
        assert result.data["named_clusters"][0]["name"] == "Jane Doe"


class TestThinCoverageDoesNotName:
    """The structural guard behind the frame count (1.3.1).

    `voteFrames` is a calibration; this is the rule that holds when the calibration
    does not. A cluster most of whose frames resolve to no public figure has not been
    identified — the few that did are evidence about whichever faces were recognisable,
    not about this cluster. The real misnaming sat at 3 counted of 10 asked = 30%.
    """

    def test_a_thinly_covered_cluster_is_left_unnamed(self):
        rekognition = _SequencedRekognition([[_celebrity("Intruder", 99.9)]] * 3 + [[]] * 9)
        result, client, _rek = _run([_cluster(frames=12)], rekognition=rekognition)
        assert result.data["named_count"] == 0
        assert _appearance_rows(client)[0]["payload"]["nameSource"] == "none"

    def test_good_coverage_still_names(self):
        """The floor must not be a blanket refusal: the same cluster, same intruder
        score, with most frames agreeing, is named."""
        rekognition = _SequencedRekognition([[_celebrity("The Lead", 99.9)]] * 9 + [[]] * 3)
        result, _client, _rek = _run([_cluster(frames=12)], rekognition=rekognition)
        assert result.data["named_clusters"][0]["name"] == "The Lead"

    def test_the_floor_does_not_apply_to_very_few_frames(self):
        """A ratio over one or two frames is noise. A cluster with 3 usable frames, one
        of which names somebody confidently, is still named — otherwise the guard would
        silently delete the instant tier for all short content."""
        assert VOTE_COVERAGE_MIN_FRAMES > 3
        rekognition = _SequencedRekognition([[_celebrity("Jane Doe", 99.4)]] + [[]] * 2)
        result, _client, _rek = _run([_cluster(frames=3)], rekognition=rekognition)
        assert result.data["named_clusters"][0]["name"] == "Jane Doe"

    def test_the_coverage_floor_is_a_real_fraction(self):
        assert 0.0 < VOTE_INSTANT_MIN_COVERAGE < 1.0

    def test_a_failed_call_does_not_count_against_coverage(self):
        """A call that raised is not evidence that the frame holds no public figure; it
        is a lost datapoint. Counting it would let provider flakiness suppress naming."""
        mod = handler_module
        rules = {"min_datapoints": 10, "min_score": 90.0, "instant_score": 95.0}
        # 3 counted of 4 that actually ran is good coverage, even though 12 were planned.
        unchanged = mod._vote_rules_for(
            rules,
            asked=4,
            counted=3,
            counted_matches=[("A", 99.0, ""), ("A", 98.0, ""), ("A", 97.0, "")],
            cluster_id="cl-0000",
            log=MagicMock(),
        )
        assert unchanged["instant_score"] == 95.0


def _frames_cluster(cluster_id: str = "cl-0074", *, frames: int) -> dict:
    """A cluster whose best frames are numerous enough for a sample to differ from a prefix."""
    return {
        "cluster_id": cluster_id,
        "track_ids": [f"t{index}" for index in range(frames)],
        "track_count": frames,
        "total_screen_time_ms": frames * 1000,
        "frame_start": 1,
        "frame_end": frames,
        "recurring": True,
        "best_frames": [
            {
                "frame_index": index,
                "box": dict(FACE_BOX),
                "quality_rank": 1,
                "track_id": f"t{index - 1}",
            }
            for index in range(1, frames + 1)
        ],
    }


class _RekognitionByBody:
    """Answers per FRAME, keyed on the object bytes the handler reads.

    ``_recognize_frame`` passes ``Image={"Bytes": body}``, so the body is the only
    thing distinguishing one frame's call from another's — which is what lets a test
    say "this half of the cluster is one actor and that half is another".
    """

    def __init__(self, by_body: dict[bytes, str], *, score: float) -> None:
        self.by_body = by_body
        self.score = score
        self.calls = 0
        self.asked: list[str] = []
        self._lock = threading.Lock()

    def recognize_celebrities(self, *, Image: dict, **_kw: Any) -> dict:  # noqa: N803
        body = Image["Bytes"]
        name = self.by_body.get(body)
        with self._lock:
            self.calls += 1
            if name:
                self.asked.append(name)
        if not name:
            return {"CelebrityFaces": []}
        return {"CelebrityFaces": [_celebrity(name, self.score)]}


def _run_by_body(
    cluster: dict,
    body_for: Any,
    *,
    frame_keys: int,
    score: float = 94.0,
    **config: Any,
):
    """Run the handler with one distinguishable object per frame.

    ``score`` sits between ``NAME_VOTE_MIN_SCORE`` (90) and
    ``NAME_VOTE_INSTANT_SCORE`` (95) by default, so every match counts as a vote and
    none triggers the instant tier — the plurality tier decides, which is the tier a
    sampling question is about.
    """
    client = FakeS3Client()
    frames = [{"frame_index": index, "key": f"f{index}.jpg"} for index in range(1, frame_keys + 1)]
    bodies: dict[bytes, str] = {}
    for frame in frames:
        name = body_for(frame["frame_index"])
        body = f"jpeg-{frame['frame_index']}".encode()
        client.objects[frame["key"]] = body
        if name:
            bodies[body] = name
    clusters_ref = _write_artifact(client, "cluster", [cluster])
    frames_ref = _write_artifact(client, "frames", frames)
    merged: dict[str, Any] = {
        "assetId": "asset-1",
        "clustersArtifact": clusters_ref,
        "framesArtifact": frames_ref,
    }
    merged.update(config)
    rekognition = _RekognitionByBody(bodies, score=score)
    ctx = FakeNodeContext(
        config=merged,
        s3=FakeS3Helpers(client=client),
        logger=MagicMock(),
        rekognition=rekognition,
    )
    return handler.__wrapped__(ctx, FakeNodeInput()), client, rekognition


class TestTheVoteSamplesTheClusterNotItsOpening:
    """``best_frames`` runs in track order, which is chronological, so a PREFIX of it
    samples a cluster's opening seconds rather than the cluster.

    1.3.1 found this bias — its notes say "those 10 frames are the cluster's 10
    LOWEST-ID member tracks" — and answered it by asking more frames, 10 to 24. A
    longer prefix is still a prefix: it sufficed where the majority was overwhelming
    (cl-0002, 91%) and not where it was merely clear (cl-0074, 76%), which named a
    cluster of Marta Bellamy after Maisie Pryor and left an actor with 98 s of screen
    time unnamed for a whole programme.
    """

    def test_a_list_within_the_limit_is_returned_whole(self):
        """Nothing is dropped from a small cluster to make a sample of it."""
        items = [1, 2, 3]
        assert handler_module._spread(items, 24) == items

    def test_both_ends_of_the_list_are_asked_about(self):
        """The defect in one assertion: a prefix can never see the cluster's tail.

        Pinned on cl-0074's real shape — 281 best frames sampled at 24. A plain
        ``total / limit`` stride stops at index 269 and never reads the last 11
        frames; the closing tracks of a cluster identify it as well as its opening.
        """
        picked = handler_module._spread(list(range(281)), 24)
        assert len(picked) == 24
        assert picked[0] == 0
        assert picked[-1] == 280

    def test_the_sample_is_evenly_spaced(self):
        picked = handler_module._spread(list(range(100)), 10)
        assert picked == [0, 11, 22, 33, 44, 55, 66, 77, 88, 99]

    def test_a_single_frame_sample_takes_the_best_ranked_one(self):
        """With one call to spend there is no span to cover, so quality order wins."""
        assert handler_module._spread([7, 8, 9], 1) == [7]

    def test_no_frame_is_asked_about_twice(self):
        """``int()`` truncation repeats an index when the stride approaches 1, and a
        repeated frame would pay for one call and count two datapoints for it."""
        picked = handler_module._spread(list(range(25)), 24)
        assert len(picked) == len(set(picked))

    def test_a_zero_limit_asks_nothing(self):
        assert handler_module._spread([1, 2, 3], 0) == []

    def test_the_majority_of_the_cluster_names_it_not_the_majority_of_its_opening(self):
        """The cl-0074 regression, in the measured proportions.

        200 frames: the first 40 are one actor and the remaining 160 the other, so the
        cluster is 80% the second — close to cl-0074's real 81 tracks against 25. A
        prefix of 20 frames sees only the first actor and names the cluster after her.
        """
        cluster = _frames_cluster(frames=200)
        result, _client, rekognition = _run_by_body(
            cluster,
            lambda index: "Maisie Pryor" if index <= 40 else "Marta Bellamy",
            frame_keys=200,
            voteFrames=20,
        )
        named = {row["cluster_id"]: row["name"] for row in result.data["named_clusters"]}
        assert named == {"cl-0074": "Marta Bellamy"}
        # The sample saw both, and the majority of what it saw is the majority of the
        # cluster — a prefix would have been 20 of the first actor and none of the second.
        assert rekognition.asked.count("Maisie Pryor") > 0
        assert rekognition.asked.count("Marta Bellamy") > rekognition.asked.count("Maisie Pryor")

    def test_an_overwhelming_majority_is_still_named_correctly(self):
        """The case a prefix happened to get right (cl-0002, 91% one actor) must not
        regress: spreading the sample is not supposed to trade one error for another."""
        cluster = _frames_cluster("cl-0002", frames=200)
        result, _client, _rekognition = _run_by_body(
            cluster,
            lambda index: "Juan Gabriel Pareja" if index <= 18 else "Billy Bob Thornton",
            frame_keys=200,
            voteFrames=20,
        )
        named = {row["cluster_id"]: row["name"] for row in result.data["named_clusters"]}
        assert named == {"cl-0002": "Billy Bob Thornton"}

    def test_unusable_frames_cost_a_worse_sample_not_a_smaller_one(self):
        """Filtering must precede sampling.

        Slicing first and filtering after lets a cluster whose OPENING frames are
        unusable be asked about fewer frames than the budget allows, which is the same
        thin-evidence position the coverage guard exists to refuse. Here the first 50
        frames resolve to no key at all; the cluster must still be asked its full
        ``voteFrames``.
        """
        cluster = _frames_cluster(frames=200)
        # Only frames 51..200 exist in the frames artifact, so 1..50 have no key.
        client = FakeS3Client()
        frames = [{"frame_index": index, "key": f"f{index}.jpg"} for index in range(51, 201)]
        for frame in frames:
            client.objects[frame["key"]] = f"jpeg-{frame['frame_index']}".encode()
        clusters_ref = _write_artifact(client, "cluster", [cluster])
        frames_ref = _write_artifact(client, "frames", frames)
        rekognition = FakeRekognition([_celebrity("Marta Bellamy", 94.0)])
        ctx = FakeNodeContext(
            config={
                "assetId": "asset-1",
                "clustersArtifact": clusters_ref,
                "framesArtifact": frames_ref,
                "voteFrames": 20,
            },
            s3=FakeS3Helpers(client=client),
            logger=MagicMock(),
            rekognition=rekognition,
        )
        handler.__wrapped__(ctx, FakeNodeInput())
        assert rekognition.calls == 20

    def test_the_frame_budget_is_unchanged_by_spreading(self):
        """`voteFrames` stays a budget decision: the same number of calls, drawn
        differently. 1.3.1 priced 24 against the 180 s budget and that pricing holds."""
        cluster = _frames_cluster(frames=200)
        _result, _client, rekognition = _run_by_body(
            cluster,
            lambda _index: "Marta Bellamy",
            frame_keys=200,
            voteFrames=DEFAULT_VOTE_FRAMES,
        )
        assert rekognition.calls == DEFAULT_VOTE_FRAMES


def _run_with_timestamps(
    clusters: list[dict],
    frame_times: dict[int, int],
    *,
    celebrities: list[dict] | None = None,
    **config: Any,
):
    """Run the handler with a frames artifact that carries ``timestamp_ms`` (1.3.3).

    The default ``_run`` helper writes frames with no timestamp, which exercises the
    fallback — so every pre-1.3.3 test keeps passing unchanged, and none of them covers
    the path that matters. This one pins the mapping explicitly.
    """
    client = FakeS3Client()
    frames = [
        {"frame_index": index, "key": f"f{index}.jpg", "timestamp_ms": stamp}
        for index, stamp in sorted(frame_times.items())
    ]
    for frame in frames:
        client.objects[frame["key"]] = b"jpeg"
    clusters_ref = _write_artifact(client, "cluster", clusters)
    frames_ref = _write_artifact(client, "frames", frames)
    merged: dict[str, Any] = {
        "assetId": "asset-1",
        "clustersArtifact": clusters_ref,
        "framesArtifact": frames_ref,
    }
    merged.update(config)
    rekognition = FakeRekognition(celebrities)
    ctx = FakeNodeContext(
        config=merged,
        s3=FakeS3Helpers(client=client),
        logger=MagicMock(),
        rekognition=rekognition,
    )
    return handler.__wrapped__(ctx, FakeNodeInput()), client, rekognition


class TestAFrameIndexIsNotASecond:
    """The frame index is a NUMBERING, and multiplying it by the sampling interval was
    wrong by up to 80 seconds.

    The extractor numbers frames per 300 s window and the numbering JUMPS at each
    window boundary. Measured on a 55-minute asset: 3280 extracted frames occupy
    indices 1..3360 with ten 8-wide gaps, so ``index x 1 s`` ran progressively late —
    aligned at index 300, 8 s late at 309, 40 s late at 1795, 80 s late at 3360.

    The shot branch indexes POSITIONALLY over the sorted listing, so the scene timeline
    was right and only the face timeline slid. The symptom therefore did not look like a
    clock problem at all: it looked like bad identity, because a face landed in whichever
    scene sat 40 seconds later. Opening scenes were correct and closing ones put the
    wrong actors in the wrong rooms — three actors from a boat scene at 00:25 were
    reported in an office at 29:55.

    Scored against a reference extraction of the same asset, correcting it moved
    per-scene cast precision from 54.2% to 90.9% and recall from 79.3% to 97.6%.
    """

    def test_a_frame_is_located_by_its_timestamp(self):
        times = {1: 0.0, 309: 300.0}
        assert handler_module._frame_seconds(309, interval=1.0, times=times) == 300.0

    def test_without_a_timestamp_it_falls_back_to_the_index(self):
        """Documented, not silent: a frame the artifact did not time is placed
        approximately rather than dropped."""
        assert handler_module._frame_seconds(309, interval=1.0, times={}) == 309.0

    def test_the_interval_still_sets_the_end_of_a_span(self):
        """`interval` keeps its job — the last frame is on screen for one sampling
        interval — it just no longer LOCATES a frame."""
        cluster = _cluster_with_intervals(intervals=[[309, 309]])
        got = handler_module._presence_intervals(cluster, interval=2.0, times={309: 300.0})
        assert got == [[300.0, 302.0]]

    def test_the_measured_drift_does_not_reappear(self):
        """The regression, in the real numbers from the asset that exposed it."""
        times = {1: 0.0, 300: 299.0, 309: 300.0, 1795: 1754.0, 3360: 3279.0}
        for index, expected in times.items():
            assert handler_module._frame_seconds(index, interval=1.0, times=times) == expected
        # and the old arithmetic really was that far out
        assert 1795 * 1.0 - times[1795] == 41.0

    def test_presence_intervals_cross_a_numbering_gap_correctly(self):
        """A cluster spanning a window boundary: indices 298..309, real time 297..300.

        Under the old rule this read 298 → 310 s, putting the person twelve seconds
        later than they were and ten seconds longer than they stayed.
        """
        cluster = _cluster_with_intervals(intervals=[[298, 309]])
        times = {298: 297.0, 299: 298.0, 300: 299.0, 309: 300.0}
        assert handler_module._presence_intervals(cluster, interval=1.0, times=times) == [
            [297.0, 301.0]
        ]

    def test_the_lane_row_carries_real_times_end_to_end(self):
        cluster = _cluster_with_intervals(intervals=[[1, 2], [309, 310]])
        times = {1: 0, 2: 1000, 309: 300000, 310: 301000}
        _result, client, _rek = _run_with_timestamps([cluster], times)
        row = _appearance_rows(client)[0]
        assert row["payload"]["presenceIntervals"] == [[0.0, 2.0], [300.0, 302.0]]
        # The outer span too, which `assemble-scenes` also reads. Index 1 → 0 s and
        # index 310 → 301 s, so the span is 0 → 302 s; the old rule said 1 → 311 s.
        assert row["timeRange"]["start_time"]["value"] == 0.0
        assert row["timeRange"]["duration"]["value"] == 302.0

    def test_the_inline_named_clusters_carry_real_times(self):
        """`assemble-scenes` assigns people to scenes from THESE intervals, so a drift
        here is what actually misplaces a cast member."""
        cluster = _cluster_with_intervals(intervals=[[309, 310]], tracks=4)
        # The vote reads `best_frames`, so they must name frames the artifact HAS —
        # otherwise no frame is usable, no call is made and nothing is named.
        cluster["best_frames"] = [
            {
                "frame_index": index,
                "box": dict(FACE_BOX),
                "quality_rank": 1,
                "track_id": "t0",
            }
            for index in (309, 310)
        ]
        times = {309: 300000, 310: 301000}
        result, _client, _rek = _run_with_timestamps(
            [cluster], times, celebrities=[_celebrity("Jane Doe", 99.0)]
        )
        named = result.data["named_clusters"]
        assert named and named[0]["intervals"] == [[300.0, 302.0]]

    def test_times_are_read_even_when_celebrity_naming_is_off(self, monkeypatch):
        """The rows are written whether or not a name was voted — "unnamed clusters are
        still appearances" — so loading the artifact only on the naming path would leave
        them mis-timed exactly when naming is switched off."""
        monkeypatch.delenv("FACES_CELEBRITY_NAMING_ENABLED", raising=False)
        cluster = _cluster_with_intervals(intervals=[[309, 310]])
        times = {309: 300000, 310: 301000}
        _result, client, rekognition = _run_with_timestamps([cluster], times, celebrityNaming=False)
        assert rekognition.calls == 0
        payload = _appearance_rows(client)[0]["payload"]
        assert payload["presenceIntervals"] == [[300.0, 302.0]]

    def test_a_malformed_timestamp_does_not_become_a_time(self):
        """A negative or non-numeric stamp must not be trusted into the lane."""
        frames = [
            {"frame_index": 5, "key": "f5.jpg", "timestamp_ms": -1},
            {"frame_index": 6, "key": "f6.jpg", "timestamp_ms": "noon"},
        ]
        client = FakeS3Client()
        for frame in frames:
            client.objects[frame["key"]] = b"jpeg"
        ctx = FakeNodeContext(
            config={"assetId": "a"},
            s3=FakeS3Helpers(client=client),
            logger=MagicMock(),
            rekognition=FakeRekognition(),
        )
        _keys, times = handler_module._frame_index(ctx, _write_artifact(client, "frames", frames))
        assert times == {}


# ---------------------------------------------------------------------------
# 1.4.0 — a face on a screen is not a person in the room
# ---------------------------------------------------------------------------

#: A screen that fully contains FACE_BOX.
SCREEN_BOX = {"Left": 0.3, "Top": 0.1, "Width": 0.4, "Height": 0.5}
#: A screen covering only the face's left half — a person standing in front of a monitor.
HALF_SCREEN_BOX = {"Left": 0.3, "Top": 0.1, "Width": 0.15, "Height": 0.5}


def _screen(label: str = "Monitor", confidence: float = 84.0, box: dict | None = None) -> dict:
    return {
        "Name": label,
        "Confidence": max(confidence, 80.0),
        "Instances": [{"Confidence": confidence, "BoundingBox": box or SCREEN_BOX}],
    }


class ScreenRekognition(FakeRekognition):
    """Celebrity calls as before, plus ``detect_labels`` answered PER FRAME.

    Every frame's bytes name its index, so the fake can tell which frame a probe was
    made against; ``labels`` maps a frame index to the ``Labels`` it returns, and
    ``failing`` names frames whose probe raises.
    """

    def __init__(
        self,
        celebrities: list[dict] | None = None,
        *,
        labels: dict[int, list[dict]] | None = None,
        failing: set[int] | None = None,
        on_probe: Any = None,
    ) -> None:
        super().__init__(celebrities)
        self.labels = labels or {}
        self.failing = failing or set()
        self.on_probe = on_probe
        self.probed: list[int] = []
        self.requests: list[dict] = []

    def detect_labels(self, *, Image: dict, **kwargs: Any) -> dict:  # noqa: N803
        index = int(Image["Bytes"].decode().split("-")[1])
        with self._lock:
            self.called.append("detect_labels")
            self.probed.append(index)
            self.requests.append(kwargs)
            if self.on_probe is not None:
                self.on_probe()
        if index in self.failing:
            raise RuntimeError("ThrottlingException")
        return {"Labels": self.labels.get(index, [])}


def _track(
    track_id: str, start: int, end: int, *, best: int | None = None, box: Any = "face"
) -> dict:
    return {
        "track_id": track_id,
        "frame_start": start,
        "frame_end": end,
        "screen_time_ms": (end - start + 1) * 1000,
        "best_frames": [
            {
                "frame_index": best if best is not None else start,
                "box": dict(FACE_BOX) if box == "face" else box,
                "quality_rank": 1,
            }
        ],
    }


def _cluster_of(cluster_id: str, tracks: list[dict], *, votable: bool = True) -> dict:
    """A cluster exactly as `face-cluster` writes one from these tracks."""
    return {
        "cluster_id": cluster_id,
        "track_ids": [track["track_id"] for track in tracks],
        "track_count": len(tracks),
        "total_screen_time_ms": sum(track["screen_time_ms"] for track in tracks),
        "frame_start": min(track["frame_start"] for track in tracks),
        "frame_end": max(track["frame_end"] for track in tracks),
        "recurring": len(tracks) >= 3,
        "frame_intervals": handler_module._merge_frame_ranges(tracks),
        "best_frames": [
            {
                **track["best_frames"][0],
                "box": dict(FACE_BOX) if votable else None,
                "track_id": track["track_id"],
            }
            for track in tracks
        ],
    }


#: Three tracks of one actor; t1 is the one a test may put on a screen.
ROOM_TRACKS = [_track("t0", 1, 3, best=2), _track("t1", 5, 6), _track("t2", 8, 9)]


def _run_screen(
    clusters: list[dict],
    tracks: list[dict] | None,
    *,
    labels: dict[int, list[dict]] | None = None,
    rekognition: ScreenRekognition | None = None,
    **config: Any,
):
    client = FakeS3Client()
    frames = [{"frame_index": index, "key": f"f{index}.jpg"} for index in range(1, 20)]
    for frame in frames:
        client.objects[frame["key"]] = f"frame-{frame['frame_index']}".encode()
    merged: dict[str, Any] = {
        "assetId": "asset-1",
        "clustersArtifact": _write_artifact(client, "cluster", clusters),
        "framesArtifact": _write_artifact(client, "frames", frames),
    }
    if tracks is not None:
        merged["tracksArtifact"] = _write_artifact(client, "track", tracks)
    merged.update(config)
    rekognition = rekognition or ScreenRekognition(
        [_celebrity("Jane Doe", 99.0, Id="1JANE")], labels=labels
    )
    log = MagicMock()
    ctx = FakeNodeContext(
        config=merged,
        s3=FakeS3Helpers(client=client),
        logger=log,
        rekognition=rekognition,
    )
    return handler.__wrapped__(ctx, FakeNodeInput()), rekognition, log


def _row(result: Any, cluster_id: str = "cl-0000") -> dict:
    return next(row for row in result.data["named_clusters"] if row["cluster_id"] == cluster_id)


class TestOnScreenCheck:
    """A named cluster's presence covers every track of the face, including the tracks
    where the face is shown on a laptop, a television, a monitor or a phone. A scene
    correlated on that presence makes a picture of a person a participant — measured on a
    53-minute drama, a reporter seen only on a laptop and an actor seen only on a
    courtroom monitor were both listed as cast of scenes they are not in."""

    def test_a_track_inside_a_screen_is_left_out_of_the_excluding_intervals(self):
        result, _rek, _log = _run_screen(
            [_cluster_of("cl-0000", ROOM_TRACKS)], ROOM_TRACKS, labels={5: [_screen()]}
        )
        row = _row(result)
        assert row["intervals_excluding_screens"] == [[1.0, 4.0], [8.0, 10.0]]
        assert row["screen_track_ids"] == ["t1"]

    def test_intervals_keep_their_meaning_for_every_other_consumer(self):
        """Four other pipelines read `intervals` as "when the face is visible", which a
        face on a screen is. The result is ADDED beside it, never substituted."""
        result, _rek, _log = _run_screen(
            [_cluster_of("cl-0000", ROOM_TRACKS)], ROOM_TRACKS, labels={5: [_screen()]}
        )
        assert _row(result)["intervals"] == [[1.0, 4.0], [5.0, 7.0], [8.0, 10.0]]

    def test_the_appearance_rows_are_unchanged(self):
        result, _rek, _log = _run_screen(
            [_cluster_of("cl-0000", ROOM_TRACKS)], ROOM_TRACKS, labels={5: [_screen()]}
        )
        assert result.data["appearances"]["total_items"] == 1
        assert "screen_track_ids" not in json.dumps(result.data["appearances"])

    def test_no_screen_makes_the_two_fields_equal(self):
        """The rebuild uses face-cluster's own merge rule, so with nothing on a screen
        the difference between the two fields is exactly zero."""
        result, _rek, _log = _run_screen([_cluster_of("cl-0000", ROOM_TRACKS)], ROOM_TRACKS)
        row = _row(result)
        assert row["intervals_excluding_screens"] == row["intervals"]
        assert row["screen_track_ids"] == []

    def test_adjacent_tracks_merge_exactly_as_face_cluster_merges_them(self):
        tracks = [_track("t0", 1, 3), _track("t1", 4, 6), _track("t2", 7, 7)]
        result, _rek, _log = _run_screen([_cluster_of("cl-0000", tracks)], tracks)
        assert _row(result)["intervals_excluding_screens"] == [[1.0, 8.0]]

    def test_every_track_on_a_screen_is_an_empty_list_not_an_absence(self):
        """Empty is a MEASUREMENT — visible only as a picture. Absent means nobody looked."""
        result, _rek, _log = _run_screen(
            [_cluster_of("cl-0000", ROOM_TRACKS)],
            ROOM_TRACKS,
            labels={2: [_screen()], 5: [_screen("Laptop", 97.0)], 8: [_screen("TV")]},
        )
        row = _row(result)
        assert row["intervals_excluding_screens"] == []
        assert row["screen_track_ids"] == ["t0", "t1", "t2"]

    def test_a_low_confidence_screen_is_not_a_screen(self):
        """The calibration's lookalikes — a boat window read as a Monitor at 59, a phone
        held beside a face at 57 — sit below the floor; the true screens sat at 81-97."""
        result, _rek, _log = _run_screen(
            [_cluster_of("cl-0000", ROOM_TRACKS)],
            ROOM_TRACKS,
            labels={5: [_screen("Monitor", 59.0)], 8: [_screen("Mobile Phone", 57.0)]},
        )
        assert _row(result)["screen_track_ids"] == []

    def test_the_floor_is_on_the_instance_not_on_the_label(self):
        label = {
            "Name": "Monitor",
            "Confidence": 95.0,
            "Instances": [{"Confidence": 60.0, "BoundingBox": SCREEN_BOX}],
        }
        result, _rek, _log = _run_screen(
            [_cluster_of("cl-0000", ROOM_TRACKS)], ROOM_TRACKS, labels={5: [label]}
        )
        assert _row(result)["screen_track_ids"] == []

    def test_a_face_merely_overlapping_a_screen_is_not_on_it(self):
        """A head in front of a monitor occludes part of it: the boxes intersect, and the
        face is not inside the screen."""
        result, _rek, _log = _run_screen(
            [_cluster_of("cl-0000", ROOM_TRACKS)],
            ROOM_TRACKS,
            labels={5: [_screen(box=HALF_SCREEN_BOX)]},
        )
        assert _row(result)["screen_track_ids"] == []

    def test_a_label_that_is_not_a_screen_does_not_count(self):
        result, _rek, _log = _run_screen(
            [_cluster_of("cl-0000", ROOM_TRACKS)],
            ROOM_TRACKS,
            labels={5: [_screen("Window", 99.0), _screen("Picture Frame", 99.0)]},
        )
        assert _row(result)["screen_track_ids"] == []

    @pytest.mark.parametrize("label", sorted(handler_module.SCREEN_LABELS))
    def test_every_screen_label_counts(self, label):
        result, _rek, _log = _run_screen(
            [_cluster_of("cl-0000", ROOM_TRACKS)], ROOM_TRACKS, labels={5: [_screen(label)]}
        )
        assert _row(result)["screen_track_ids"] == ["t1"]

    def test_one_probe_per_track_on_its_first_best_frame(self):
        tracks = [
            {
                **_track("t0", 1, 3),
                "best_frames": [
                    {"frame_index": 3, "box": dict(FACE_BOX)},
                    {"frame_index": 1, "box": dict(FACE_BOX)},
                ],
            },
            _track("t1", 5, 6),
        ]
        _result, rekognition, _log = _run_screen([_cluster_of("cl-0000", tracks)], tracks)
        assert sorted(rekognition.probed) == [3, 5]

    def test_the_request_is_the_shape_the_calibration_was_measured_with(self):
        _result, rekognition, _log = _run_screen([_cluster_of("cl-0000", ROOM_TRACKS)], ROOM_TRACKS)
        assert rekognition.requests[0] == {"MaxLabels": 60, "MinConfidence": 50.0}

    def test_only_decided_clusters_are_probed(self):
        """An unnamed face never reaches a scene, so probing it would be pure cost."""
        other = [_track("u0", 11, 12), _track("u1", 14, 15)]
        result, rekognition, _log = _run_screen(
            [_cluster_of("cl-0000", ROOM_TRACKS), _cluster_of("cl-0001", other, votable=False)],
            ROOM_TRACKS + other,
        )
        assert sorted(rekognition.probed) == [2, 5, 8]
        assert [row["cluster_id"] for row in result.data["named_clusters"]] == ["cl-0000"]

    def test_still_no_collection_is_touched(self):
        """DetectLabels takes image bytes and creates nothing: the node's capability
        boundary — no persistent collection access — holds."""
        _result, rekognition, _log = _run_screen(
            [_cluster_of("cl-0000", ROOM_TRACKS)], ROOM_TRACKS, labels={5: [_screen()]}
        )
        assert set(rekognition.called) == {"recognize_celebrities", "detect_labels"}

    def test_the_output_reports_the_check(self):
        result, _rek, _log = _run_screen(
            [_cluster_of("cl-0000", ROOM_TRACKS)], ROOM_TRACKS, labels={5: [_screen()]}
        )
        assert result.data["screen_check_ran"] is True
        assert result.data["screen_probe_calls"] == 3
        assert result.data["screen_track_count"] == 1
        assert result.data["screen_probe_budget_exhausted"] is False

    def test_a_checked_run_emits_exactly_what_is_declared(self):
        result, _rek, _log = _run_screen(
            [_cluster_of("cl-0000", ROOM_TRACKS)], ROOM_TRACKS, labels={5: [_screen()]}
        )
        assert_output_matches_manifest(result.data, _MANIFEST, label="screen-checked")


class TestOnScreenCheckDoesNotRun:
    """When the check does not run, the output is the 1.3 shape plus `screen_check_ran:
    false` — and the row fields are ABSENT, so "nobody looked" can never be read as
    "nobody was on a screen"."""

    def test_an_unwired_tracks_artifact_makes_no_probe_and_omits_the_fields(self):
        result, rekognition, _log = _run_screen(
            [_cluster_of("cl-0000", ROOM_TRACKS)], None, labels={5: [_screen()]}
        )
        assert rekognition.probed == []
        row = _row(result)
        assert "intervals_excluding_screens" not in row
        assert "screen_track_ids" not in row
        assert result.data["screen_check_ran"] is False
        assert result.data["screen_probe_calls"] == 0

    @pytest.mark.parametrize("value", [False, "false", "False"])
    def test_the_switch_turns_it_off(self, value):
        result, rekognition, _log = _run_screen(
            [_cluster_of("cl-0000", ROOM_TRACKS)],
            ROOM_TRACKS,
            labels={5: [_screen()]},
            screenExclusion=value,
        )
        assert rekognition.probed == []
        assert "intervals_excluding_screens" not in _row(result)
        assert result.data["screen_check_ran"] is False

    def test_naming_off_means_nothing_to_check(self):
        result, rekognition, _log = _run_screen(
            [_cluster_of("cl-0000", ROOM_TRACKS)], ROOM_TRACKS, celebrityNaming=False
        )
        assert rekognition.called == []
        assert result.data["screen_check_ran"] is False

    def test_a_cluster_whose_tracks_are_not_all_in_the_artifact_keeps_intervals_only(self):
        """The two artifacts disagree about this cluster, and a presence rebuilt from part
        of it would silently drop time. So it is not covered, and the warning says why."""
        result, rekognition, log = _run_screen(
            [_cluster_of("cl-0000", ROOM_TRACKS)], ROOM_TRACKS[:2], labels={5: [_screen()]}
        )
        row = _row(result)
        assert "intervals_excluding_screens" not in row
        assert rekognition.probed == []
        assert result.data["screen_check_ran"] is True
        assert any(
            "not all in the tracks artifact" in str(call.args[0])
            for call in log.warning.call_args_list
        )


class TestOnScreenCheckFailsTowardsPresence:
    """Every way the probe can fall short leaves a track counted as NOT on a screen:
    the only error this check may make is keeping a person in a scene."""

    def test_a_failed_probe_counts_as_not_on_a_screen(self):
        rekognition = ScreenRekognition(
            [_celebrity("Jane Doe", 99.0, Id="1JANE")],
            labels={5: [_screen()]},
            failing={5},
        )
        result, _rek, _log = _run_screen(
            [_cluster_of("cl-0000", ROOM_TRACKS)], ROOM_TRACKS, rekognition=rekognition
        )
        row = _row(result)
        assert row["intervals_excluding_screens"] == row["intervals"]
        assert result.data["screen_probe_calls"] == 3
        assert result.data["screen_track_count"] == 0

    def test_a_track_without_a_usable_face_box_is_not_asked(self):
        tracks = [ROOM_TRACKS[0], _track("t1", 5, 6, box=None), ROOM_TRACKS[2]]
        result, rekognition, _log = _run_screen(
            [_cluster_of("cl-0000", tracks)], tracks, labels={5: [_screen()]}
        )
        assert sorted(rekognition.probed) == [2, 8]
        assert _row(result)["screen_track_ids"] == []

    def test_an_exhausted_budget_keeps_the_unreached_tracks(self, monkeypatch):
        clock = _FakeClock()
        monkeypatch.setattr(handler_module, "_clock", clock)
        rekognition = ScreenRekognition(
            [_celebrity("Jane Doe", 99.0, Id="1JANE")],
            labels={2: [_screen()], 5: [_screen()], 8: [_screen()]},
            on_probe=lambda: clock.advance(1.0),
        )
        result, _rek, _log = _run_screen(
            [_cluster_of("cl-0000", ROOM_TRACKS)],
            ROOM_TRACKS,
            rekognition=rekognition,
            screenProbeConcurrency=1,
            screenProbeBudgetSeconds=1,
        )
        assert result.data["screen_probe_budget_exhausted"] is True
        assert result.data["screen_probe_calls"] == 1
        row = _row(result)
        # One track reached and judged on a screen; the two the budget never reached
        # are still presence.
        assert len(row["screen_track_ids"]) == 1
        assert len(row["intervals_excluding_screens"]) == 2

    @pytest.mark.parametrize(
        ("key", "value"),
        [("screenProbeConcurrency", 17), ("screenProbeBudgetSeconds", 0)],
    )
    def test_out_of_range_settings_fail_before_any_call(self, key, value):
        rekognition = ScreenRekognition([_celebrity("Jane Doe", 99.0, Id="1JANE")])
        with pytest.raises(ValueError, match=key):
            _run_screen(
                [_cluster_of("cl-0000", ROOM_TRACKS)],
                ROOM_TRACKS,
                rekognition=rekognition,
                **{key: value},
            )
        assert rekognition.called == []


class TestInsideFraction:
    def test_a_face_running_past_the_frame_edge_is_measured_unclamped(self):
        """A close-up's box routinely has Top < 0; clamping it would change the ratio the
        calibration was measured on."""
        face = {"Left": 0.5, "Top": -0.2, "Width": 0.4, "Height": 1.0}
        screen = {"Left": 0.0, "Top": 0.0, "Width": 1.0, "Height": 1.0}
        assert handler_module._inside_fraction(face, screen) == pytest.approx(0.8)

    def test_it_is_a_fraction_of_the_face_not_of_the_screen(self):
        face = {"Left": 0.45, "Top": 0.45, "Width": 0.1, "Height": 0.1}
        screen = {"Left": 0.0, "Top": 0.0, "Width": 1.0, "Height": 1.0}
        assert handler_module._inside_fraction(face, screen) == pytest.approx(1.0)

    @pytest.mark.parametrize("other", [None, {}, {"Left": "x", "Top": 0, "Width": 1, "Height": 1}])
    def test_an_unusable_box_is_zero(self, other):
        assert handler_module._inside_fraction(FACE_BOX, other) == 0.0
