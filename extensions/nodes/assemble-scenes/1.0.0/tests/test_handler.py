"""What this fold has to get right, and what would be invisible if it did not.

Every case here is a way to produce a plausible-looking scene lane that is wrong:

* **A dropped chunk does not leave a hole.** The shots either side become one scene, so
  the output looks like a lane with one fewer boundary rather than like a failure.
* **The two lanes are on different timebases.** `video.shots` is FRAMES over the source
  rate; `appearances.people` is SECONDS at rate 1.0. Comparing them without normalising
  puts every person in the first fraction of the programme.
* **A shot with no document must not open a scene.** Its flag is missing, not false, and
  treating missing as "starts" invents a boundary out of a coverage gap.
* **Attributes drift between windows by design.** Majority vote with a deterministic
  tie-break is the only thing that makes the scene document reproducible.
* **`mood` is declared on the schema and cannot be written.** The catalog defines it as an
  enum with no allowed values, so it compiles to `enum: []` — a constraint nothing
  satisfies, which would fail the whole lane batch wherever the namespace is pinned.
"""

from __future__ import annotations

import gzip
import json
import logging
from pathlib import Path
from typing import Any

import handler as handler_module
import pytest
from handler import (
    FALSE_SIDE_REASONS,
    LANE_TIME_OF_DAY,
    SIMILARITY_PROTECTED_REASONS,
    WEAK_BOUNDARY_REASONS,
    AssembleScenesError,
    assemble_scenes,
    best_similarity,
    correlate_people,
    group_shots,
    handler,
    lane_rows,
    merge_at_window_edges,
    merge_similar_boundaries,
    otio_seconds,
    pairing_repairs,
    read_appearances,
    read_centroids,
    read_named_clusters,
    read_shot_lane,
    read_window_documents,
)
from node_middleware import NodeContext, NodeInput

FPS = 30000 / 1001
BUCKET = "bucket-1"

#: tests/ -> 1.0.0 -> assemble-scenes -> nodes -> extensions -> repo root.
_REPO_ROOT = Path(__file__).resolve().parents[5]

#: The assembler this node is ported from, and the real shot lane it was settled against.
#: Both live in `scenepipeline/`, which is a working copy of the microservices rather than
#: a dependency — so the parity tests skip rather than fail when it is absent.
#: tests/ -> 1.0.0 -> assemble-scenes -> nodes -> extensions -> repo root.
_SME = Path(__file__).resolve().parents[5] / "scenepipeline" / "shot-metadata-enrichment-on-aws"
_SOURCE = _SME / "lib" / "scene_assembly.py"
_FIXTURE = _SME / "test" / "fixtures" / "meridian_shots.json"


# ---------------------------------------------------------------------------
# Fakes
# ---------------------------------------------------------------------------


class FakeS3Client:
    """Enough of boto3's S3 to let `write_artifact` and `read_artifact` run."""

    def __init__(self) -> None:
        self.objects: dict[tuple[str, str], bytes] = {}

    def put_object(self, **kwargs: Any) -> dict[str, Any]:
        self.objects[(kwargs["Bucket"], kwargs["Key"])] = kwargs["Body"]
        return {}

    def get_object(self, **kwargs: Any) -> dict[str, Any]:
        key = (kwargs["Bucket"], kwargs["Key"])
        if key not in self.objects:
            raise KeyError(f"no such object: {key}")

        class _Body:
            def __init__(self, data: bytes) -> None:
                self._data = data

            def read(self) -> bytes:
                return self._data

        return {"Body": _Body(self.objects[key])}


class FakeS3:
    """`ctx.s3`: `get_json` for plain documents, `client` for artifacts."""

    def __init__(self, documents: dict[str, Any] | None = None) -> None:
        self.documents = documents or {}
        self.client = FakeS3Client()
        self.reads: list[str] = []

    def get_json(self, uri: str) -> Any:
        self.reads.append(uri)
        if uri not in self.documents:
            raise FileNotFoundError(uri)
        return self.documents[uri]


def _ctx(config: dict[str, Any], s3: FakeS3) -> Any:
    ctx = NodeContext(
        pipeline_id="pipe-1",
        execution_id="exec-1",
        node_run_id="run-1",
        correlation_id="corr-1",
        tenant_id="t-1",
        node_id="assemble-scenes",
        instance_id="inst-1",
        version="1.0.0",
        config=config,
        s3=s3,
        logger=logging.getLogger("test"),
        data_bucket=BUCKET,
        execution_prefix="executions/t-1/pipe-1/exec-1/",
    )
    return ctx


def write_fake_artifact(s3: FakeS3, rows: list[dict[str, Any]], *, name: str) -> dict[str, Any]:
    """Put a minimal single-part artifact on the fake S3 and return its reference."""
    import hashlib

    prefix = f"tenants/t-1/runs/{name}/artifacts/segments/"
    body = b"".join(
        json.dumps(row, sort_keys=True, separators=(",", ":")).encode() + b"\n" for row in rows
    )
    part = gzip.compress(body)
    s3.client.put_object(Bucket=BUCKET, Key=f"{prefix}part-00000.jsonl.gz", Body=part)
    manifest = {
        "schema_version": 1,
        "stage": "segments",
        "run_id": name,
        "tenant_id": "t-1",
        "producer": {},
        "parts": [
            {
                "name": "part-00000.jsonl.gz",
                "items": len(rows),
                "sha256": hashlib.sha256(part).hexdigest(),
                "bytes": len(part),
            }
        ],
        "total_items": len(rows),
        "created_at": "2026-10-02T00:00:00+00:00",
    }
    manifest_body = json.dumps(manifest, sort_keys=True).encode()
    s3.client.put_object(Bucket=BUCKET, Key=f"{prefix}manifest.json", Body=manifest_body)
    return {
        "uri": f"s3://{BUCKET}/{prefix}manifest.json",
        "schema_version": 1,
        "total_items": len(rows),
        "parts": 1,
        "sha256": hashlib.sha256(manifest_body).hexdigest(),
    }


# ---------------------------------------------------------------------------
# Builders
# ---------------------------------------------------------------------------


def shot_row(shot_id: int, start_frame: int, frames: int, *, rate: float = FPS) -> dict[str, Any]:
    """A `video.shots` row: FRAMES over the source rate, id on payload.shotIndex."""
    return {
        "timeRange": {
            "start_time": {"value": start_frame, "rate": rate},
            "duration": {"value": frames, "rate": rate},
        },
        "payload": {"shotIndex": shot_id, "shotType": "content"},
    }


def even_shot_rows(count: int, *, seconds: float = 2.0) -> list[dict[str, Any]]:
    frames = round(seconds * FPS)
    return [shot_row(i, i * frames, frames) for i in range(count)]


def appearance_row(
    person_id: str | None,
    start_s: float,
    end_s: float,
    *,
    intervals: list[list[float]] | None = None,
) -> dict[str, Any]:
    """An `appearances.people` row: SECONDS at rate 1.0, personId absent when unresolved.

    ``intervals`` is `face-name` 1.2.0's `presenceIntervals` — real presence inside the
    row's bounding `timeRange`. Omitted by default, which is the pre-1.2.0 lane shape.
    """
    payload: dict[str, Any] = {"clusterId": "c-1"}
    if person_id:
        payload["personId"] = person_id
    if intervals is not None:
        payload["presenceIntervals"] = intervals
    return {
        "timeRange": {
            "start_time": {"value": start_s, "rate": 1.0},
            "duration": {"value": max(0.0, end_s - start_s), "rate": 1.0},
        },
        "payload": payload,
    }


def doc(shot_id: int, *, starts: bool = False, **overrides: Any) -> dict[str, Any]:
    base = {
        "shot_id": shot_id,
        "starts_new_scene": starts,
        "boundary_reason": "location_change" if starts else "continues_previous",
        "description": f"Shot {shot_id}.",
        "setting": "office",
        "time_of_day": "day",
        "sentiment": "neutral",
        "texts_on_screen": [],
        "brands": [],
        "named_entities": [],
        "notable": [],
    }
    base.update(overrides)
    return base


def chunk_document(
    docs: list[dict[str, Any]],
    *,
    missing: list[int] | None = None,
    required: list[int] | None = None,
) -> dict[str, Any]:
    data: dict[str, Any] = {
        "shot_documents": docs,
        "missing_shot_ids": missing or [],
        "window_index": 0,
    }
    # `analyze-shot-window` echoes the shots it was asked to answer. Omitted by default,
    # which is the shape the window-edge rule must treat as "starts unknown".
    if required is not None:
        data["required_shot_ids"] = required
    return {"data": data, "source_instance_id": "inst-analyze"}


def manifest(chunk_count: int) -> dict[str, Any]:
    """A map manifest with the entries `map-items` actually writes.

    ``input_uri`` and ``failure_uri`` are not decoration: they are how an unread window
    is accounted for precisely — the input names the shots it was responsible for and the
    failure document names why it never answered.
    """
    return {
        "manifest_version": 1,
        "chunk_count": chunk_count,
        "chunks": [
            {
                "index": i,
                "output_uri": f"s3://{BUCKET}/map/chunks/{i}/output.json",
                "input_uri": f"s3://{BUCKET}/map/chunks/{i}/input.json",
                "failure_uri": f"s3://{BUCKET}/map/chunks/{i}/failure.json",
                "item_range": [i, i + 1],
                "item_count": 1,
            }
            for i in range(chunk_count)
        ],
    }


def chunk_input(index: int, shot_ids: list[int]) -> tuple[str, dict[str, Any]]:
    """``(uri, document)`` for a chunk's input — one window, as the planner emitted it."""
    return (
        f"s3://{BUCKET}/map/chunks/{index}/input.json",
        {"chunk_index": index, "items": [{"index": index, "shot_ids": shot_ids}]},
    )


def chunk_failure(index: int, cause: str) -> tuple[str, dict[str, Any]]:
    """``(uri, document)`` for the durable failure.json a tolerated iteration leaves."""
    return (
        f"s3://{BUCKET}/map/chunks/{index}/failure.json",
        {"error": "ShotWindowAnswerError", "cause": cause},
    )


MANIFEST_URI = f"s3://{BUCKET}/map/manifest.json"


def run(
    *,
    shots: list[dict[str, Any]],
    windows: list[list[dict[str, Any]]],
    appearances: list[dict[str, Any]] | None = None,
    required: list[list[int]] | None = None,
    centroid_rows: list[dict[str, Any]] | None = None,
    **overrides: Any,
) -> tuple[Any, dict[str, Any]]:
    """Wire a whole invocation on fakes and return (ctx, output data).

    ``required`` is each window's echoed ``required_shot_ids``; ``centroid_rows`` the rows of
    `shot-detect`'s centroid artifact. Both omitted reproduce a pre-1.2.0 wiring.
    """
    documents: dict[str, Any] = {MANIFEST_URI: manifest(len(windows))}
    for index, window in enumerate(windows):
        documents[f"s3://{BUCKET}/map/chunks/{index}/output.json"] = chunk_document(
            window, required=required[index] if required is not None else None
        )
    s3 = FakeS3(documents)
    config: dict[str, Any] = {
        "mapManifestUri": MANIFEST_URI,
        "shots": write_fake_artifact(s3, shots, name="shots"),
    }
    if appearances is not None:
        config["appearances"] = write_fake_artifact(s3, appearances, name="appearances")
    if centroid_rows is not None:
        config["centroids"] = write_fake_artifact(s3, centroid_rows, name="centroids")
    config.update(overrides)
    ctx = _ctx(config, s3)
    out = handler.__wrapped__(ctx, NodeInput(data={}))
    return ctx, out.data


# ---------------------------------------------------------------------------


class TestTheTwoTimebases:
    def test_frames_over_the_source_rate_become_seconds(self) -> None:
        """video.shots is frames over 30000/1001; `value / rate` is the only reading
        that is right for it."""
        start, end = otio_seconds(
            {"start_time": {"value": 30, "rate": FPS}, "duration": {"value": 30, "rate": FPS}},
            where="x",
        )
        assert start == pytest.approx(1.001)
        assert end == pytest.approx(2.002)

    def test_seconds_at_rate_one_become_themselves(self) -> None:
        """appearances.people is seconds at rate 1.0 — the SAME helper, so the two lanes
        cannot end up compared on different scales."""
        assert otio_seconds(
            {"start_time": {"value": 4.5, "rate": 1.0}, "duration": {"value": 2.0, "rate": 1.0}},
            where="x",
        ) == (4.5, 6.5)

    def test_a_missing_range_is_refused_not_zeroed(self) -> None:
        """Zero would place the row at the start of the programme and overlap the first
        scene: a wrong answer rather than a missing one."""
        with pytest.raises(AssembleScenesError, match="not an OTIO TimeRange"):
            otio_seconds(None, where="row 3")

    def test_a_bare_float_is_refused(self) -> None:
        with pytest.raises(AssembleScenesError, match="RationalTime"):
            otio_seconds({"start_time": 1.0, "duration": 2.0}, where="x")

    def test_a_zero_rate_is_refused(self) -> None:
        """The shared `range_bounds` coerces a zero rate to 1.0, which is right for
        clamping a transcript cue and wrong here: a frame count read at rate 1.0 becomes
        that many SECONDS, so a two-second shot at 29.97 becomes a sixty-second one and
        every scene after it moves."""
        with pytest.raises(AssembleScenesError, match="declares rate 0"):
            otio_seconds(
                {"start_time": {"value": 1, "rate": 0}, "duration": {"value": 1, "rate": 1}},
                where="x",
            )

    def test_an_absent_rate_is_refused_for_the_same_reason(self) -> None:
        with pytest.raises(AssembleScenesError, match="declares rate None"):
            otio_seconds(
                {"start_time": {"value": 1}, "duration": {"value": 1, "rate": 1}}, where="x"
            )

    def test_the_camel_case_spelling_is_accepted(self) -> None:
        """The segment plane writes `start_time`; the REST read-back is camelCase. Coming
        from the layer's own reader means this node crosses that wire for free rather than
        failing on a lane it fetched over HTTP."""
        assert otio_seconds(
            {"startTime": {"value": 4.0, "rate": 1.0}, "duration": {"value": 2.0, "rate": 1.0}},
            where="x",
        ) == (4.0, 6.0)

    def test_a_negative_duration_cannot_invert_the_interval(self) -> None:
        start, end = otio_seconds(
            {"start_time": {"value": 5, "rate": 1.0}, "duration": {"value": -3, "rate": 1.0}},
            where="x",
        )
        assert (start, end) == (5.0, 5.0)


class TestReadingTheShotLane:
    def test_the_shot_id_is_payload_shot_index(self) -> None:
        """shot-detect writes no shotId and no uuid — shotIndex is the id every window
        was planned against."""
        shots, ordered, rate = read_shot_lane(even_shot_rows(3))
        assert ordered == [0, 1, 2]
        assert rate == pytest.approx(FPS)
        assert shots[1]["start_time"] == pytest.approx(2.0, abs=0.01)

    def test_a_row_without_a_shot_index_is_refused(self) -> None:
        rows = even_shot_rows(2)
        del rows[1]["payload"]["shotIndex"]
        with pytest.raises(AssembleScenesError, match="no payload.shotIndex"):
            read_shot_lane(rows)

    def test_a_duplicate_shot_index_is_refused(self) -> None:
        """Two rows claiming one shot makes the times a scene is built on ambiguous."""
        rows = even_shot_rows(2)
        rows[1]["payload"]["shotIndex"] = 0
        with pytest.raises(AssembleScenesError, match="twice"):
            read_shot_lane(rows)

    def test_rows_that_disagree_about_the_rate_are_refused(self) -> None:
        """One of them was written against another timebase, so its times are wrong by
        that ratio — and nothing downstream would say so."""
        rows = even_shot_rows(2)
        rows[1]["timeRange"]["start_time"]["rate"] = 25.0
        rows[1]["timeRange"]["duration"]["rate"] = 25.0
        with pytest.raises(AssembleScenesError, match="disagree about the source rate"):
            read_shot_lane(rows)

    def test_an_empty_lane_is_refused(self) -> None:
        with pytest.raises(AssembleScenesError, match="no rows"):
            read_shot_lane([])


class TestReadingTheFanOut:
    def _ctx_with(self, documents: dict[str, Any]) -> Any:
        return _ctx({}, FakeS3(documents))

    def test_zero_chunks_is_a_wiring_fault(self) -> None:
        """shot-window-plan never emits an empty plan, so no chunks means the Map never
        ran — publishing one scene over the programme would be worse than failing."""
        ctx = self._ctx_with({MANIFEST_URI: {"chunks": []}})
        with pytest.raises(AssembleScenesError, match="names no chunks"):
            read_window_documents(ctx, MANIFEST_URI)

    def test_a_lost_window_is_accounted_not_refused(self) -> None:
        """1.0.0 raised here, which contradicted the Map.

        `map-items` is configured with `failure_policy.tolerate_percent` — 10 in the
        shipped body — which PROMISES the run survives losing a window. 1.0.0 then
        refused every run that exercised the promise: on the first complete run 24 of 26
        windows read, two were lost to nondeterministic answers, the Map tolerated them
        at 7.7%, and assembly refused anyway.
        """
        in_uri, in_doc = chunk_input(1, [11, 12])
        fail_uri, fail_doc = chunk_failure(1, "the answer carries no 'shots' array")
        ctx = self._ctx_with(
            {
                MANIFEST_URI: manifest(10),
                **{
                    f"s3://{BUCKET}/map/chunks/{i}/output.json": chunk_document([doc(i)])
                    for i in range(10)
                    if i != 1
                },
                in_uri: in_doc,
                fail_uri: fail_doc,
            }
        )
        docs, fan_out = read_window_documents(ctx, MANIFEST_URI)

        assert fan_out["windows_read"] == 9
        assert fan_out["windows_planned"] == 10
        assert fan_out["unread_window_count"] == 1
        # Named exactly, out of the chunk's OWN input — not inferred from the gap either
        # side, which is what makes the hole accountable rather than a shrug.
        assert fan_out["unread_shot_ids"] == [11, 12]
        assert fan_out["unread_windows"][0]["index"] == 1
        assert "no 'shots' array" in fan_out["unread_windows"][0]["reason"]
        assert 1 not in docs

    def test_a_collapsed_fan_out_still_fails_loudly(self) -> None:
        """Tolerating a window is not tolerating a collapsed fan-out: a lane assembled
        from a minority of answered windows is confident nonsense."""
        documents: dict[str, Any] = {MANIFEST_URI: manifest(10)}
        documents[f"s3://{BUCKET}/map/chunks/0/output.json"] = chunk_document([doc(0)])
        for i in range(1, 10):
            uri, body = chunk_input(i, [i * 10])
            documents[uri] = body
        ctx = self._ctx_with(documents)
        with pytest.raises(AssembleScenesError, match=r"9 of 10 windows were never read"):
            read_window_documents(ctx, MANIFEST_URI)

    def test_the_ceiling_is_measured_against_planned_windows(self) -> None:
        """Against the denominator that was ASKED for. Measuring losses against survivors
        makes the ratio improve as more windows are lost."""
        documents: dict[str, Any] = {MANIFEST_URI: manifest(4)}
        documents[f"s3://{BUCKET}/map/chunks/0/output.json"] = chunk_document([doc(0)])
        for i in range(1, 4):
            uri, body = chunk_input(i, [i])
            documents[uri] = body
        ctx = self._ctx_with(documents)
        # 3 of 4 = 75%. Permitted only by an explicit, deliberate ceiling.
        with pytest.raises(AssembleScenesError, match="75.0%"):
            read_window_documents(ctx, MANIFEST_URI, max_unread_percent=50)
        docs, fan_out = read_window_documents(ctx, MANIFEST_URI, max_unread_percent=80)
        assert fan_out["unread_window_count"] == 3
        assert fan_out["windows_planned"] == 4

    def test_an_unread_window_nobody_can_identify_is_still_recorded(self) -> None:
        """Losing the record because the diagnosis failed would be the silent outcome
        this version exists to remove."""
        ctx = self._ctx_with(
            {
                MANIFEST_URI: manifest(10),
                **{
                    f"s3://{BUCKET}/map/chunks/{i}/output.json": chunk_document([doc(i)])
                    for i in range(10)
                    if i != 3
                },
            }
        )
        _, fan_out = read_window_documents(ctx, MANIFEST_URI)
        assert fan_out["unread_window_count"] == 1
        assert fan_out["unread_windows"][0]["index"] == 3
        assert fan_out["unread_windows"][0]["shot_ids"] == []
        assert fan_out["unread_windows"][0]["reason"]

    def test_a_manifest_chunk_with_no_output_uri_is_still_fatal(self) -> None:
        """A tolerated iteration still gets an output_uri in the manifest, so this is a
        malformed manifest rather than a lost window — there is nothing to account."""
        broken = manifest(1)
        broken["chunks"][0].pop("output_uri")
        ctx = self._ctx_with({MANIFEST_URI: broken})
        with pytest.raises(AssembleScenesError, match="names no output document"):
            read_window_documents(ctx, MANIFEST_URI)

    def test_the_recorded_reasons_are_bounded(self) -> None:
        documents: dict[str, Any] = {MANIFEST_URI: manifest(40)}
        documents[f"s3://{BUCKET}/map/chunks/0/output.json"] = chunk_document([doc(0)])
        for i in range(1, 40):
            uri, body = chunk_input(i, [i])
            documents[uri] = body
        ctx = self._ctx_with(documents)
        _, fan_out = read_window_documents(ctx, MANIFEST_URI, max_unread_percent=100)
        assert fan_out["unread_window_count"] == 39
        assert len(fan_out["unread_windows"]) == 16
        assert len(fan_out["unread_shot_ids"]) == 39

    def test_a_chunk_without_a_data_envelope_is_refused(self) -> None:
        ctx = self._ctx_with(
            {
                MANIFEST_URI: manifest(1),
                f"s3://{BUCKET}/map/chunks/0/output.json": {"shot_documents": []},
            }
        )
        with pytest.raises(AssembleScenesError, match="no 'data' envelope"):
            read_window_documents(ctx, MANIFEST_URI)

    def test_a_job_handle_instead_of_documents_names_the_cause(self) -> None:
        """The analyzer ran async and nothing folded the job back. Without this the next
        check reports 'no shot_documents', which points at the wrong thing."""
        ctx = self._ctx_with(
            {
                MANIFEST_URI: manifest(1),
                f"s3://{BUCKET}/map/chunks/0/output.json": {
                    "data": {"job_handle": {"jobId": "j-1"}}
                },
            }
        )
        with pytest.raises(AssembleScenesError, match="job handle"):
            read_window_documents(ctx, MANIFEST_URI)

    def test_one_shot_reported_by_two_windows_is_refused(self) -> None:
        """Windows share only a CONTEXT shot, which the prompt forbids reporting — so the
        second answer would silently overwrite the first."""
        ctx = self._ctx_with(
            {
                MANIFEST_URI: manifest(2),
                f"s3://{BUCKET}/map/chunks/0/output.json": chunk_document([doc(0), doc(1)]),
                f"s3://{BUCKET}/map/chunks/1/output.json": chunk_document([doc(1), doc(2)]),
            }
        )
        with pytest.raises(AssembleScenesError, match="two windows"):
            read_window_documents(ctx, MANIFEST_URI)

    def test_a_fan_out_that_reported_nothing_is_refused(self) -> None:
        ctx = self._ctx_with(
            {
                MANIFEST_URI: manifest(1),
                f"s3://{BUCKET}/map/chunks/0/output.json": chunk_document([]),
            }
        )
        with pytest.raises(AssembleScenesError, match="no shot documents"):
            read_window_documents(ctx, MANIFEST_URI)

    def test_the_windows_own_missing_ids_are_carried_through(self) -> None:
        ctx = self._ctx_with(
            {
                MANIFEST_URI: manifest(1),
                f"s3://{BUCKET}/map/chunks/0/output.json": chunk_document([doc(0)], missing=[1, 2]),
            }
        )
        _, diagnostics = read_window_documents(ctx, MANIFEST_URI)
        assert diagnostics["reported_missing_shot_ids"] == [1, 2]
        assert diagnostics["windows_read"] == 1


class TestGrouping:
    def _assemble(self, flags: list[bool], *, gaps: tuple[int, ...] = ()) -> list[dict[str, Any]]:
        shots, ordered, _ = read_shot_lane(even_shot_rows(len(flags)))
        docs = {i: doc(i, starts=flag) for i, flag in enumerate(flags) if i not in gaps}
        return assemble_scenes(docs, shots, ordered)

    def test_a_scene_runs_to_the_shot_before_the_next_opener(self) -> None:
        scenes = self._assemble([True, False, False, True, False])
        assert [s["shot_ids"] for s in scenes] == [[0, 1, 2], [3, 4]]

    def test_the_first_shot_opens_a_scene_even_without_the_flag(self) -> None:
        """Otherwise the programme would start mid-scene with nothing to attach the
        opening shots to."""
        scenes = self._assemble([False, False, True])
        assert [s["shot_ids"] for s in scenes] == [[0, 1], [2]]

    def test_consecutive_openers_do_not_make_an_empty_scene(self) -> None:
        scenes = self._assemble([True, True, True])
        assert [s["shot_ids"] for s in scenes] == [[0], [1], [2]]
        assert all(s["shot_count"] >= 1 for s in scenes)

    def test_a_shot_with_no_document_never_opens_a_scene(self) -> None:
        """Its flag is MISSING, not false. Treating missing as 'starts' invents a
        boundary out of a coverage gap."""
        scenes = self._assemble([True, False, False, False], gaps=(2,))
        assert [s["shot_ids"] for s in scenes] == [[0, 1, 2, 3]]

    def test_the_gap_is_recorded_on_the_scene(self) -> None:
        scenes = self._assemble([True, False, False], gaps=(1,))
        assert scenes[0]["shots_gap"] == [1]
        assert scenes[0]["shot_count"] == 3

    def test_times_come_from_the_shot_lane_not_the_model(self) -> None:
        """The model is asked what a shot is, never when it happened."""
        scenes = self._assemble([True, False, True])
        assert scenes[0]["start_time"] == pytest.approx(0.0, abs=0.01)
        assert scenes[0]["end_time"] == pytest.approx(4.0, abs=0.01)
        assert scenes[1]["start_time"] == pytest.approx(4.0, abs=0.01)

    def test_the_boundary_reason_comes_from_the_opener(self) -> None:
        scenes = self._assemble([True, False])
        assert scenes[0]["boundary_reason"] == "location_change"

    def test_no_shots_is_refused(self) -> None:
        with pytest.raises(AssembleScenesError, match="no shots"):
            assemble_scenes({}, {}, [])


class TestAggregation:
    def _scene(self, member_docs: list[dict[str, Any]]) -> dict[str, Any]:
        shots, ordered, _ = read_shot_lane(even_shot_rows(len(member_docs)))
        docs = dict(enumerate(member_docs))
        docs[0]["starts_new_scene"] = True
        return assemble_scenes(docs, shots, ordered)[0]

    def test_the_majority_wins_not_the_opener(self) -> None:
        """Per-window independence drifts the attributes INSIDE a scene — reproduced on
        real material as police_office vs detective_office."""
        scene = self._scene(
            [
                doc(0, setting="police_office"),
                doc(1, setting="detective_office"),
                doc(2, setting="detective_office"),
            ]
        )
        assert scene["setting"] == "detective_office"

    def test_a_tie_breaks_on_the_value_so_the_document_is_reproducible(self) -> None:
        """Without the tie-break a two-two split follows dict ordering and the same asset
        re-enriches to a different answer."""
        scene = self._scene(
            [
                doc(0, setting="zoo"),
                doc(1, setting="attic"),
                doc(2, setting="zoo"),
                doc(3, setting="attic"),
            ]
        )
        assert scene["setting"] == "attic"

    def test_no_votes_leaves_the_attribute_absent(self) -> None:
        scene = self._scene([doc(0, setting=""), doc(1, setting=None)])
        assert scene["setting"] is None

    def test_a_gap_contributes_no_vote(self) -> None:
        shots, ordered, _ = read_shot_lane(even_shot_rows(3))
        docs = {0: doc(0, starts=True, setting="attic"), 2: doc(2, setting="attic")}
        scene = assemble_scenes(docs, shots, ordered)[0]
        assert scene["setting"] == "attic"
        assert scene["shots_gap"] == [1]

    # -- 1.1.1: an omitted `setting` is a vote for "no place" ------------------------
    #
    # `shot-window-enrichment-prompt` 2.0.0 made the field optional and said when to leave
    # it out ("darkness, a frame with no background, a full-screen graphic or a black
    # frame"), so an omission is an ANSWER. Counting only the responders let a minority
    # name the scene: measured on the 20:24 run, a 126-second credit roll was published
    # `living_room` off 2 of its 8 shots while the other 6 abstained.

    def test_a_plurality_of_omissions_removes_the_setting(self) -> None:
        """The measured defect, in miniature: 6 abstain, 2 name a room."""
        scene = self._scene(
            [doc(i, setting=None) for i in range(6)]
            + [doc(6, setting="living_room"), doc(7, setting="living_room")]
        )
        assert scene["setting"] is None
        assert scene["scene_label"] == "Scene 0"

    def test_a_minority_of_omissions_leaves_the_setting_alone(self) -> None:
        """The case that would have made this a regression: a half-dark scene in a real
        room keeps the room."""
        scene = self._scene(
            [
                doc(0, setting="office"),
                doc(1, setting="office"),
                doc(2, setting="office"),
                doc(3, setting=None),
                doc(4, setting=None),
            ]
        )
        assert scene["setting"] == "office"

    def test_a_tie_between_a_place_and_silence_keeps_the_place(self) -> None:
        """Two naming a room and two abstaining is a scene with a room in it. Only a
        PLURALITY of abstentions removes the label."""
        scene = self._scene(
            [
                doc(0, setting="kitchen"),
                doc(1, setting="kitchen"),
                doc(2, setting=None),
                doc(3, setting=None),
            ]
        )
        assert scene["setting"] == "kitchen"

    def test_an_empty_string_counts_as_an_omission_not_as_a_value(self) -> None:
        scene = self._scene([doc(0, setting=""), doc(1, setting=""), doc(2, setting="hotel")])
        assert scene["setting"] is None

    def test_the_required_voted_fields_still_ignore_an_omission(self) -> None:
        """`time_of_day` and `sentiment` are REQUIRED by the output contract, so a missing
        one is a defect rather than a judgement. The abstention rule must not reach them,
        or one malformed document would erase a field every other shot agreed on."""
        scene = self._scene(
            [
                doc(0, time_of_day=None, sentiment=None),
                doc(1, time_of_day=None, sentiment=None),
                doc(2, time_of_day=None, sentiment=None),
                doc(3, time_of_day="night", sentiment="tense"),
            ]
        )
        assert scene["time_of_day"] == "night"
        assert scene["sentiment"] == "tense"

    def test_a_gap_is_not_an_abstention(self) -> None:
        """A shot with NO document never reached the model, so it has no opinion. Counting
        it as "no place" would let a lost window erase a setting — and a window IS lost on
        real runs (window 8 of 36 on the 20:24 run, 25 shots)."""
        shots, ordered, _ = read_shot_lane(even_shot_rows(5))
        docs = {0: doc(0, starts=True, setting="office"), 1: doc(1, setting="office")}
        scene = assemble_scenes(docs, shots, ordered)[0]
        assert scene["setting"] == "office"
        assert scene["shots_gap"] == [2, 3, 4]

    def test_the_record_carries_the_prose_as_one_flat_string(self) -> None:
        """1.2.0. The reason this field exists at all: everything that reads
        `scene_records` is a dot-path resolver, and `shot_descriptions` is a list of
        objects no dot-path can join into a sentence. Without a flat field the scene's
        prose was reachable from the lane and unreachable from the record — which is why
        16 live scene entities were published with no description at all, from a config
        that declared `metadataPaths: {summary: "summary"}` against a field that did not
        exist and failed silently.
        """
        scene = self._scene(
            [
                doc(0, description="A man enters."),
                doc(1, description="He sits."),
            ]
        )
        assert scene["summary"] == "A man enters. He sits."

    def test_the_prose_keeps_the_members_own_order(self) -> None:
        """Joined in shot order, nothing generated. No second model call summarises the
        summary — that would put an unmeasured paraphrase where the measured answers
        already are, and cost one inference per scene."""
        scene = self._scene(
            [
                doc(0, description="Second sentence source."),
                doc(1, description="Third."),
            ]
        )
        assert scene["summary"].startswith("Second sentence source.")

    def test_a_scene_nobody_described_has_no_prose_rather_than_an_empty_one(self) -> None:
        """`None`, not `""`, so "the model described nothing here" stays distinguishable
        from "it described an empty string"."""
        scene = self._scene([doc(0, description=""), doc(1, description=None)])
        assert scene["summary"] is None

    def test_a_shot_with_no_description_is_skipped_not_rendered_as_a_blank(self) -> None:
        """A gap inside the prose would otherwise show as a double space — the join must
        drop the non-answers rather than include their emptiness."""
        scene = self._scene(
            [
                doc(0, description="A man enters."),
                doc(1, description=None),
                doc(2, description="He sits."),
            ]
        )
        assert scene["summary"] == "A man enters. He sits."

    def test_a_weak_boundary_with_the_same_setting_is_absorbed(self) -> None:
        """1.3.0, and this is the measured case. The tail of a real 719 s programme
        produced five consecutive one-shot "scenes" of three seconds each — Netflix,
        Sony, Red, Fotokem and Dolby end cards — every one of them
        `boundary_reason: subject_change` with `setting: title_card` throughout. The
        model was not wrong that each card is a different subject; it answered at the
        wrong grain, and a logo swap is a shot distinction.
        """
        shots, ordered, _ = read_shot_lane(even_shot_rows(4))
        docs = {
            0: doc(0, starts=True, setting="title_card", boundary_reason="after_black"),
            1: doc(1, starts=True, setting="title_card", boundary_reason="subject_change"),
            2: doc(2, starts=True, setting="title_card", boundary_reason="subject_change"),
            3: doc(3, starts=True, setting="title_card", boundary_reason="subject_change"),
        }
        scenes = assemble_scenes(docs, shots, ordered)
        assert len(scenes) == 1
        assert scenes[0]["shot_ids"] == [0, 1, 2, 3]
        # The override is recorded, not silent.
        assert scenes[0]["absorbed_boundaries"] == [1, 2, 3]

    # -- 1.1.2: a RUN OF PLACELESS GRAPHICS is one graphics unit ---------------------
    #
    # `shot-window-enrichment-prompt` 2.1.0 told the model that a card and a logo are not
    # places. That stopped them being labelled with a room and had the side effect of
    # making it answer `graphics_boundary` — a TRUE reason — on every card. The 06:44 run
    # produced seven consecutive one-shot credit scenes, 12 in the tail against the
    # reference's 7. Measured on that run's documents: 86 scenes -> 79, precision
    # 0.547 -> 0.582, recall unchanged at 0.610.

    def test_a_run_of_placeless_graphics_collapses_into_one_scene(self) -> None:
        """The measured case: a black frame, then credit cards, none of them a place."""
        shots, ordered, _ = read_shot_lane(even_shot_rows(5))
        docs = {
            0: doc(0, starts=True, setting=None, boundary_reason="after_black"),
            1: doc(1, starts=True, setting=None, boundary_reason="graphics_boundary"),
            2: doc(2, starts=True, setting=None, boundary_reason="graphics_boundary"),
            3: doc(3, starts=True, setting=None, boundary_reason="graphics_boundary"),
            4: doc(4, starts=True, setting=None, boundary_reason="graphics_boundary"),
        }
        scenes = assemble_scenes(docs, shots, ordered)
        assert len(scenes) == 1
        assert scenes[0]["shot_ids"] == [0, 1, 2, 3, 4]
        assert scenes[0]["absorbed_boundaries"] == [1, 2, 3, 4]
        assert scenes[0]["setting"] is None

    def test_a_graphic_that_names_a_place_is_not_absorbed(self) -> None:
        """The production-company card the 06:44 run answered `bar_restaurant` keeps its
        own scene: the rule turns on BOTH sides being placeless, and a named place is
        evidence this is not the same unit."""
        shots, ordered, _ = read_shot_lane(even_shot_rows(3))
        docs = {
            0: doc(0, starts=True, setting=None, boundary_reason="after_black"),
            1: doc(1, starts=True, setting=None, boundary_reason="graphics_boundary"),
            2: doc(2, starts=True, setting="bar_restaurant", boundary_reason="graphics_boundary"),
        }
        scenes = assemble_scenes(docs, shots, ordered)
        assert len(scenes) == 2
        assert scenes[0]["shot_ids"] == [0, 1]
        assert scenes[1]["shot_ids"] == [2]

    def test_a_dark_scene_does_not_swallow_the_graphic_that_follows_it(self) -> None:
        """The reason the predecessor's reason is constrained. A `location_change` into a
        dark room is settingless because it is DARK, not because it is a graphic, so the
        credit card that follows is a different unit — and a run of real scenes must not
        start absorbing end cards."""
        shots, ordered, _ = read_shot_lane(even_shot_rows(3))
        docs = {
            0: doc(0, starts=True, setting=None, boundary_reason="location_change"),
            1: doc(1, setting=None, boundary_reason="continues_action"),
            2: doc(2, starts=True, setting=None, boundary_reason="graphics_boundary"),
        }
        scenes = assemble_scenes(docs, shots, ordered)
        assert len(scenes) == 2
        assert scenes[0]["shot_ids"] == [0, 1]
        assert scenes[1]["shot_ids"] == [2]

    def test_a_placeless_graphic_does_not_absorb_a_real_boundary(self) -> None:
        """Only the GRAPHIC is absorbed. A `location_change` out of the credit roll into a
        real place is a boundary the reference has, and recall must not move."""
        shots, ordered, _ = read_shot_lane(even_shot_rows(4))
        docs = {
            0: doc(0, starts=True, setting=None, boundary_reason="after_black"),
            1: doc(1, starts=True, setting=None, boundary_reason="graphics_boundary"),
            2: doc(2, starts=True, setting="living_room", boundary_reason="location_change"),
            3: doc(3, setting="living_room", boundary_reason="continues_action"),
        }
        scenes = assemble_scenes(docs, shots, ordered)
        assert len(scenes) == 2
        assert scenes[0]["shot_ids"] == [0, 1]
        assert scenes[1]["shot_ids"] == [2, 3]
        assert scenes[1]["setting"] == "living_room"

    def test_a_flag_that_contradicts_its_reason_loses_to_the_reason(self) -> None:
        """1.6.0. Reproduces shots 1370-1372 of the run that motivated it: a cut away to
        an interrogation room, then a return to the living room the preceding shots were
        in, which the model marked `starts_new_scene: true` AND `intercut_return`.

        The reason is the more specific statement — the prompt tells the model to pick it
        first — so the return continues rather than opening a third scene.
        """
        shots, ordered, _ = read_shot_lane(even_shot_rows(4))
        docs = {
            0: doc(0, starts=True, setting="living_room", boundary_reason="after_black"),
            1: doc(1, starts=True, setting="interrogation_room", boundary_reason="location_change"),
            2: doc(2, starts=True, setting="living_room", boundary_reason="intercut_return"),
            3: doc(3, starts=False, setting="living_room", boundary_reason="continues_previous"),
        }
        scenes = assemble_scenes(docs, shots, ordered)
        assert len(scenes) == 2
        assert scenes[0]["shot_ids"] == [0]
        assert scenes[1]["shot_ids"] == [1, 2, 3]

    def test_the_weak_merge_would_not_have_caught_it(self) -> None:
        """Why the repair is its own mechanism and not a WEAK_BOUNDARY_REASONS member.

        That merge also requires the voted setting to match across the boundary, and a
        return arrives somewhere different from the group before it — so adding
        `intercut_return` there would have looked like a fix and changed nothing.
        """
        assert "intercut_return" not in handler_module.WEAK_BOUNDARY_REASONS
        assert "intercut_return" in handler_module.FALSE_SIDE_REASONS

    def test_the_repair_is_counted_and_names_the_shots(self) -> None:
        """An override nobody can count is indistinguishable from the model being right."""
        docs = {
            0: doc(0, starts=True, boundary_reason="location_change"),
            1: doc(1, starts=True, boundary_reason="intercut_return"),
            2: doc(2, starts=False, boundary_reason="intercut_return"),
            3: doc(3, starts=True, boundary_reason="continues_previous"),
        }
        assert handler_module.pairing_repairs(docs) == [1, 3]

    def test_a_correctly_paired_return_is_untouched(self) -> None:
        """The common case: 257 of 259 returns in the reference run were already false."""
        docs = {
            0: doc(0, starts=True, boundary_reason="location_change"),
            1: doc(1, starts=False, boundary_reason="intercut_return"),
        }
        assert handler_module.pairing_repairs(docs) == []

    # -- 1.1.0: every scene is CALLED something ---------------------------------------

    def test_a_scene_with_a_setting_is_labelled_with_it(self) -> None:
        shots, ordered, _ = read_shot_lane(even_shot_rows(2))
        docs = {
            0: doc(0, starts=True, setting="bedroom", boundary_reason="after_black"),
            1: doc(1, starts=False, setting="bedroom"),
        }
        scenes = assemble_scenes(docs, shots, ordered)
        assert scenes[0]["scene_label"] == "Scene 0 - bedroom"

    def test_a_scene_with_no_setting_is_still_called_a_scene(self) -> None:
        """The defect this exists for: 14 of 83 scenes were catalogued as `27`, `73`…`82`
        — the opening black and a ten-scene credit roll — because the consumer's template
        could not render and fell through to a bare index."""
        shots, ordered, _ = read_shot_lane(even_shot_rows(2))
        docs = {
            0: doc(0, starts=True, setting=None, boundary_reason="graphics_boundary"),
            1: doc(1, starts=False, setting=None, boundary_reason="graphics_boundary"),
        }
        scenes = assemble_scenes(docs, shots, ordered)
        assert scenes[0]["scene_label"] == "Scene 0"

    def test_the_label_is_never_empty(self) -> None:
        """A consumer names an entity from this, and an empty name is refused upstream."""
        shots, ordered, _ = read_shot_lane(even_shot_rows(4))
        docs = {
            0: doc(0, starts=True, setting=None, boundary_reason="after_black"),
            1: doc(1, starts=True, setting="   ", boundary_reason="graphics_boundary"),
            2: doc(2, starts=True, setting="office", boundary_reason="location_change"),
            3: doc(3, starts=False, setting="office"),
        }
        for scene in assemble_scenes(docs, shots, ordered):
            assert scene["scene_label"].strip()
            assert scene["scene_label"].startswith("Scene ")

    def test_the_label_uses_the_voted_setting_not_the_openers(self) -> None:
        """Same rule as every other scene attribute: majority across members."""
        shots, ordered, _ = read_shot_lane(even_shot_rows(3))
        docs = {
            0: doc(0, starts=True, setting="hallway_stairs", boundary_reason="location_change"),
            1: doc(1, starts=False, setting="office"),
            2: doc(2, starts=False, setting="office"),
        }
        scenes = assemble_scenes(docs, shots, ordered)
        assert scenes[0]["setting"] == "office"
        assert scenes[0]["scene_label"] == "Scene 0 - office"

    # -- 1.1.0: location_change with no setting claims a place it will not name --------

    def test_a_location_change_with_no_setting_is_repaired(self) -> None:
        """`shot-window-enrichment-prompt` 2.0.0 made `setting` optional, which makes this
        contradiction expressible: the place changed, to somewhere unnamed.

        Measured on the 83-scene run that introduced the optional field: 2 of the 15
        settingless scenes were `location_change`, and both were this.
        """
        shots, ordered, _ = read_shot_lane(even_shot_rows(3))
        docs = {
            0: doc(0, starts=True, setting="office", boundary_reason="after_black"),
            1: doc(1, starts=True, setting=None, boundary_reason="location_change"),
            2: doc(2, starts=False, setting="office", boundary_reason="continues_previous"),
        }
        scenes = assemble_scenes(docs, shots, ordered)
        assert len(scenes) == 1
        assert scenes[0]["shot_ids"] == [0, 1, 2]
        assert handler_module.pairing_repairs(docs) == [1]

    def test_a_location_change_that_names_its_place_is_kept(self) -> None:
        docs = {
            0: doc(0, starts=True, setting="office", boundary_reason="location_change"),
            1: doc(1, starts=True, setting="street_sidewalk", boundary_reason="location_change"),
        }
        assert handler_module.pairing_repairs(docs) == []

    @pytest.mark.parametrize("reason", ["after_black", "graphics_boundary", "time_change"])
    def test_a_settingless_boundary_that_claims_no_place_is_kept(self, reason: str) -> None:
        """THE case this rule must not break, and the reason it is narrowed to
        `location_change` alone.

        On the same 83-scene run, 13 of the 15 settingless scenes carried one of these —
        the opening black and a ten-scene credit roll, every one a real boundary. A rule
        that demoted them would merge the whole credit roll into the programme's last
        scene.
        """
        docs = {
            0: doc(0, starts=True, setting="office", boundary_reason="location_change"),
            1: doc(1, starts=True, setting=None, boundary_reason=reason),
        }
        assert handler_module.pairing_repairs(docs) == []

    @pytest.mark.parametrize("empty", [None, "", "   "])
    def test_an_empty_setting_string_counts_as_no_setting(self, empty) -> None:
        docs = {0: doc(0, starts=True, setting=empty, boundary_reason="location_change")}
        assert handler_module.pairing_repairs(docs) == [0]

    def test_a_weak_boundary_that_changes_place_is_kept(self) -> None:
        """The discriminator is the SETTING, not the reason alone. On the same programme
        one `subject_change` did move place (`studio_dark` -> `dark_void`) and is a real
        boundary; absorbing it would have merged two different places."""
        shots, ordered, _ = read_shot_lane(even_shot_rows(2))
        docs = {
            0: doc(0, starts=True, setting="studio_dark", boundary_reason="after_black"),
            1: doc(1, starts=True, setting="dark_void", boundary_reason="subject_change"),
        }
        scenes = assemble_scenes(docs, shots, ordered)
        assert len(scenes) == 2
        assert all(s["absorbed_boundaries"] == [] for s in scenes)

    def test_a_strong_reason_is_never_absorbed_even_with_one_setting(self) -> None:
        """`location_change` IS the definition of a scene boundary and `after_black` is a
        cut the editor made. The blunter rule — merge any adjacent pair sharing a setting
        — would have taken the reference programme to 10 scenes by swallowing a
        `location_change` pair and an `after_black` pair, both cut for stronger reasons
        than the one being overridden."""
        for reason in ("location_change", "after_black"):
            shots, ordered, _ = read_shot_lane(even_shot_rows(2))
            docs = {
                0: doc(0, starts=True, setting="city_street", boundary_reason="after_black"),
                1: doc(1, starts=True, setting="city_street", boundary_reason=reason),
            }
            scenes = assemble_scenes(docs, shots, ordered)
            assert len(scenes) == 2, reason

    def test_an_unknown_setting_never_merges(self) -> None:
        """A vote that reached no answer is an absence of evidence. Merging two groups
        because neither could be identified would treat "we do not know" as "they are the
        same place"."""
        shots, ordered, _ = read_shot_lane(even_shot_rows(2))
        docs = {
            0: doc(0, starts=True, setting=None, boundary_reason="after_black"),
            1: doc(1, starts=True, setting=None, boundary_reason="subject_change"),
        }
        scenes = assemble_scenes(docs, shots, ordered)
        assert len(scenes) == 2

    def test_a_run_stops_being_absorbed_where_it_drifts(self) -> None:
        """Each boundary is judged against its own predecessor group, so a chain that
        changes place mid-way is cut there rather than at whatever the accumulated
        majority happened to become."""
        shots, ordered, _ = read_shot_lane(even_shot_rows(4))
        docs = {
            0: doc(0, starts=True, setting="title_card", boundary_reason="after_black"),
            1: doc(1, starts=True, setting="title_card", boundary_reason="subject_change"),
            2: doc(2, starts=True, setting="street", boundary_reason="subject_change"),
            3: doc(3, starts=True, setting="street", boundary_reason="subject_change"),
        }
        scenes = assemble_scenes(docs, shots, ordered)
        assert [s["shot_ids"] for s in scenes] == [[0, 1], [2, 3]]
        assert [s["absorbed_boundaries"] for s in scenes] == [[1], [3]]

    def test_turning_it_off_reproduces_the_previous_grouping(self) -> None:
        """The switch exists because this is a heuristic calibrated on one programme, and
        comparing it against 1.2.0 on new material must not need a new version."""
        shots, ordered, _ = read_shot_lane(even_shot_rows(3))
        docs = {
            i: doc(i, starts=True, setting="title_card", boundary_reason="subject_change")
            for i in range(3)
        }
        assert len(assemble_scenes(docs, shots, ordered, merge_weak=False)) == 3
        assert all(
            s["absorbed_boundaries"] == []
            for s in assemble_scenes(docs, shots, ordered, merge_weak=False)
        )

    def test_the_boundary_reason_survives_the_merge(self) -> None:
        """The surviving scene keeps the reason that OPENED it, not the absorbed one —
        the opener is what justified the scene existing."""
        shots, ordered, _ = read_shot_lane(even_shot_rows(2))
        docs = {
            0: doc(0, starts=True, setting="title_card", boundary_reason="after_black"),
            1: doc(1, starts=True, setting="title_card", boundary_reason="subject_change"),
        }
        assert assemble_scenes(docs, shots, ordered)[0]["boundary_reason"] == "after_black"

    def test_the_lane_row_and_the_record_cannot_disagree(self) -> None:
        """The whole point of moving the join rather than copying it: one value, read
        twice. This is the parity the entity page and the timeline both depend on."""
        scene = self._scene(
            [
                doc(0, description="A man enters."),
                doc(1, description="He sits."),
            ]
        )
        row = lane_rows([scene], source_fps=FPS)[0]
        assert row["payload"]["summary"] == scene["summary"]

    def test_unions_keep_first_seen_order(self) -> None:
        scene = self._scene(
            [doc(0, notable=["a dog", "a hat"]), doc(1, notable=["a hat", "a car"])]
        )
        assert scene["notable"] == ["a dog", "a hat", "a car"]

    def test_named_lists_dedupe_on_name_and_keep_the_first_evidence(self) -> None:
        scene = self._scene(
            [
                doc(0, brands=[{"name": "Acme", "where": "mug"}]),
                doc(1, brands=[{"name": "Acme", "where": "poster"}]),
            ]
        )
        assert scene["brands"] == [{"name": "Acme", "where": "mug"}]

    def test_a_nameless_entry_is_dropped_rather_than_deduped_to_nothing(self) -> None:
        scene = self._scene([doc(0, brands=[{"where": "mug"}, {"name": "Acme"}])])
        assert scene["brands"] == [{"name": "Acme"}]


class TestCorrelatingPeople:
    def _scenes(self) -> list[dict[str, Any]]:
        return [
            {"scene_index": 0, "start_time": 0.0, "end_time": 10.0},
            {"scene_index": 1, "start_time": 10.0, "end_time": 20.0},
        ]

    def test_a_person_lands_on_every_scene_they_overlap(self) -> None:
        scenes = self._scenes()
        correlate_people(scenes, [("p-1", [(8.0, 12.0)])])
        assert scenes[0]["person_ids"] == ["p-1"]
        assert scenes[1]["person_ids"] == ["p-1"]

    def test_people_is_the_shape_an_edge_writer_can_iterate(self) -> None:
        """`materialize-entity-graph` walks an edge's `entityIdPath` INTO each element of
        `each`. Over `person_ids` the elements are bare strings, so the path resolves to
        nothing and the edge writes no links — silently. The scene -> person edge on the
        episodic pipeline is configured `each: "people"`, `entityIdPath: "person_id"`,
        `metadataPaths: {note: "seconds"}`, and this is the list it was written against.
        """
        scenes = self._scenes()
        correlate_people(scenes, [("p-1", [(8.0, 12.0)]), ("p-2", [(0.0, 9.0)])])
        assert scenes[0]["people"] == [
            {"person_id": "p-2", "seconds": 9.0},
            {"person_id": "p-1", "seconds": 2.0},
        ]
        # The two views agree on membership and on order.
        assert [entry["person_id"] for entry in scenes[0]["people"]] == scenes[0]["person_ids"]

    def test_people_is_empty_rather_than_absent_when_nobody_overlaps(self) -> None:
        """An absent key and an empty list read the same to an edge writer, but only one
        of them keeps the output contract honest."""
        scenes = self._scenes()
        correlate_people(scenes, [])
        assert scenes[0]["people"] == []
        assert scenes[1]["people"] == []

    def test_a_brief_overlap_is_below_the_threshold(self) -> None:
        """A face visible for three frames as someone crosses the background is not a
        participant."""
        scenes = self._scenes()
        correlate_people(scenes, [("p-1", [(9.9, 10.1)])], min_overlap_seconds=0.5)
        assert scenes[0]["person_ids"] == []
        assert scenes[1]["person_ids"] == []

    def test_touching_intervals_do_not_overlap(self) -> None:
        scenes = self._scenes()
        correlate_people(scenes, [("p-1", [(10.0, 14.0)])], min_overlap_seconds=0.5)
        assert scenes[0]["person_ids"] == []
        assert scenes[1]["person_ids"] == ["p-1"]

    def test_people_are_ranked_by_overlap_then_id(self) -> None:
        """A stable order, so the lane row is byte-identical on a re-run."""
        scenes = self._scenes()
        correlate_people(
            scenes,
            [("p-b", [(0.0, 2.0)]), ("p-a", [(0.0, 9.0)]), ("p-c", [(0.0, 2.0)])],
        )
        assert scenes[0]["person_ids"] == ["p-a", "p-b", "p-c"]

    def test_several_appearances_of_one_person_sum(self) -> None:
        scenes = self._scenes()
        correlate_people(scenes, [("p-1", [(0.0, 2.0)]), ("p-1", [(5.0, 7.0)])])
        assert scenes[0]["person_overlap_seconds"]["p-1"] == pytest.approx(4.0)

    def test_an_unresolved_appearance_is_skipped_not_an_error(self) -> None:
        """face-name writes personId ABSENT (never null) for a cluster nobody could
        name, so an unidentified face is the normal case."""
        rows = [appearance_row(None, 0.0, 5.0), appearance_row("p-1", 0.0, 5.0)]
        # Second element is the span-fallback count: neither row carries
        # presenceIntervals, so the one resolved row was correlated on its span.
        assert read_appearances(rows) == ([("p-1", [(0.0, 5.0)])], 1)

    def test_no_appearances_leaves_the_scenes_correct_and_nameless(self) -> None:
        scenes = self._scenes()
        counts = correlate_people(scenes, [])
        assert all(s["person_ids"] == [] for s in scenes)
        assert counts["scenes_with_people"] == 0


class TestLaneRows:
    def _rows(self, scene_overrides: dict[str, Any] | None = None) -> list[dict[str, Any]]:
        scene = {
            "scene_index": 0,
            "start_shot_id": 0,
            "end_shot_id": 2,
            "shot_ids": [0, 1, 2],
            "shot_count": 3,
            "start_time": 0.0,
            "end_time": 4.0,
            "boundary_reason": "location_change",
            "setting": "office",
            "time_of_day": "day",
            "sentiment": "tense",
            "notable": ["a hat"],
            "texts_on_screen": [],
            "brands": [{"name": "Acme"}],
            "named_entities": [],
            "shot_descriptions": [{"shot_id": 0, "description": "A man enters."}],
            # 1.2.0: the row READS this rather than re-joining `shot_descriptions`, so
            # the fixture carries it the way `assemble_scenes` now emits it.
            "summary": "A man enters.",
            "shots_gap": [],
            "person_ids": ["p-1"],
        }
        scene.update(scene_overrides or {})
        return lane_rows([scene], source_fps=FPS)

    def test_mood_is_never_written(self) -> None:
        """`scene-segment-schema` declares `mood`, and the catalog defines it as an enum
        with NO allowed values — it compiles to `{"type": "string", "enum": []}`, which
        nothing satisfies. Writing it fails the whole batch wherever the namespace is
        pinned, and the batch failure names the field, not this decision."""
        assert "mood" not in self._rows()[0]["payload"]

    @pytest.mark.parametrize(
        ("voted", "written"),
        [("day", "DAY"), ("night", "NIGHT"), ("dawn", "DAWN"), ("dusk", "DUSK")],
    )
    def test_time_of_day_is_written_in_the_lane_vocabulary(self, voted, written) -> None:
        """1.2.1. `scene-segment-schema` 1.1.0 declares `timeOfDay` as the catalog's closed
        screenplay enum, and an enum is compared exactly: the prompt's `day` fails the whole
        batch wherever the namespace is pinned at 1.1.0 or later."""
        assert self._rows({"time_of_day": voted})[0]["payload"]["timeOfDay"] == written

    @pytest.mark.parametrize("voted", ["golden_hour", "indeterminate", "", None])
    def test_a_time_of_day_the_lane_cannot_hold_is_omitted(self, voted) -> None:
        """No equivalent in the lane's enum, so omitted the way a vote with no answer is.
        Golden hour is either end of the day; choosing one would be a guess."""
        assert "timeOfDay" not in self._rows({"time_of_day": voted})[0]["payload"]

    def test_every_time_of_day_written_is_one_the_catalog_admits(self) -> None:
        """The vocabulary is the PLATFORM's, so it is read from the platform: the lane's
        `timeOfDay` is catalog field `timeOfDay`, and a value outside its enum fails the
        batch. Read from the catalog manifest rather than copied, so a catalog change that drops a
        value fails here instead of in a deployment."""
        fields = _REPO_ROOT / "backend" / "src" / "schema" / "domain" / "catalog" / "fields.json"
        allowed = next(
            record["allowed_values"]
            for record in json.loads(fields.read_text(encoding="utf-8"))["fields"]
            if record["name"] == "timeOfDay"
        )
        assert set(LANE_TIME_OF_DAY.values()) <= set(allowed)

    def test_times_stay_on_the_shot_lane_timebase(self) -> None:
        """Frames over the source rate, so a scene lines up with its own first shot in
        the timeline. Seconds would lose exactness at 30000/1001."""
        time_range = self._rows()[0]["timeRange"]
        assert time_range["start_time"] == {"value": 0, "rate": FPS}
        assert time_range["duration"]["rate"] == FPS
        assert time_range["duration"]["value"] == round(4.0 * FPS)

    def test_a_zero_length_scene_still_gets_a_positive_duration(self) -> None:
        """A zero duration is not a time range the segment plane can place."""
        rows = self._rows({"end_time": 0.0})
        assert rows[0]["timeRange"]["duration"]["value"] == 1

    def test_absent_attributes_are_omitted_not_null(self) -> None:
        """A null setting would make 'unknown' a selectable facet value, implying it
        means something; absent means the vote reached no answer."""
        payload = self._rows({"setting": None, "sentiment": None, "boundary_reason": None})[0][
            "payload"
        ]
        assert "setting" not in payload
        assert "sentiment" not in payload
        assert "boundaryReason" not in payload
        assert "label" not in payload

    def test_the_summary_is_read_from_the_record_not_rejoined(self) -> None:
        """1.2.0: one join, in `assemble_scenes`, and the row reads its result.

        Asserted by giving the record a summary that CONTRADICTS its own
        `shot_descriptions`: if the row still re-joined the descriptions it would answer
        "A man enters. He sits." and this would fail. Two implementations of one sentence
        is exactly the drift this version removes — the lane feeds the timeline and the
        entity feeds the entity page, so disagreement means the same scene reads
        differently depending on which surface you opened.
        """
        payload = self._rows(
            {
                "shot_descriptions": [
                    {"shot_id": 0, "description": "A man enters."},
                    {"shot_id": 1, "description": "He sits."},
                ],
                "summary": "The joined answer, from the record.",
            }
        )[0]["payload"]
        assert payload["summary"] == "The joined answer, from the record."

    def test_a_record_with_no_summary_omits_it_rather_than_writing_null(self) -> None:
        """`None` is what `assemble_scenes` emits when no member described anything, and
        an explicit null would make "unknown" a selectable facet value."""
        assert "summary" not in self._rows({"summary": None})[0]["payload"]

    def test_the_identity_fields_reach_the_row(self) -> None:
        payload = self._rows()[0]["payload"]
        assert payload["personIds"] == ["p-1"]
        assert payload["sceneIndex"] == 0
        assert payload["shotCount"] == 3
        assert payload["startShotIndex"] == 0
        assert payload["endShotIndex"] == 2

    def test_brands_are_flattened_to_names(self) -> None:
        assert self._rows()[0]["payload"]["brands"] == ["Acme"]

    def test_an_empty_gap_list_is_omitted(self) -> None:
        assert "shotsGap" not in self._rows()[0]["payload"]
        assert self._rows({"shots_gap": [4]})[0]["payload"]["shotsGap"] == [4]


class TestTheWholeInvocation:
    def test_it_writes_a_lane_and_reports_the_scenes(self) -> None:
        ctx, data = run(
            shots=even_shot_rows(4),
            windows=[[doc(0, starts=True), doc(1), doc(2, starts=True), doc(3)]],
        )
        assert data["scene_count"] == 2
        assert data["namespace"] == "structure.scenes"
        assert data["scenes"]["uri"].startswith("s3://")
        assert data["scenes"]["total_items"] == 2
        assert data["source_fps"] == pytest.approx(FPS)
        assert [s["shot_ids"] for s in data["scene_records"]] == [[0, 1], [2, 3]]

    def test_the_artifact_reference_is_bare_so_the_template_can_address_uri(self) -> None:
        """The pipeline addresses `{{...output.scenes.uri}}`; wrapping it as
        {"artifact": {...}} leaves that unresolved and passes the literal string on."""
        _, data = run(shots=even_shot_rows(2), windows=[[doc(0, starts=True), doc(1)]])
        assert "artifact" not in data["scenes"]
        assert set(data["scenes"]) >= {"uri", "total_items", "sha256"}

    def test_people_are_joined_across_the_two_timebases(self) -> None:
        """The shots are FRAMES over 29.97 and the appearance is SECONDS at rate 1.0. A
        join that treated the frame number as a second would put the person in the first
        scene instead of the second."""
        _, data = run(
            shots=even_shot_rows(4),
            windows=[[doc(0, starts=True), doc(1), doc(2, starts=True), doc(3)]],
            appearances=[appearance_row("p-1", 5.0, 7.0)],
        )
        records = data["scene_records"]
        assert records[0]["person_ids"] == []
        assert records[1]["person_ids"] == ["p-1"]
        assert data["scene_person_links"] == 1

    def test_an_id_the_shot_lane_does_not_contain_is_refused(self) -> None:
        """The analyzer and the planner were run against different shot lanes, so no
        scene's times can be trusted."""
        with pytest.raises(AssembleScenesError, match="does not contain"):
            run(shots=even_shot_rows(2), windows=[[doc(0, starts=True), doc(9)]])

    def test_a_missing_manifest_uri_is_refused(self) -> None:
        s3 = FakeS3({})
        ctx = _ctx({"shots": write_fake_artifact(s3, even_shot_rows(1), name="s")}, s3)
        with pytest.raises(AssembleScenesError, match="no mapManifestUri"):
            handler.__wrapped__(ctx, NodeInput(data={}))

    def test_a_shots_reference_without_a_uri_is_refused(self) -> None:
        """An unresolved `{{...}}` placeholder arrives as an object with no uri, and
        reading it as 'no shots' would publish one scene over the programme."""
        s3 = FakeS3({MANIFEST_URI: manifest(1)})
        ctx = _ctx({"mapManifestUri": MANIFEST_URI, "shots": {"total_items": 3}}, s3)
        with pytest.raises(AssembleScenesError, match="no 'uri'"):
            handler.__wrapped__(ctx, NodeInput(data={}))

    def test_a_shots_reference_that_is_a_leftover_placeholder_string_is_refused(self) -> None:
        s3 = FakeS3({MANIFEST_URI: manifest(1)})
        ctx = _ctx(
            {"mapManifestUri": MANIFEST_URI, "shots": "{{nodes.shot_detect.output.shots}}"}, s3
        )
        with pytest.raises(AssembleScenesError, match="literal placeholder"):
            handler.__wrapped__(ctx, NodeInput(data={}))

    def test_a_json_encoded_reference_is_accepted(self) -> None:
        """A `{{...}}` substitution into a text field arrives JSON-encoded, not as a
        dict."""
        documents: dict[str, Any] = {
            MANIFEST_URI: manifest(1),
            f"s3://{BUCKET}/map/chunks/0/output.json": chunk_document([doc(0, starts=True)]),
        }
        s3 = FakeS3(documents)
        reference = write_fake_artifact(s3, even_shot_rows(1), name="shots")
        ctx = _ctx(
            {"mapManifestUri": MANIFEST_URI, "shots": json.dumps(reference)},
            s3,
        )
        assert handler.__wrapped__(ctx, NodeInput(data={})).data["scene_count"] == 1

    def test_the_inline_cap_names_the_size_and_the_knob(self) -> None:
        """A bound an OPERATOR set, named as theirs.

        The message must not describe it as a platform limit: through 1.4.0 it
        claimed the 256 KB Step Functions state cap, which does not apply to a list
        that travels in `output.json` on S3.
        """
        with pytest.raises(AssembleScenesError, match="maxInlineBytes"):
            run(
                shots=even_shot_rows(4),
                windows=[[doc(0, starts=True), doc(1), doc(2, starts=True), doc(3)]],
                maxInlineBytes=10,
            )

    def test_the_cap_can_be_disabled(self) -> None:
        _, data = run(
            shots=even_shot_rows(2),
            windows=[[doc(0, starts=True), doc(1)]],
            maxInlineBytes=0,
        )
        assert data["scene_count"] == 1

    def test_the_default_admits_a_list_the_old_default_refused(self) -> None:
        """The 1.5.0 regression guard: no bound unless one is configured.

        Sized past 1.4.0's 200_000-byte default on purpose. That default refused a
        real 114-scene asset at 469_025 bytes in a run where another `map-items`
        node had just resolved a 438-item list from a 2.2 MB `output.json` — so the
        bound was rejecting work the platform demonstrably carries, and the list it
        measured never enters Step Functions state at all.
        """
        prose = "A long shot description. " * 240  # ~6 KB per shot
        docs = [doc(i, starts=True, description=prose) for i in range(40)]
        _, data = run(shots=even_shot_rows(40), windows=[docs])

        assert data["scene_count"] == 40
        records = data["scene_records"]
        inline_bytes = len(json.dumps(records, separators=(",", ":")).encode("utf-8"))
        assert inline_bytes > 200_000, inline_bytes

    def test_the_lane_is_still_written_when_the_inline_cap_trips(self) -> None:
        """The refusal is about the payload, not the work: the artifact holds every
        scene, which is what the message promises."""
        documents: dict[str, Any] = {MANIFEST_URI: manifest(1)}
        documents[f"s3://{BUCKET}/map/chunks/0/output.json"] = chunk_document(
            [doc(0, starts=True), doc(1)]
        )
        s3 = FakeS3(documents)
        ctx = _ctx(
            {
                "mapManifestUri": MANIFEST_URI,
                "shots": write_fake_artifact(s3, even_shot_rows(2), name="shots"),
                "maxInlineBytes": 10,
            },
            s3,
        )
        with pytest.raises(AssembleScenesError):
            handler.__wrapped__(ctx, NodeInput(data={}))
        written = [key for _, key in s3.client.objects if "runs/run-1/" in key]
        assert any(key.endswith("manifest.json") for key in written), written

    def test_a_bad_overlap_threshold_fails_before_any_reading(self) -> None:
        with pytest.raises(AssembleScenesError, match="minOverlapSeconds"):
            run(
                shots=even_shot_rows(2),
                windows=[[doc(0, starts=True), doc(1)]],
                minOverlapSeconds="soon",
            )


class TestTheDeclaredOutputIsTheRealOne:
    """The reference picker and G15 both read `output_schema`; the handler is the only
    authority on what is actually returned. Checking them against each other is what stops
    a renamed key from leaving every `{{nodes.assemble_scenes.output.*}}` in a shipped body
    pointing at nothing — which resolves to the literal placeholder string and travels on."""

    def test_the_output_carries_every_declared_path_and_nothing_undeclared(self) -> None:
        from medialake_node_core.output_contract import assert_output_matches_manifest

        _, data = run(
            shots=even_shot_rows(4),
            windows=[[doc(0, starts=True), doc(1), doc(2, starts=True), doc(3)]],
            appearances=[appearance_row("p-1", 5.0, 7.0)],
        )
        manifest = json.loads(
            (Path(__file__).resolve().parents[1] / "node-manifest.json").read_text()
        )
        assert_output_matches_manifest(
            data,
            manifest,
            handle="scenes",
            label="assemble-scenes",
            # `unread_windows` is empty on a healthy run, so its per-entry paths cannot be
            # present here. They are declared because G15 and the reference picker read
            # `output_schema`, and they are asserted for real against a lost window in
            # TestReadingTheFanOut.
            absent_ok=[
                "unread_windows[].index",
                "unread_windows[].shot_ids",
                "unread_windows[].reason",
            ],
        )


class TestManifestAgreesWithTheCode:
    def _manifest(self) -> dict[str, Any]:
        return json.loads((Path(__file__).resolve().parents[1] / "node-manifest.json").read_text())

    def test_it_is_not_map_eligible(self) -> None:
        """It is the FOLD: a node that saw one chunk could not group across windows at
        all, so the whole point is that it sees everything."""
        assert self._manifest()["map_compatible"] is False

    def test_the_default_overlap_matches_the_code(self) -> None:
        """Two statements of one number drift."""
        threshold = next(
            p for p in self._manifest()["parameters"] if p["name"] == "minOverlapSeconds"
        )
        assert threshold["default"] == handler_module.DEFAULT_MIN_OVERLAP_SECONDS

    def test_the_default_inline_cap_matches_the_code(self) -> None:
        cap = next(p for p in self._manifest()["parameters"] if p["name"] == "maxInlineBytes")
        assert cap["default"] == handler_module.DEFAULT_MAX_INLINE_BYTES


@pytest.mark.skipif(
    not (_SOURCE.is_file() and _FIXTURE.is_file()),
    reason="the source assembler and its Meridian fixture are not in this checkout",
)
class TestParityWithTheSourceAssembler:
    """The port must group and vote identically to the assembler it came from.

    A drifted port is worse than none: it looks right and draws different scenes, so
    every boundary downstream moves for a reason nobody can see.
    """

    @staticmethod
    def _source() -> Any:
        import sys

        sys.path.insert(0, str(_SME / "lib"))
        import scene_assembly  # noqa: PLC0415

        return scene_assembly

    @staticmethod
    def _meridian_docs() -> tuple[dict[int, dict[str, Any]], dict[int, dict[str, Any]], list[int]]:
        """A deterministic pseudo-enrichment over the real 97-shot Meridian lane.

        Flags and attributes are derived from the shot id rather than randomised, so both
        implementations see byte-identical input and a divergence is the port's, not the
        fixture's. Shots 13 and 41 are deliberately LEFT OUT to exercise the gap rule on
        both sides.
        """
        with open(_FIXTURE, encoding="utf-8") as handle:
            raw = sorted(json.load(handle)["shots"], key=lambda s: s["shot_id"])
        shots_by_id = {
            int(s["shot_id"]): {
                "shot_id": int(s["shot_id"]),
                "start_time": float(s["start_time"]),
                "end_time": float(s["end_time"]),
            }
            for s in raw
        }
        ordered = sorted(shots_by_id)
        settings = ("street", "office", "loft", "office")
        times = ("day", "night", "day")
        moods = ("tense", "neutral")
        docs: dict[int, dict[str, Any]] = {}
        for shot_id in ordered:
            if shot_id in (13, 41):
                continue
            docs[shot_id] = {
                "shot_id": shot_id,
                # Every fifth shot plus a couple of primes: runs of varied length, and
                # two adjacent opens at 25/26 to exercise the empty-group guard.
                "starts_new_scene": shot_id % 5 == 0 or shot_id in (26, 61),
                "boundary_reason": "location_change",
                "description": f"Shot {shot_id}.",
                "setting": settings[shot_id % len(settings)],
                "time_of_day": times[shot_id % len(times)],
                "sentiment": moods[shot_id % len(moods)],
                "notable": [f"n{shot_id % 3}"],
                "brands": [{"name": f"b{shot_id % 4}", "where": str(shot_id)}],
                "named_entities": [],
            }
        return docs, shots_by_id, ordered

    def test_the_scenes_group_shot_for_shot(self) -> None:
        docs, shots_by_id, ordered = self._meridian_docs()
        mine = assemble_scenes(docs, shots_by_id, ordered)
        theirs = self._source().assemble_scenes(docs, shots_by_id, ordered)
        # strict: a different SCENE COUNT is itself a parity failure, and a lenient zip
        # would compare the common prefix and pass.
        assert len(mine) == len(theirs)
        for a, b in zip(mine, theirs, strict=True):
            assert a["start_shot_id"] == b["start_shot_id"]
            assert a["end_shot_id"] == b["end_shot_id"]
            assert a["shot_count"] == b["shot_count"]

    def test_the_gaps_land_on_the_same_scenes(self) -> None:
        docs, shots_by_id, ordered = self._meridian_docs()
        mine = assemble_scenes(docs, shots_by_id, ordered)
        theirs = self._source().assemble_scenes(docs, shots_by_id, ordered)
        assert [s["shots_gap"] for s in mine] == [s["shots_gap"] for s in theirs]
        assert sum(len(s["shots_gap"]) for s in mine) == 2

    def test_the_votes_match(self) -> None:
        docs, shots_by_id, ordered = self._meridian_docs()
        mine = assemble_scenes(docs, shots_by_id, ordered)
        theirs = self._source().assemble_scenes(docs, shots_by_id, ordered)
        for field in ("setting", "time_of_day", "sentiment"):
            assert [s[field] for s in mine] == [s[field] for s in theirs], field

    def test_the_unions_match(self) -> None:
        docs, shots_by_id, ordered = self._meridian_docs()
        mine = assemble_scenes(docs, shots_by_id, ordered)
        theirs = self._source().assemble_scenes(docs, shots_by_id, ordered)
        assert [s["notable"] for s in mine] == [s["notable"] for s in theirs]
        assert [s["brands"] for s in mine] == [s["brands"] for s in theirs]

    def test_the_times_match(self) -> None:
        docs, shots_by_id, ordered = self._meridian_docs()
        mine = assemble_scenes(docs, shots_by_id, ordered)
        theirs = self._source().assemble_scenes(docs, shots_by_id, ordered)
        assert [s["start_time"] for s in mine] == [s["start_time"] for s in theirs]
        assert [s["end_time"] for s in mine] == [s["end_time"] for s in theirs]

    def test_the_fixture_is_the_real_lane(self) -> None:
        """Guards the parity tests: a truncated fixture would make them vacuous."""
        _, shots_by_id, ordered = self._meridian_docs()
        assert len(ordered) == 97
        assert shots_by_id[ordered[-1]]["end_time"] > 700


def test_the_handler_has_no_provider_sdk_or_boto3_imports() -> None:
    """A pure fold over artifacts and S3 documents, both reached through the middleware's
    own helpers. Reaching for boto3 here would mean a second credential path and a second
    place tenant isolation has to be got right."""
    source = Path(handler_module.__file__).read_text()
    for forbidden in ("boto3", "bedrock", "anthropic", "import botocore"):
        assert forbidden not in source.lower(), forbidden


def named_cluster(
    cluster_id: str = "cl-0000",
    *,
    celebrity_id: str = "1JANE",
    name: str = "Jane Doe",
    intervals: list[list[float]] | None = None,
) -> dict[str, Any]:
    """A `face-name` 1.2.0 `named_clusters` row."""
    return {
        "cluster_id": cluster_id,
        "celebrity_id": celebrity_id,
        "name": name,
        "confidence": 0.99,
        "datapoints": 4,
        "screen_time_ms": 12000,
        "recurring": True,
        "intervals": [[2.0, 6.0]] if intervals is None else intervals,
    }


def person_lookup(
    *entries: tuple[str, str],
    key: str = "person",
    template: str = "rekognition:celebrity:{celebrity_id}",
) -> dict[str, Any]:
    """A `collect-entities` lookup bucket keyed exactly as that node keys it.

    It indexes on BOTH the rendered external id and the case-folded name
    (`identity = ext_value or name.casefold()`, plus a `setdefault` on the folded name),
    so a test that only seeded one of the two could pass while the join used the other.
    Both are seeded here, which is what makes the "keyed on the id, never the name" tests
    mean something.
    """
    bucket: dict[str, Any] = {}
    for celebrity_id, entity_id in entries:
        record = {"entity_id": entity_id, "name": "Jane Doe"}
        bucket[template.replace("{celebrity_id}", celebrity_id)] = record
        bucket["jane doe"] = record
    return {key: bucket}


class TestPresenceBeatsTheSpan:
    """The 1.4.0 correction: a scene's people come from WHEN they are on screen.

    `timeRange` on an appearance row is the cluster's BOUNDING span and always has been.
    Measured on a 719 s programme, one cluster declared 349 s for 22 s of footage (6.3%),
    two others 42.8% and 21.9%. Correlating three named actors to ten scenes by span gave
    21 scene-person links against 13 by real presence — 8 of 21 placed a person in
    footage they never appear in, and placed them plausibly, because the span is a real
    number computed from real tracks. It is simply the wrong measurement.
    """

    def _scenes(self) -> list[dict[str, Any]]:
        return [
            {"scene_index": 0, "start_time": 0.0, "end_time": 10.0},
            {"scene_index": 1, "start_time": 10.0, "end_time": 20.0},
            {"scene_index": 2, "start_time": 20.0, "end_time": 30.0},
        ]

    def test_presence_intervals_win_over_the_time_range(self) -> None:
        """The row spans 0-30 and the person is actually on screen only in scene 0."""
        rows = [appearance_row("p-1", 0.0, 30.0, intervals=[[1.0, 4.0]])]
        appearances, fallbacks = read_appearances(rows)
        assert appearances == [("p-1", [(1.0, 4.0)])]
        assert fallbacks == 0

    def test_the_span_would_have_claimed_all_three_scenes(self) -> None:
        """Stated as a contrast, not an abstraction: the SAME row, correlated both ways.
        This is the 21-versus-13 defect at the smallest scale that still shows it."""
        row = appearance_row("p-1", 0.0, 30.0, intervals=[[1.0, 4.0]])

        by_presence = self._scenes()
        correlate_people(by_presence, read_appearances([row])[0])
        assert [s["person_ids"] for s in by_presence] == [["p-1"], [], []]

        by_span = self._scenes()
        correlate_people(by_span, read_appearances([appearance_row("p-1", 0.0, 30.0)])[0])
        assert [s["person_ids"] for s in by_span] == [["p-1"], ["p-1"], ["p-1"]]

    def test_a_row_without_intervals_falls_back_to_the_span_and_is_COUNTED(self) -> None:
        """A `face-name` older than 1.2.0 omits the field, so the fallback is the normal
        path for an existing lane. The count is the only way a reader can tell a measured
        answer from an inferred one."""
        rows = [
            appearance_row("p-1", 0.0, 5.0),
            appearance_row("p-2", 0.0, 5.0, intervals=[[1.0, 2.0]]),
        ]
        appearances, fallbacks = read_appearances(rows)
        assert fallbacks == 1
        assert dict(appearances) == {"p-1": [(0.0, 5.0)], "p-2": [(1.0, 2.0)]}

    def test_an_empty_interval_list_is_a_fallback_not_an_absence_of_presence(self) -> None:
        """`presenceIntervals: []` cannot mean "present nowhere" on a row that exists, so
        it is treated as "not measured" and falls back — counted, like any other."""
        appearances, fallbacks = read_appearances([appearance_row("p-1", 0.0, 5.0, intervals=[])])
        assert appearances == [("p-1", [(0.0, 5.0)])]
        assert fallbacks == 1

    def test_malformed_intervals_are_skipped_not_fatal(self) -> None:
        """The artifact is DATA, not a contract this node can enforce, and one bad pair
        must not cost the asset its whole correlation."""
        rows = [
            appearance_row(
                "p-1",
                0.0,
                30.0,
                intervals=[[1.0, 4.0], "nonsense", [5.0], [9.0, 9.0], [20.0, 22.0]],
            )
        ]
        appearances, _ = read_appearances(rows)
        # `[9.0, 9.0]` is dropped rather than clamped: a zero-length presence contributes
        # nothing to an overlap, and clamping would invent a duration.
        assert appearances == [("p-1", [(1.0, 4.0), (20.0, 22.0)])]

    def test_fragmented_presence_sums_before_the_threshold_is_applied(self) -> None:
        """The ordering that matters. Real presence IS fragmented — 96 tracks merged to 69
        intervals on the reference programme — so a person genuinely on screen for three
        seconds of a scene can reach it in ten visits of under a second each.
        Thresholding per interval would discard every one of them and report the scene as
        empty, which is the answer the bounding span used to get right by accident."""
        scenes = self._scenes()
        visits = [[float(n), float(n) + 0.3] for n in range(10)]
        correlate_people(scenes, [("p-1", [tuple(v) for v in visits])], min_overlap_seconds=0.5)
        assert scenes[0]["person_ids"] == ["p-1"]
        assert scenes[0]["person_overlap_seconds"]["p-1"] == pytest.approx(3.0)

    def test_a_person_genuinely_below_the_threshold_is_still_excluded(self) -> None:
        """Summing must not become a way of admitting everybody."""
        scenes = self._scenes()
        correlate_people(scenes, [("p-1", [(0.0, 0.1), (2.0, 2.1)])], min_overlap_seconds=0.5)
        assert scenes[0]["person_ids"] == []


class TestTheInlineNamedClusterJoin:
    """`named_clusters` + `collect-entities`' lookup — a celebrity reaching a scene with
    no identity-overlay artifact, no `appearance-identify`, and no lane read."""

    def test_a_named_cluster_resolves_to_its_person_entity(self) -> None:
        appearances, counts = read_named_clusters(
            [named_cluster(intervals=[[2.0, 6.0]])],
            person_lookup(("1JANE", "ent-jane")),
            lookup_key="person",
            external_id_template="rekognition:celebrity:{celebrity_id}",
        )
        assert appearances == [("ent-jane", [(2.0, 6.0)])]
        assert counts == {
            "named_clusters_unresolved": 0,
            "named_clusters_without_intervals": 0,
            "named_clusters_only_on_screen": 0,
            "named_clusters_screen_excluded": 0,
        }

    def test_the_join_is_on_the_PROVIDER_ID_and_never_on_the_name(self) -> None:
        """Two spellings of one actor would be two people. The lookup here answers the
        folded name too — as the real one does — so a join that fell back to the name
        would pass this test unless the id is deliberately absent from the bucket."""
        lookup = person_lookup(("9OTHER", "ent-someone-else"))
        assert "jane doe" in lookup["person"]  # the name WOULD resolve
        appearances, counts = read_named_clusters(
            [named_cluster(celebrity_id="1JANE", name="Jane Doe")],
            lookup,
            lookup_key="person",
            external_id_template="rekognition:celebrity:{celebrity_id}",
        )
        assert appearances == []
        assert counts["named_clusters_unresolved"] == 1

    def test_a_vote_with_no_provider_id_is_unresolved_not_name_matched(self) -> None:
        """`face-name` lists a cluster whose vote carried no id with an EMPTY
        celebrity_id, precisely so this side can refuse it rather than mint on a name."""
        appearances, counts = read_named_clusters(
            [named_cluster(celebrity_id="")],
            person_lookup(("1JANE", "ent-jane")),
            lookup_key="person",
            external_id_template="rekognition:celebrity:{celebrity_id}",
        )
        assert appearances == []
        assert counts["named_clusters_unresolved"] == 1

    def test_a_template_mismatch_shows_up_as_every_cluster_unresolved(self) -> None:
        """The wiring fault this count exists for: it would otherwise look exactly like
        an asset with no celebrities in it."""
        _appearances, counts = read_named_clusters(
            [named_cluster(), named_cluster("cl-0001", celebrity_id="2JOHN")],
            person_lookup(("1JANE", "ent-jane"), ("2JOHN", "ent-john")),
            lookup_key="person",
            external_id_template="celebrity::{celebrity_id}",
        )
        assert counts["named_clusters_unresolved"] == 2

    def test_a_cluster_with_no_intervals_is_dropped_with_NO_span_fallback(self) -> None:
        """There is no span on this route, and that is deliberate: attributing a person to
        every scene because their intervals were missing is the failure the intervals
        exist to end, and it would be invisible."""
        appearances, counts = read_named_clusters(
            [named_cluster(intervals=[])],
            person_lookup(("1JANE", "ent-jane")),
            lookup_key="person",
            external_id_template="rekognition:celebrity:{celebrity_id}",
        )
        assert appearances == []
        assert counts["named_clusters_without_intervals"] == 1

    def test_a_missing_lookup_bucket_is_not_an_error(self) -> None:
        """`collect-entities` writes no bucket for a key no spec declares."""
        appearances, counts = read_named_clusters(
            [named_cluster()],
            {"interview": {}},
            lookup_key="person",
            external_id_template="rekognition:celebrity:{celebrity_id}",
        )
        assert appearances == []
        assert counts["named_clusters_unresolved"] == 1

    def test_nothing_at_all_is_an_empty_result_rather_than_a_crash(self) -> None:
        for named, lookup in (([], {}), (None, None), ("not a list", {"person": {}})):
            appearances, counts = read_named_clusters(
                named,
                lookup,
                lookup_key="person",
                external_id_template="rekognition:celebrity:{celebrity_id}",
            )
            assert appearances == []
            assert counts["named_clusters_unresolved"] == 0


class TestWhichRouteWins:
    def test_the_inline_route_takes_precedence_over_the_artifact(self) -> None:
        """A run that produced named clusters in THIS execution knows who is on screen
        and when; an artifact may be an older lane whose rows predate intervals."""
        _ctx, out = run(
            shots=even_shot_rows(4, seconds=5.0),
            windows=[[doc(0, starts=True), doc(1), doc(2), doc(3)]],
            appearances=[appearance_row("p-from-artifact", 0.0, 20.0)],
            namedClusters=[named_cluster(intervals=[[1.0, 4.0]])],
            entityLookup=person_lookup(("1JANE", "ent-jane")),
        )
        assert out["appearances_source"] == "named_clusters"
        assert out["scene_records"][0]["person_ids"] == ["ent-jane"]
        # The artifact was never opened, so nothing was correlated on a span.
        assert out["appearance_span_fallbacks"] == 0

    def test_the_artifact_route_still_works_on_its_own(self) -> None:
        _ctx, out = run(
            shots=even_shot_rows(4, seconds=5.0),
            windows=[[doc(0, starts=True), doc(1), doc(2), doc(3)]],
            appearances=[appearance_row("p-1", 0.0, 6.0)],
        )
        assert out["appearances_source"] == "artifact"
        assert out["scene_records"][0]["person_ids"] == ["p-1"]
        assert out["appearance_span_fallbacks"] == 1

    def test_neither_route_leaves_the_scenes_correct_and_nameless(self) -> None:
        _ctx, out = run(
            shots=even_shot_rows(4, seconds=5.0),
            windows=[[doc(0, starts=True), doc(1), doc(2), doc(3)]],
        )
        assert out["appearances_source"] == "none"
        assert out["scene_count"] == 1
        assert out["scene_records"][0]["person_ids"] == []
        assert out["scene_person_links"] == 0

    def test_the_inline_route_reaches_the_edge_writers_shape(self) -> None:
        """`materialize-entity-graph` walks `entityIdPath` INTO each element of `each`,
        so the scene -> person edge needs `people`, not `person_ids`."""
        _ctx, out = run(
            shots=even_shot_rows(4, seconds=5.0),
            windows=[[doc(0, starts=True), doc(1), doc(2), doc(3)]],
            namedClusters=[named_cluster(intervals=[[1.0, 4.0]])],
            entityLookup=person_lookup(("1JANE", "ent-jane")),
        )
        assert out["scene_records"][0]["people"] == [{"person_id": "ent-jane", "seconds": 3.0}]


# ---------------------------------------------------------------------------
# A face on a screen is not a participant
# ---------------------------------------------------------------------------


def _screened(
    *, intervals: list[list[float]], excluding: list[list[float]] | None, **kw: Any
) -> dict[str, Any]:
    """A `face-name` 1.4.0 row: `excluding=None` means the check did not cover it."""
    row = named_cluster(intervals=intervals, **kw)
    if excluding is not None:
        row["intervals_excluding_screens"] = excluding
        row["screen_track_ids"] = ["trk-1"] if excluding != intervals else []
    return row


def _join(rows: list[dict[str, Any]]):
    return read_named_clusters(
        rows,
        person_lookup(("1JANE", "ent-jane")),
        lookup_key="person",
        external_id_template="rekognition:celebrity:{celebrity_id}",
    )


class TestScreenExclusion:
    """Measured on the reference drama: a reporter seen only on a laptop and an actor
    seen only on a courtroom monitor were each listed as cast of a scene. `face-name`
    1.4.0 says which presence is a screen; this node correlates on the rest."""

    def test_the_presence_without_screens_is_what_is_correlated(self) -> None:
        appearances, counts = _join(
            [_screened(intervals=[[1.0, 4.0], [10.0, 12.0]], excluding=[[1.0, 4.0]])]
        )
        assert appearances == [("ent-jane", [(1.0, 4.0)])]
        assert counts["named_clusters_screen_excluded"] == 1

    def test_a_person_visible_only_on_a_screen_reaches_no_scene(self) -> None:
        """An EMPTY list is a measurement, not missing data."""
        appearances, counts = _join([_screened(intervals=[[10.0, 12.0]], excluding=[])])
        assert appearances == []
        assert counts["named_clusters_only_on_screen"] == 1
        assert counts["named_clusters_without_intervals"] == 0

    def test_an_absent_key_means_the_check_did_not_run(self) -> None:
        """A `face-name` 1.3 row: correlated on `intervals` exactly as before."""
        appearances, counts = _join([_screened(intervals=[[10.0, 12.0]], excluding=None)])
        assert appearances == [("ent-jane", [(10.0, 12.0)])]
        assert counts["named_clusters_only_on_screen"] == 0
        assert counts["named_clusters_screen_excluded"] == 0

    def test_no_screen_changes_nothing(self) -> None:
        appearances, counts = _join([_screened(intervals=[[1.0, 4.0]], excluding=[[1.0, 4.0]])])
        assert appearances == [("ent-jane", [(1.0, 4.0)])]
        assert counts["named_clusters_screen_excluded"] == 0

    def test_a_row_with_no_presence_at_all_is_still_without_intervals(self) -> None:
        _appearances, counts = _join([_screened(intervals=[], excluding=[])])
        assert counts["named_clusters_without_intervals"] == 1
        assert counts["named_clusters_only_on_screen"] == 0

    def test_end_to_end_the_screen_scene_loses_the_person_and_the_room_scene_keeps_them(
        self,
    ) -> None:
        """Scene 0 is 0-10 s, scene 1 is 10-20 s. The person is in the room in scene 0 and
        only on a screen in scene 1."""
        _ctx, out = run(
            shots=even_shot_rows(4, seconds=5.0),
            windows=[[doc(0, starts=True), doc(1), doc(2, starts=True), doc(3)]],
            namedClusters=[_screened(intervals=[[1.0, 4.0], [12.0, 16.0]], excluding=[[1.0, 4.0]])],
            entityLookup=person_lookup(("1JANE", "ent-jane")),
        )
        records = out["scene_records"]
        assert len(records) == 2
        assert records[0]["person_ids"] == ["ent-jane"]
        assert records[1]["person_ids"] == []

    def test_the_output_shape_is_unchanged(self) -> None:
        """A patch adds no output field: the counts go to the journal only."""
        _ctx, out = run(
            shots=even_shot_rows(4, seconds=5.0),
            windows=[[doc(0, starts=True), doc(1), doc(2), doc(3)]],
            namedClusters=[_screened(intervals=[[12.0, 16.0]], excluding=[])],
            entityLookup=person_lookup(("1JANE", "ent-jane")),
        )
        assert "named_clusters_only_on_screen" not in out
        assert "named_clusters_screen_excluded" not in out


# ---------------------------------------------------------------------------
# The widened false side
# ---------------------------------------------------------------------------
#
# `shot-window-enrichment-prompt` 1.3.0 replaces one generic `continues_previous` with
# four specific continuation reasons and adds `no_location_evidence`, and it removes
# `subject_change` from the enum entirely — it contradicted the prompt's own rule that a
# change of subject is not a boundary. This node must recognise all of them as the FALSE
# side, or a `starts_new_scene: true` paired with one stops being a detectable
# contradiction and silently opens a scene.


class TestTheWidenedFalseSide:
    @pytest.mark.parametrize(
        "reason",
        [
            "same_location",
            "continues_action",
            "reverse_angle",
            "insert_of_same_scene",
            "no_location_evidence",
        ],
    )
    def test_each_new_continuation_reason_loses_to_the_reason(self, reason: str) -> None:
        shots, ordered, _ = read_shot_lane(even_shot_rows(2))
        docs = {
            0: doc(0, starts=True, setting="office", boundary_reason="after_black"),
            1: doc(1, starts=True, setting="street", boundary_reason=reason),
        }
        # The flag says a scene opens; the reason says the shot continues. The reason is
        # the more specific statement, so this is ONE scene.
        assert len(assemble_scenes(docs, shots, ordered)) == 1, reason

    @pytest.mark.parametrize(
        "reason",
        [
            "same_location",
            "continues_action",
            "reverse_angle",
            "insert_of_same_scene",
            "no_location_evidence",
        ],
    )
    def test_each_new_reason_is_counted_as_a_repair(self, reason: str) -> None:
        """An override nobody can count is indistinguishable from the model having been
        right — the same argument the 1.6.0 repair makes for itself."""
        docs = {
            0: doc(0, starts=True, setting="office", boundary_reason="after_black"),
            1: doc(1, starts=True, setting="street", boundary_reason=reason),
        }
        assert pairing_repairs(docs) == [1], reason

    def test_no_location_evidence_is_not_read_as_asserted_continuity(self) -> None:
        """It is the prompt's rule 4 having a value to answer WITH. Before 1.3.0 a model
        that could not establish the place had to say `continues_previous`, asserting a
        continuity it had not observed; the two are different claims and only one of them
        is evidence about the place."""
        assert "no_location_evidence" in FALSE_SIDE_REASONS
        assert "no_location_evidence" not in WEAK_BOUNDARY_REASONS

    def test_the_strong_side_still_opens_scenes(self) -> None:
        """The widening must not swallow the true side. 1.3.0's additions there —
        new_line_of_action and graphics_boundary — are boundaries."""
        for reason in (
            "location_change",
            "time_change",
            "new_line_of_action",
            "graphics_boundary",
            "after_black",
        ):
            shots, ordered, _ = read_shot_lane(even_shot_rows(2))
            docs = {
                0: doc(0, starts=True, setting="office", boundary_reason="after_black"),
                1: doc(1, starts=True, setting="street", boundary_reason=reason),
            }
            assert len(assemble_scenes(docs, shots, ordered)) == 2, reason

    def test_subject_change_stays_readable_for_older_lanes(self) -> None:
        """1.3.0 removed it from the enum, but this node still reads lanes written by
        1.1.0-1.2.0, where it is 6 of the 17 scenes on the reference programme."""
        assert "subject_change" in WEAK_BOUNDARY_REASONS


# ---------------------------------------------------------------------------
# The transcript reason
# ---------------------------------------------------------------------------
#
# `shot-window-enrichment-prompt` 1.4.0 hands the model the speech heard over the window
# and adds ONE reason for it, on the false side: `continues_conversation`. It is the first
# reason grounded in something other than the pictures — a sentence running across a cut is
# direct evidence the action did not stop, which no framing can settle.


class TestTheTranscriptReason:
    def test_a_conversation_that_continues_loses_to_the_reason(self) -> None:
        """The flag says a scene opens; the transcript says the exchange did not stop. The
        reason is the more specific statement, so this is ONE scene."""
        shots, ordered, _ = read_shot_lane(even_shot_rows(2))
        docs = {
            0: doc(0, starts=True, setting="office", boundary_reason="after_black"),
            1: doc(1, starts=True, setting="street", boundary_reason="continues_conversation"),
        }
        assert len(assemble_scenes(docs, shots, ordered)) == 1

    def test_it_is_counted_as_a_repair(self) -> None:
        docs = {
            0: doc(0, starts=True, setting="office", boundary_reason="after_black"),
            1: doc(1, starts=True, setting="street", boundary_reason="continues_conversation"),
        }
        assert pairing_repairs(docs) == [1]

    def test_a_correctly_paired_continuation_is_untouched(self) -> None:
        docs = {
            0: doc(0, starts=True, boundary_reason="location_change"),
            1: doc(1, starts=False, boundary_reason="continues_conversation"),
        }
        assert pairing_repairs(docs) == []

    def test_the_reason_is_on_the_false_side_and_is_not_a_weak_boundary(self) -> None:
        """Membership in FALSE_SIDE_REASONS is what makes the contradiction detectable at
        all; an omitted member does not fail, it silently opens a scene. WEAK is a
        different mechanism — it absorbs a boundary the model MEANT, and this reason
        denies one outright."""
        assert "continues_conversation" in FALSE_SIDE_REASONS
        assert "continues_conversation" not in WEAK_BOUNDARY_REASONS

    def test_there_is_no_true_side_transcript_reason(self) -> None:
        """Deliberate, and the reason it is worth asserting: a `new_conversation` repeats
        the `subject_change` defect 1.3.0 removed. A change of topic or speaker is true of
        most cuts inside one scene, so a model offered it would reach for it in exactly
        the case where it cannot name a place or a time — the case the answer should be
        false. The true-side readings a transcript supports are `time_change` and
        `new_line_of_action`, both already more specific."""
        assert "new_conversation" not in FALSE_SIDE_REASONS
        assert "new_conversation" not in WEAK_BOUNDARY_REASONS
        prompt_body = (
            Path(__file__).resolve().parents[4]
            / "templates"
            / "resources"
            / "prompts"
            / "shot-window-enrichment-prompt"
            / "1.4.0"
            / "body.yaml"
        )
        if prompt_body.is_file():
            assert "new_conversation" not in prompt_body.read_text()

    def test_every_false_reason_the_prompt_offers_is_recognised_here(self) -> None:
        """The coupling that has to hold on every enum change. The prompt partitions its
        enum and tells the model to pick the reason first; this node is the only thing
        that resolves a crossed pair. A value the prompt can return and this set does not
        hold stops being a contradiction and silently opens a scene."""
        import yaml

        prompt_body = (
            Path(__file__).resolve().parents[4]
            / "templates"
            / "resources"
            / "prompts"
            / "shot-window-enrichment-prompt"
            / "1.4.0"
            / "body.yaml"
        )
        if not prompt_body.is_file():
            pytest.skip("the prompt artifact is not in this checkout")
        body = yaml.safe_load(prompt_body.read_text())
        schema = body["draft"]["outputContract"]["jsonSchema"]
        reason = schema["properties"]["shots"]["items"]["properties"]["boundary_reason"]
        # The prompt's own system text is the authority on which group each value is in.
        false_side = {
            "same_location",
            "continues_action",
            "reverse_angle",
            "insert_of_same_scene",
            "continues_conversation",
            "continues_previous",
            "intercut_return",
            "no_location_evidence",
        }
        assert false_side <= set(reason["enum"]), "the prompt dropped a false-side value"
        assert false_side <= FALSE_SIDE_REASONS, sorted(false_side - FALSE_SIDE_REASONS)
        # And nothing on the TRUE side may leak in: that would absorb real boundaries.
        true_side = {
            "location_change",
            "time_change",
            "new_line_of_action",
            "graphics_boundary",
            "after_black",
        }
        assert not (true_side & FALSE_SIDE_REASONS)
        assert set(reason["enum"]) == false_side | true_side


# ---------------------------------------------------------------------------
# Node 1.2.0: the window-edge and similarity rules
# ---------------------------------------------------------------------------


def centroid(shot_id: int, vector: list[float]) -> dict[str, Any]:
    """A `shot-detect` centroid row: the vector beside its shotIndex in metadata."""
    return {"vector": vector, "metadata": {"shotIndex": shot_id, "kind": "shot_centroid"}}


SAME = [1.0, 0.0]
OTHER = [0.0, 1.0]


class TestTheWindowEdgeRule:
    def test_a_repeated_place_on_a_windows_first_shot_is_absorbed(self) -> None:
        """The seam case: the first shot a window had to answer says the place changed
        and then names the place the shot before it was already in."""
        docs = {
            0: doc(0, starts=True, setting="office", boundary_reason="after_black"),
            1: doc(1, setting="office"),
            2: doc(2, starts=True, setting="office", boundary_reason="location_change"),
            3: doc(3, setting="office"),
        }
        groups, absorbed = merge_at_window_edges([[0, 1], [2, 3]], docs, [0, 1, 2, 3], {0, 2})
        assert groups == [[0, 1, 2, 3]]
        assert absorbed == [2]

    def test_the_same_answer_off_the_seam_still_cuts(self) -> None:
        """Everywhere else the withdrawn label-equality rule stays withdrawn: two places
        can share a label, and only the seam explains the repeat."""
        docs = {
            0: doc(0, starts=True, setting="city_street", boundary_reason="after_black"),
            1: doc(1, starts=True, setting="city_street", boundary_reason="location_change"),
        }
        groups, absorbed = merge_at_window_edges([[0], [1]], docs, [0, 1], {0})
        assert groups == [[0], [1]]
        assert absorbed == []

    def test_a_real_place_change_on_the_seam_still_cuts(self) -> None:
        docs = {
            0: doc(0, starts=True, setting="office", boundary_reason="after_black"),
            1: doc(1, starts=True, setting="bedroom", boundary_reason="location_change"),
        }
        groups, _ = merge_at_window_edges([[0], [1]], docs, [0, 1], {0, 1})
        assert groups == [[0], [1]]

    def test_only_a_place_claim_is_overridden(self) -> None:
        """A black frame, a graphic, a time skip or a new line of action do not claim a
        place, so a repeated label says nothing against them."""
        for reason in ("after_black", "graphics_boundary", "time_change", "new_line_of_action"):
            docs = {
                0: doc(0, starts=True, setting="office", boundary_reason="after_black"),
                1: doc(1, starts=True, setting="office", boundary_reason=reason),
            }
            groups, _ = merge_at_window_edges([[0], [1]], docs, [0, 1], {0, 1})
            assert groups == [[0], [1]], reason

    def test_an_unreported_shot_before_the_seam_is_not_evidence(self) -> None:
        """No answer for the shot before means no repeat to observe."""
        docs = {
            0: doc(0, starts=True, setting="office", boundary_reason="after_black"),
            2: doc(2, starts=True, setting="office", boundary_reason="location_change"),
        }
        groups, _ = merge_at_window_edges([[0, 1], [2]], docs, [0, 1, 2], {0, 2})
        assert groups == [[0, 1], [2]]

    def test_the_handler_reads_the_starts_from_the_analyzer_echo(self) -> None:
        window_a = [
            doc(0, starts=True, boundary_reason="after_black"),
            doc(1),
        ]
        window_b = [doc(2, starts=True, boundary_reason="location_change"), doc(3)]
        _, data = run(
            shots=even_shot_rows(4),
            windows=[window_a, window_b],
            required=[[0, 1], [2, 3]],
        )
        assert data["merge_at_window_edge"] is True
        assert data["window_start_count"] == 2
        assert data["scene_count"] == 1
        assert data["window_edge_absorbed_count"] == 1
        assert data["absorbed_boundaries_by_rule"]["window_edge"] == [2]
        assert data["scene_records"][0]["absorbed_boundaries"] == [2]

    def test_without_the_echo_the_rule_does_not_guess(self) -> None:
        """An analyzer that does not echo its required shots leaves the starts unknown,
        and the first shot of the returned documents is not a substitute: a window whose
        first shot went unreported still began there."""
        _, data = run(
            shots=even_shot_rows(4),
            windows=[
                [doc(0, starts=True, boundary_reason="after_black"), doc(1)],
                [doc(2, starts=True, boundary_reason="location_change"), doc(3)],
            ],
        )
        assert data["merge_at_window_edge"] is False
        assert data["window_start_count"] == 0
        assert data["scene_count"] == 2

    def test_it_can_be_switched_off_with_text(self) -> None:
        """A pipeline variable arrives as text, and `bool("false")` is True."""
        _, data = run(
            shots=even_shot_rows(4),
            windows=[
                [doc(0, starts=True, boundary_reason="after_black"), doc(1)],
                [doc(2, starts=True, boundary_reason="location_change"), doc(3)],
            ],
            required=[[0, 1], [2, 3]],
            mergeAtWindowEdge="false",
        )
        assert data["merge_at_window_edge"] is False
        assert data["scene_count"] == 2

    def test_an_unread_windows_start_is_recovered_from_its_input(self) -> None:
        s3 = FakeS3()
        s3.documents[MANIFEST_URI] = manifest(2)
        s3.documents[f"s3://{BUCKET}/map/chunks/0/output.json"] = chunk_document(
            [doc(0, starts=True), doc(1)], required=[0, 1]
        )
        uri, document = chunk_input(1, [2, 3])
        s3.documents[uri] = document
        ctx = _ctx({}, s3)
        _, fan_out = read_window_documents(ctx, MANIFEST_URI, max_unread_percent=100)
        assert fan_out["window_start_shot_ids"] == [0, 2]


class TestTheSimilarityRule:
    @staticmethod
    def _docs(*reasons: str) -> dict[int, dict[str, Any]]:
        """One shot per group, every one opening a scene, each with the given reason."""
        return {
            i: doc(i, starts=True, setting=f"place_{i}", boundary_reason=reason)
            for i, reason in enumerate(reasons)
        }

    def test_a_cut_between_two_alike_set_ups_is_absorbed(self) -> None:
        docs = self._docs("after_black", "location_change")
        cents = {0: SAME, 1: SAME}
        groups, absorbed = merge_similar_boundaries([[0], [1]], docs, cents, threshold=0.7)
        assert groups == [[0, 1]]
        assert absorbed == [1]

    def test_unlike_set_ups_still_cut(self) -> None:
        docs = self._docs("after_black", "location_change")
        groups, _ = merge_similar_boundaries([[0], [1]], docs, {0: SAME, 1: OTHER}, threshold=0.7)
        assert groups == [[0], [1]]

    def test_the_threshold_is_inclusive_and_strict_below(self) -> None:
        """cos([1, 1], [1, 0]) is 0.7071."""
        docs = self._docs("after_black", "location_change")
        half = read_centroids([centroid(0, SAME), centroid(1, [1.0, 1.0])])
        merged, _ = merge_similar_boundaries([[0], [1]], docs, half, threshold=0.70)
        kept, _ = merge_similar_boundaries([[0], [1]], docs, half, threshold=0.71)
        assert merged == [[0, 1]]
        assert kept == [[0], [1]]

    def test_an_edit_boundary_is_never_absorbed_however_alike(self) -> None:
        """A black frame, a graphic or a time skip is what makes a cut back to the same
        set-up a new scene, and a picture comparison cannot argue against it."""
        for reason in sorted(SIMILARITY_PROTECTED_REASONS):
            docs = self._docs("location_change", reason)
            groups, _ = merge_similar_boundaries(
                [[0], [1]], docs, {0: SAME, 1: SAME}, threshold=0.1
            )
            assert groups == [[0], [1]], reason

    def test_the_protected_set_is_the_edit_reasons_of_the_prompt(self) -> None:
        assert {"after_black", "graphics_boundary", "time_change"} == SIMILARITY_PROTECTED_REASONS

    def test_it_compares_against_the_scene_accumulated_so_far(self) -> None:
        """A split in three comes back as one: after the first merge the third part is
        compared with the END of the merged scene, which is the second part."""
        docs = self._docs("after_black", "location_change", "location_change")
        cents = {0: SAME, 1: [0.8, 0.6], 2: [0.0, 1.0]}
        # 1 is like 0 (0.8); 2 is like 1 (0.6) but not like 0 (0.0).
        groups, absorbed = merge_similar_boundaries(
            [[0], [1], [2]], docs, cents, threshold=0.6, lookback=1
        )
        assert groups == [[0, 1, 2]]
        assert absorbed == [1, 2]

    def test_the_look_back_bounds_how_far_into_the_scene_it_reaches(self) -> None:
        """A new scene can resemble a set-up from early in the previous one; 4 shots
        beat 8 at every threshold measured."""
        docs = {
            0: doc(0, starts=True, boundary_reason="after_black"),
            1: doc(1),
            2: doc(2),
            3: doc(3, starts=True, boundary_reason="location_change"),
        }
        cents = {0: SAME, 1: OTHER, 2: OTHER, 3: SAME}
        near, _ = merge_similar_boundaries([[0, 1, 2], [3]], docs, cents, threshold=0.7, lookback=2)
        far, _ = merge_similar_boundaries([[0, 1, 2], [3]], docs, cents, threshold=0.7, lookback=3)
        assert near == [[0, 1, 2], [3]]
        assert far == [[0, 1, 2, 3]]

    def test_only_the_openers_first_two_shots_compare(self) -> None:
        docs = {
            0: doc(0, starts=True, boundary_reason="after_black"),
            1: doc(1, starts=True, boundary_reason="location_change"),
            2: doc(2),
            3: doc(3),
        }
        cents = {0: SAME, 1: OTHER, 2: OTHER, 3: SAME}
        groups, _ = merge_similar_boundaries([[0], [1, 2, 3]], docs, cents, threshold=0.7)
        assert groups == [[0], [1, 2, 3]]

    def test_no_centroid_is_no_evidence(self) -> None:
        """'Could not compare' must never read as 'alike'."""
        assert best_similarity([1], [0], {0: SAME}) is None
        docs = self._docs("after_black", "location_change")
        groups, _ = merge_similar_boundaries([[0], [1]], docs, {0: SAME}, threshold=0.1)
        assert groups == [[0], [1]]

    def test_the_rules_run_weak_then_edge_then_similarity(self) -> None:
        docs = {
            0: doc(0, starts=True, setting="title_card", boundary_reason="after_black"),
            1: doc(1, starts=True, setting="title_card", boundary_reason="subject_change"),
            2: doc(2, starts=True, setting="title_card", boundary_reason="location_change"),
            3: doc(3, starts=True, setting="office", boundary_reason="location_change"),
        }
        groups, by_rule = group_shots(
            docs,
            [0, 1, 2, 3],
            window_starts={0, 2},
            centroids={0: OTHER, 1: OTHER, 2: SAME, 3: SAME},
            similarity_threshold=0.7,
        )
        assert groups == [[0, 1, 2, 3]]
        assert by_rule == {"weak": [1], "window_edge": [2], "similarity": [3]}

    def test_with_both_new_rules_off_the_grouping_is_1_1_3s(self) -> None:
        shots, ordered, _ = read_shot_lane(even_shot_rows(3))
        docs = self._docs("after_black", "location_change", "location_change")
        assert [s["shot_ids"] for s in assemble_scenes(docs, shots, ordered)] == [[0], [1], [2]]
        same = assemble_scenes(
            docs, shots, ordered, centroids={0: SAME, 1: SAME, 2: SAME}, similarity_threshold=0
        )
        assert len(same) == 3


class TestReadingTheCentroids:
    def test_vectors_come_back_unit_length_by_shot_id(self) -> None:
        cents = read_centroids([centroid(4, [3.0, 4.0]), centroid(5, [0.0, 2.0])])
        assert cents == {4: [0.6, 0.8], 5: [0.0, 1.0]}

    def test_a_row_with_nothing_to_compare_is_skipped(self) -> None:
        cents = read_centroids(
            [
                centroid(1, [0.0, 0.0]),
                {"vector": [1.0, 0.0], "metadata": {}},
                {"metadata": {"shotIndex": 2}},
                "not a row",
            ]
        )
        assert cents == {}

    def test_two_embedding_spaces_in_one_artifact_are_refused(self) -> None:
        with pytest.raises(AssembleScenesError, match="mixes two embedding spaces"):
            read_centroids([centroid(0, [1.0, 0.0]), centroid(1, [1.0, 0.0, 0.0])])


class TestTheSimilarityRuleThroughTheHandler:
    WINDOWS = [
        [
            doc(0, starts=True, boundary_reason="after_black"),
            doc(1),
            doc(2, starts=True, setting="bedroom", boundary_reason="location_change"),
            doc(3, setting="bedroom"),
        ]
    ]
    CENTROIDS = [centroid(0, SAME), centroid(1, SAME), centroid(2, SAME), centroid(3, OTHER)]

    def test_wired_centroids_absorb_and_say_so(self) -> None:
        _, data = run(shots=even_shot_rows(4), windows=self.WINDOWS, centroid_rows=self.CENTROIDS)
        assert data["similarity_merge"] is True
        assert data["centroids_read"] == 4
        assert data["similarity_merge_threshold"] == pytest.approx(0.7)
        assert data["similarity_lookback_shots"] == 4
        assert data["scene_count"] == 1
        assert data["similarity_absorbed_count"] == 1
        assert data["absorbed_boundary_count"] == 1
        assert data["absorbed_boundaries_by_rule"]["similarity"] == [2]

    def test_unwired_centroids_leave_the_grouping_as_it_was(self) -> None:
        _, data = run(shots=even_shot_rows(4), windows=self.WINDOWS)
        assert data["similarity_merge"] is False
        assert data["centroids_read"] == 0
        assert data["scene_count"] == 2

    def test_a_zero_threshold_turns_it_off(self) -> None:
        _, data = run(
            shots=even_shot_rows(4),
            windows=self.WINDOWS,
            centroid_rows=self.CENTROIDS,
            similarityMergeThreshold="0",
        )
        assert data["similarity_merge"] is False
        assert data["scene_count"] == 2

    def test_a_threshold_outside_cosine_range_is_refused(self) -> None:
        with pytest.raises(AssembleScenesError, match="similarityMergeThreshold"):
            run(
                shots=even_shot_rows(4),
                windows=self.WINDOWS,
                centroid_rows=self.CENTROIDS,
                similarityMergeThreshold=1.5,
            )

    def test_a_zero_look_back_is_refused(self) -> None:
        with pytest.raises(AssembleScenesError, match="similarityLookbackShots"):
            run(
                shots=even_shot_rows(4),
                windows=self.WINDOWS,
                centroid_rows=self.CENTROIDS,
                similarityLookbackShots=0,
            )

    def test_centroids_of_another_shot_lane_are_refused(self) -> None:
        with pytest.raises(AssembleScenesError, match="different shot lane"):
            run(
                shots=even_shot_rows(4),
                windows=self.WINDOWS,
                centroid_rows=[*self.CENTROIDS, centroid(99, SAME)],
            )

    def test_an_unresolved_centroids_placeholder_is_named(self) -> None:
        with pytest.raises(AssembleScenesError, match="literal placeholder"):
            run(
                shots=even_shot_rows(4),
                windows=self.WINDOWS,
                centroids="{{nodes.shot_detect.output.centroids}}",
            )


class TestTheNewDefaultsAgreeWithTheManifest:
    def _parameter(self, name: str) -> dict[str, Any]:
        manifest_doc = json.loads(
            (Path(__file__).resolve().parents[1] / "node-manifest.json").read_text()
        )
        return next(p for p in manifest_doc["parameters"] if p["name"] == name)

    def test_threshold(self) -> None:
        assert (
            self._parameter("similarityMergeThreshold")["default"]
            == handler_module.DEFAULT_SIMILARITY_MERGE_THRESHOLD
        )

    def test_look_back(self) -> None:
        assert (
            self._parameter("similarityLookbackShots")["default"]
            == handler_module.DEFAULT_SIMILARITY_LOOKBACK_SHOTS
        )

    def test_window_edge(self) -> None:
        assert self._parameter("mergeAtWindowEdge")["default"] is True
