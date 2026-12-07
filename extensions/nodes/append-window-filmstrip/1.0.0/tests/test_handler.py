"""append-window-filmstrip: window frames into the hour's managed filmstrip, and the seal.

S3 is moto, driven through the real ``S3Helpers`` (the staged write, the copy to the
Derived key, the pending tag). The Asset Service is a fake behind the real
``AssetAccessor`` and ``ctx.http``, deciding created / reaffirmed / superseded on the
components' content hashes the way ``representation_service`` does, so what is asserted
is the body the node actually sends. ffmpeg is a fake that writes one small JPEG per
output; one test runs the real binary on the split filter graph when it is installed.
"""

from __future__ import annotations

import ast
import json
import logging
import pathlib
import subprocess
from dataclasses import dataclass, field
from typing import Any

import boto3
import handler as h
import pytest
from botocore.exceptions import ClientError
from medialake_node_core.locations import MANAGED_DERIVED, StorageRoots
from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest
from moto import mock_aws
from node_middleware import (
    AssetAccessor,
    NodeContext,
    NodeInput,
    NodePermanentError,
    NodeTransientError,
    S3Helpers,
)

REGION = "us-east-1"
TENANT = "t-1"
PIPELINE = "p-1"
EXECUTION = "e-1"
EXEC_PREFIX = f"executions/{TENANT}/{PIPELINE}/{EXECUTION}/"
DATA_BUCKET = "pipeline-data"
DERIVED_BUCKET = "derived"
API = "https://api.example.test"
HOUR = "01a1431f51d3_d078d073925a"
CLIP_KEY = f"{EXEC_PREFIX}nodes/n_fetch/artifacts/clip.mp4"
CLIP_URI = f"s3://{DATA_BUCKET}/{CLIP_KEY}"
_ROOT = pathlib.Path(__file__).resolve().parents[1]
MANIFEST = load_manifest(_ROOT / "node-manifest.json")
REP = h.filmstrip_representation_id(TENANT, HOUR)
BASE = h.representation_base(TENANT, HOUR, REP)

#: The repository's lost-race message (``backend/src/assets/infra/repositories.py``,
#: ``WriteConflict`` in ``put_representation_version``), as the shared handler answers it.
RACE_MESSAGE = (
    f"representation {REP} changed concurrently before version 2 could be claimed; "
    "retry registration"
)


# ---------------------------------------------------------------------------
# The Asset Service
# ---------------------------------------------------------------------------


@dataclass
class Resp:
    status_code: int
    body: dict[str, Any]

    def json(self) -> dict[str, Any]:
        return self.body


def _camel(value: Any) -> Any:
    """``to_camel_case_dict``'s effect: every dict key snake → camel, recursively."""
    if isinstance(value, list):
        return [_camel(v) for v in value]
    if isinstance(value, dict):
        out = {}
        for key, v in value.items():
            head, *rest = str(key).split("_")
            out[head + "".join(p[:1].upper() + p[1:] for p in rest)] = _camel(v)
        return out
    return value


class FakeAssetService:
    """``GET /v1/assets/{id}`` (lifecycle + representations) and the register route."""

    def __init__(self) -> None:
        self.reps: list[dict[str, Any]] = []
        self.state = "active"
        self.missing = False
        self.gets: list[str] = []
        self.registrations: list[dict[str, Any]] = []
        #: Answers the register route gives before it accepts: ``(status, message)``.
        self.failures: list[tuple[int, str]] = []
        #: Lifecycle state to switch to when a failure is served.
        self.state_after_failure: str | None = None

    def get(self, url: str, **_kw: Any) -> Resp:
        self.gets.append(url)
        if self.missing:
            return Resp(404, {"error": {"message": "not found"}})
        return Resp(
            200,
            {
                "data": {
                    "assetId": HOUR,
                    "lifecycle": {"state": self.state},
                    # The route's json_response camel-cases the whole payload, technical
                    # included (get_asset.py, api_helpers.to_camel_case_dict).
                    "representations": _camel(json.loads(json.dumps(self.reps))),
                }
            },
        )

    def post(self, url: str, json: dict[str, Any] | None = None, **_kw: Any) -> Resp:
        assert json is not None
        assert url == f"{API}/v1/assets/{HOUR}/representations"
        self.registrations.append(json)
        if self.failures:
            status, message = self.failures.pop(0)
            if self.state_after_failure:
                self.state = self.state_after_failure
            return Resp(status, {"error": {"message": message}})
        rep_id = json["representationId"]
        incoming = [c.get("contentHash") for c in json["components"]]
        current = next((r for r in self.reps if r["representationId"] == rep_id), None)
        created, superseded = current is None, None
        if current is None:
            current = {
                "representationId": rep_id,
                "_n": 1,
                "versionId": "ver-1",
                "currentVersionId": "ver-1",
            }
            self.reps.append(current)
        elif [c.get("contentHash") for c in current["components"]] != incoming:
            superseded = current["versionId"]
            current["_n"] += 1
            current["versionId"] = f"ver-{current['_n']}"
            current["currentVersionId"] = current["versionId"]
        current.update(
            {
                "purposes": list(json["purposes"]),
                "structure": json["structure"],
                "technical": dict(json["technical"]),
                "components": [
                    {
                        "role": c["role"],
                        "kind": c["kind"],
                        "contentHash": c["contentHash"],
                        "locations": [dict(loc) for loc in c["locations"]],
                    }
                    for c in json["components"]
                ],
            }
        )
        return Resp(
            201,
            {
                "data": {
                    "assetId": HOUR,
                    "representationId": rep_id,
                    "versionId": current["versionId"],
                    "created": created,
                    "supersededFrom": superseded,
                }
            },
        )


# ---------------------------------------------------------------------------
# The world
# ---------------------------------------------------------------------------


@dataclass
class World:
    s3: Any
    service: FakeAssetService
    ffmpeg_calls: list[list[str]] = field(default_factory=list)
    #: Clip seconds at which the fake ffmpeg fails.
    holes: set[float] = field(default_factory=set)

    def ctx(self, config: dict[str, Any]) -> NodeContext:
        ctx = NodeContext(
            pipeline_id=PIPELINE,
            execution_id=EXECUTION,
            correlation_id="c-1",
            tenant_id=TENANT,
            node_id="append-window-filmstrip",
            instance_id="n_filmstrip",
            version="1.1.2",
            config=config,
            s3=S3Helpers(
                bucket=DATA_BUCKET,
                tenant_id=TENANT,
                pipeline_id=PIPELINE,
                execution_id=EXECUTION,
                correlation_id="c-1",
                s3_client=self.s3,
                execution_prefix=EXEC_PREFIX,
            ),
            logger=logging.getLogger("append-window-filmstrip-test"),
            data_bucket=DATA_BUCKET,
            execution_prefix=EXEC_PREFIX,
            derived_bucket=DERIVED_BUCKET,
        )
        ctx.assets = AssetAccessor(
            content_bucket="content",
            tenant_id=TENANT,
            s3_client=self.s3,
            http_client=self.service,
            asset_service_url=API,
            storage_roots=StorageRoots(buckets={MANAGED_DERIVED: DERIVED_BUCKET}),
        )
        ctx.http = self.service
        return ctx

    def run(self, config: dict[str, Any], data: dict[str, Any] | None = None) -> Any:
        out = h.handler.__wrapped__(self.ctx(config), NodeInput(data=data or {}))
        assert_output_matches_manifest(out.data, MANIFEST)
        return out

    def keys(self, prefix: str = "") -> list[str]:
        paginator = self.s3.get_paginator("list_objects_v2")
        return sorted(
            o["Key"]
            for page in paginator.paginate(Bucket=DERIVED_BUCKET, Prefix=BASE + prefix)
            for o in page.get("Contents") or []
        )

    def tags(self, key: str) -> list[dict[str, str]]:
        return self.s3.get_object_tagging(Bucket=DERIVED_BUCKET, Key=key)["TagSet"]

    def put_frame(self, size: str, t_ms: int, body: bytes = b"\xff\xd8old") -> str:
        key = f"{BASE}{size}/{t_ms:08d}.jpg"
        self.s3.put_object(Bucket=DERIVED_BUCKET, Key=key, Body=body)
        return key

    def read(self, uri: str) -> bytes:
        bucket, _, key = uri.removeprefix("s3://").partition("/")
        return self.s3.get_object(Bucket=bucket, Key=key)["Body"].read()


@pytest.fixture
def world(monkeypatch) -> World:
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    monkeypatch.setenv("ASSET_SERVICE_URL", API)
    monkeypatch.setattr(h, "_sleep", lambda _s: None)
    with mock_aws():
        s3 = boto3.client("s3", region_name=REGION)
        s3.create_bucket(Bucket=DATA_BUCKET)
        s3.create_bucket(Bucket=DERIVED_BUCKET)
        s3.put_object(Bucket=DATA_BUCKET, Key=CLIP_KEY, Body=b"CLIP")
        w = World(s3=s3, service=FakeAssetService())

        def _fake_run(args: list[str]) -> subprocess.CompletedProcess:
            w.ffmpeg_calls.append(args)
            seconds = float(args[args.index("-ss") + 1])
            if round(seconds, 3) in w.holes:
                return subprocess.CompletedProcess(args, 1, "", "hole")
            for i, arg in enumerate(args):
                if arg == "-q:v":
                    with open(args[i + 2], "wb") as fh:
                        fh.write(b"\xff\xd8" + f"{seconds:.3f}{args[i - 3]}".encode())
            return subprocess.CompletedProcess(args, 0, "", "")

        monkeypatch.setattr(h, "_load_ffmpeg_exe", lambda: "/fake/ffmpeg")
        monkeypatch.setattr(h, "_run_ffmpeg", _fake_run)
        yield w


def _window(**overrides: Any) -> dict[str, Any]:
    """The filmstrip pipeline's wiring for window 3 of an hour, resolved."""
    return {
        "mode": "window",
        "assetId": HOUR,
        "clipUri": CLIP_URI,
        "clipOffsetSeconds": 180.0,
        "clipDurationSeconds": 60.0,
        "sliceStartSeconds": 180.0,
        "sliceEndSeconds": 240.0,
        "intervalSeconds": 2,
        "frameSizes": h.DEFAULT_FRAME_SIZES,
        **overrides,
    }


def _registered_locations(service: FakeAssetService) -> list[dict[str, Any]]:
    return [
        loc for body in service.registrations for c in body["components"] for loc in c["locations"]
    ]


# ---------------------------------------------------------------------------
# Pure: grid, index, hashes, sizes
# ---------------------------------------------------------------------------


class TestGrid:
    def test_aligned_to_the_hours_time_zero(self):
        assert h.frame_grid(181.0, 189.0, 2) == [182000, 184000, 186000, 188000]

    def test_the_pieces_of_a_straddling_window_tile_the_whole(self):
        whole = h.frame_grid(3590.0, 3650.0, 2)
        pieces = h.frame_grid(3590.0, 3600.0, 2) + h.frame_grid(3600.0, 3650.0, 2)
        assert pieces == whole
        assert 3600000 in h.frame_grid(3600.0, 3650.0, 2)
        assert 3600000 not in h.frame_grid(3590.0, 3600.0, 2)

    def test_fractional_interval_is_exact_in_milliseconds(self):
        assert h.frame_grid(0.0, 5.0, 1.5) == [0, 1500, 3000, 4500]


class TestIndex:
    def test_one_cue_per_frame_with_gaps_and_the_last_cue(self):
        vtt = h.build_index_vtt([4000, 0, 2000, 10000], 2, "scrub")
        assert vtt == (
            "WEBVTT\n\n"
            "1\n00:00:00.000 --> 00:00:02.000\nscrub/00000000.jpg\n\n"
            "2\n00:00:02.000 --> 00:00:04.000\nscrub/00002000.jpg\n\n"
            "3\n00:00:04.000 --> 00:00:06.000\nscrub/00004000.jpg\n\n"
            "4\n00:00:10.000 --> 00:00:12.000\nscrub/00010000.jpg\n\n"
        )

    def test_a_cue_ends_at_the_next_frame_when_closer_than_the_interval(self):
        vtt = h.build_index_vtt([0, 1000], 2, "scrub")
        assert "00:00:00.000 --> 00:00:01.000" in vtt

    def test_hour_long_timestamps(self):
        assert h.format_vtt_timestamp(3_599_000) == "00:59:59.000"
        assert h.format_vtt_timestamp(3_600_000) == "01:00:00.000"

    def test_listing_hash_is_stable_under_listing_order(self):
        a = [{"key": "k/1.jpg", "etag": "e1"}, {"key": "k/2.jpg", "etag": "e2"}]
        assert h.listing_hash(a) == h.listing_hash(list(reversed(a)))
        assert h.listing_hash(a) != h.listing_hash(a[:1])


class TestFrameSizes:
    def test_defaults_put_the_scrub_size_first(self):
        sizes = h.parse_frame_sizes(None)
        assert [s["name"] for s in sizes] == ["scrub", "ocr"]
        assert sizes[1]["crop_fraction"] == 0.33

    def test_a_json_string_is_accepted(self):
        assert h.parse_frame_sizes(json.dumps(h.DEFAULT_FRAME_SIZES)) == h.parse_frame_sizes(None)

    @pytest.mark.parametrize(
        "sizes",
        [
            [],
            "not json",
            [{"name": "scrub", "role": "scrub", "width": 320}] * 5,
            [{"name": "Scrub", "role": "scrub", "width": 320}],
            [{"name": "a", "role": "scrub", "width": 320}, {"name": "a", "width": 320}],
            [{"name": "scrub", "role": "scrub", "width": 100}],
            [{"name": "scrub", "role": "scrub", "width": 2000}],
            [{"name": "scrub", "role": "scrub", "width": 320, "crop": "top"}],
            [{"name": "scrub", "role": "scrub", "width": 320, "crop": "bottom"}],
            [
                {
                    "name": "scrub",
                    "role": "scrub",
                    "width": 320,
                    "crop": "bottom",
                    "crop_fraction": 0,
                }
            ],
            [{"name": "a", "width": 320}],
            [
                {"name": "a", "role": "scrub", "width": 320},
                {"name": "b", "role": "scrub", "width": 320},
            ],
            [{"name": "a", "role": "poster", "width": 320}],
        ],
    )
    def test_invalid_lists_are_refused(self, sizes):
        if sizes == []:
            # An empty list means "the defaults".
            assert h.parse_frame_sizes(sizes) == h.parse_frame_sizes(None)
            return
        with pytest.raises(NodePermanentError):
            h.parse_frame_sizes(sizes)


def test_the_representation_id_is_stable_per_asset():
    assert h.filmstrip_representation_id(TENANT, HOUR) == REP
    assert REP.startswith("rep-filmstrip-") and len(REP) == len("rep-filmstrip-") + 20
    assert h.filmstrip_representation_id(TENANT, "other") != REP


# ---------------------------------------------------------------------------
# Window mode
# ---------------------------------------------------------------------------


class TestWindow:
    def test_captures_every_grid_time_at_every_size_and_registers(self, world):
        out = world.run(_window())

        assert out.status == "completed"
        assert out.data["registered"] is True
        assert out.data["version"] is None  # object-version model: no integer version
        assert out.data["version_id"] == "ver-1"
        assert out.data["frame_count"] == 30
        assert out.data["window_frame_count"] == 30
        assert out.data["covered_until_seconds"] == 240.0
        assert len(world.keys("scrub/")) == 30 and len(world.keys("ocr/")) == 30
        assert world.keys("scrub/")[0].endswith("scrub/00180000.jpg")
        # One decode per time, split into both sizes, sought on the CLIP's time.
        assert len(world.ffmpeg_calls) == 30
        first = min(world.ffmpeg_calls, key=lambda a: float(a[a.index("-ss") + 1]))
        assert first[first.index("-ss") + 1] == "0.000"
        graph = first[first.index("-filter_complex") + 1]
        assert graph.startswith("[0:v]split=2[s0][s1];")
        assert "scale=320:-2" in graph and "crop=iw:ih*0.3300:0:ih-ih*0.3300,scale=960:-2" in graph

        body = world.service.registrations[0]
        assert body["representationId"] == REP
        assert body["purposes"] == ["still/filmstrip"]
        assert body["structure"] == "frame_sequence"
        assert [c["role"] for c in body["components"]] == ["index", "frames", "frames.ocr"]
        assert body["technical"]["frame_count"] == 30
        assert body["technical"]["interval_seconds"] == 2
        assert [s["name"] for s in body["technical"]["frame_sizes"]] == ["scrub", "ocr"]
        assert "derivedFrom" not in body
        index_uri = out.data["index_uri"]
        assert body["components"][0]["locations"][0] == {
            "rootId": MANAGED_DERIVED,
            "key": index_uri.split("/", 3)[3],
        }
        vtt = world.read(index_uri).decode()
        assert vtt.count("-->") == 30 and "scrub/00180000.jpg" in vtt
        assert body["components"][1]["locations"][0] == {
            "rootId": MANAGED_DERIVED,
            "key": f"{BASE}scrub/",
        }

    def test_every_registered_location_is_managed(self, world):
        world.run(_window())
        locations = _registered_locations(world.service)
        # Root and key only: the asset service derives the bucket and managed origin.
        assert locations and all(set(loc) == {"rootId", "key"} for loc in locations)
        assert all(loc["rootId"] == MANAGED_DERIVED for loc in locations)

    def test_the_clip_maps_onto_the_hour_and_out_of_clip_times_are_skipped(self, world):
        # The store returned only 175-185 s of the 180-240 s slice.
        out = world.run(_window(clipOffsetSeconds=175.0, clipDurationSeconds=10.0))
        assert out.data["frame_count"] == 3  # 180, 182, 184
        seeks = sorted(float(a[a.index("-ss") + 1]) for a in world.ffmpeg_calls)
        assert seeks == [5.0, 7.0, 9.0]

    def test_a_re_announced_window_captures_nothing_and_does_not_rewrite(self, world):
        world.run(_window())
        before = {k: world.read(f"s3://{DERIVED_BUCKET}/{k}") for k in world.keys("scrub/")}
        world.ffmpeg_calls.clear()

        out = world.run(_window())

        assert out.status == "skipped" and out.data["reason"] == "not_larger"
        assert out.data["existing_skipped_count"] == 30
        assert world.ffmpeg_calls == []
        assert len(world.service.registrations) == 1
        assert {k: world.read(f"s3://{DERIVED_BUCKET}/{k}") for k in world.keys("scrub/")} == before

    def test_only_the_missing_size_is_captured(self, world):
        world.put_frame("scrub", 180000)
        out = world.run(_window(sliceEndSeconds=182.0))
        assert out.data["window_frame_count"] == 1
        (call,) = world.ffmpeg_calls
        assert "split" not in call[call.index("-filter_complex") + 1]
        assert world.read(f"s3://{DERIVED_BUCKET}/{BASE}scrub/00180000.jpg") == b"\xff\xd8old"
        assert world.keys("ocr/") == [f"{BASE}ocr/00180000.jpg"]

    def test_the_index_is_rebuilt_from_storage_including_other_windows(self, world):
        for t_ms in (0, 2000):
            world.put_frame("scrub", t_ms)
            world.put_frame("ocr", t_ms)
        out = world.run(_window())
        assert out.data["frame_count"] == 32
        assert out.data["window_frame_count"] == 30

    def test_registers_only_when_the_index_grew(self, world):
        world.run(_window(sliceEndSeconds=200.0))  # 10 frames
        world.service.reps[0]["technical"]["frame_count"] = 50  # a concurrent run's larger index
        out = world.run(_window(sliceStartSeconds=200.0, sliceEndSeconds=210.0))
        assert out.data["reason"] == "not_larger"
        assert out.data["frame_count"] == 50
        assert len(world.service.registrations) == 1

    def test_a_later_window_supersedes(self, world):
        world.run(_window(sliceEndSeconds=200.0))
        out = world.run(_window(sliceStartSeconds=200.0, sliceEndSeconds=210.0))
        assert out.data["registered"] is True and out.data["version_id"] == "ver-2"
        assert out.data["frame_count"] == 15

    def test_frames_of_the_window_are_taken_off_the_pending_sweep(self, world):
        world.run(_window(sliceEndSeconds=190.0))
        for key in world.keys("scrub/") + world.keys("ocr/"):
            assert world.tags(key) == [], key
        # The registered index is cleared by the accessor.
        index_key = world.service.reps[0]["components"][0]["locations"][0]["key"]
        assert world.tags(index_key) == []

    def test_frames_stay_pending_when_the_asset_went_away(self, world):
        world.service.failures = [(409, "Asset is in the trash")]
        world.service.state_after_failure = "trashed"
        out = world.run(_window(sliceEndSeconds=184.0))
        assert out.data["reason"] == "asset_not_active"
        for key in world.keys("scrub/"):
            assert {"Key": "medialake:pending", "Value": "true"} in world.tags(key)

    def test_a_hole_in_the_staged_range_loses_only_that_frame(self, world):
        world.holes = {2.0}
        out = world.run(_window(sliceEndSeconds=190.0))
        assert out.data["failed_count"] == 1
        assert out.data["frame_count"] == 4

    def test_every_grab_failing_is_no_frames(self, world):
        world.holes = {0.0, 2.0}
        out = world.run(_window(sliceEndSeconds=184.0))
        assert out.status == "skipped" and out.data["reason"] == "no_frames"
        assert world.service.registrations == []

    @pytest.mark.parametrize("clip", [None, ""])
    def test_no_video_ends_before_any_http_s3_or_ffmpeg_call(self, world, monkeypatch, clip):
        def _boom(*_a, **_k):
            raise AssertionError("no I/O expected")

        monkeypatch.setattr(world.service, "get", _boom)
        monkeypatch.setattr(world.service, "post", _boom)
        monkeypatch.setattr(world.s3, "get_paginator", _boom)
        monkeypatch.setattr(world.s3, "download_file", _boom)
        monkeypatch.setattr(h, "_load_ffmpeg_exe", _boom)
        out = world.run(_window(clipUri=clip, clipOffsetSeconds=None, clipDurationSeconds=None))
        assert out.status == "skipped" and out.data["reason"] == "no_video"
        assert out.data["registered"] is False

    @pytest.mark.parametrize(
        ("state", "missing"), [("trashed", False), ("archived", False), ("active", True)]
    )
    def test_an_inactive_or_missing_asset_is_skipped(self, world, state, missing):
        world.service.state, world.service.missing = state, missing
        out = world.run(_window())
        assert out.data["reason"] == "asset_not_active"
        assert world.ffmpeg_calls == [] and world.keys() == []

    def test_a_lifecycle_read_failure_is_transient(self, world, monkeypatch):
        monkeypatch.setattr(world.service, "get", lambda *_a, **_k: Resp(503, {}))
        with pytest.raises(NodeTransientError):
            world.run(_window())


class TestRegisterRace:
    def _race(self) -> tuple[int, str]:
        return (400, RACE_MESSAGE)

    def test_the_middlewares_error_text_is_recognised(self, world):
        # Pinned against the real AssetAccessor and the repository's message: a reworded
        # message fails here instead of turning races into permanent errors.
        world.service.failures = [self._race()]
        ctx = world.ctx(_window())
        with pytest.raises(RuntimeError) as caught:
            ctx.assets.register_representation(
                HOUR, purposes=["still/filmstrip"], structure="frame_sequence",
                technical={}, derived_from=None, components=[], representation_id=REP,
            )  # fmt: skip
        assert h._status_of(caught.value) == 400
        assert h.RACE_TEXT in str(caught.value)

    def test_two_lost_races_then_registered_on_the_third_attempt(self, world):
        world.service.failures = [self._race(), self._race()]
        out = world.run(_window())
        assert out.data["registered"] is True
        assert out.data["register_attempts"] == 3

    def test_three_lost_races_end_as_conflict(self, world):
        world.service.failures = [self._race()] * 3
        out = world.run(_window())
        assert out.status == "skipped" and out.data["reason"] == "conflict"
        assert out.data["register_attempts"] == 3
        # The frames stay: the next window or the seal registers them.
        assert len(world.keys("scrub/")) == 30
        assert all(world.tags(k) == [] for k in world.keys("scrub/"))

    def test_a_concurrent_larger_registration_ends_the_retry_as_not_larger(self, world):
        world.run(_window(sliceEndSeconds=184.0))
        world.service.failures = [self._race()]
        original_post = world.service.post

        def _post(url, json=None, **kw):
            response = original_post(url, json=json, **kw)
            world.service.reps[0]["technical"]["frame_count"] = 999
            return response

        world.service.post = _post
        out = world.run(_window(sliceStartSeconds=184.0, sliceEndSeconds=190.0))
        assert out.data["reason"] == "not_larger"
        assert out.data["register_attempts"] == 1

    def test_a_409_on_an_active_asset_is_the_race(self, world):
        world.service.failures = [(409, "conflict")]
        out = world.run(_window())
        assert out.data["registered"] is True and out.data["register_attempts"] == 2

    def test_a_409_on_a_trashed_asset_is_not_active(self, world):
        world.service.failures = [(409, "Asset is in the trash")]
        world.service.state_after_failure = "trashed"
        out = world.run(_window())
        assert out.data["reason"] == "asset_not_active"

    def test_another_4xx_is_permanent(self, world):
        world.service.failures = [(400, "'frames.x' is not a legal role")]
        with pytest.raises(NodePermanentError):
            world.run(_window())

    def test_a_5xx_is_transient(self, world):
        world.service.failures = [(503, "unavailable")]
        with pytest.raises(NodeTransientError):
            world.run(_window())


class TestWindowValidation:
    @pytest.mark.parametrize(
        "overrides",
        [
            {"mode": "append"},
            {"assetId": "{{nodes.fetch.output.asset_id}}"},
            {"clipUri": "https://x/clip.mp4"},
            {"clipUri": "s3://bucket-only"},
            {"clipOffsetSeconds": None},
            {"clipDurationSeconds": 0},
            {"sliceStartSeconds": "x"},
            {"sliceEndSeconds": 180.0},
            {"sliceEndSeconds": 900.0},
            {"intervalSeconds": 0.5},
            {"intervalSeconds": 11},
            {"intervalSeconds": True},
            {"frameSizes": [{"name": "a", "width": 320}]},
            {"maxFramesPerWindow": 0},
            {"maxFramesPerWindow": 601},
            {"maxFramesPerWindow": 2.5},
            {"maxFramesPerWindow": 10},  # the slice needs 30
        ],
    )
    def test_refused(self, world, overrides):
        with pytest.raises(NodePermanentError):
            world.run(_window(**overrides))
        assert world.service.registrations == []

    def test_the_asset_falls_back_to_the_trigger_params(self, world):
        out = world.run(_window(assetId=""), data={"params": {"asset_id": HOUR}})
        assert out.data["asset_id"] == HOUR

    def test_a_different_interval_from_the_stored_one_is_refused(self, world):
        world.run(_window(sliceEndSeconds=184.0))
        with pytest.raises(NodePermanentError, match="intervalSeconds"):
            world.run(_window(intervalSeconds=3))

    def test_different_sizes_from_the_stored_ones_are_refused(self, world):
        world.run(_window(sliceEndSeconds=184.0))
        sizes = [dict(s) for s in h.DEFAULT_FRAME_SIZES]
        sizes[1]["width"] = 1280
        with pytest.raises(NodePermanentError, match="frameSizes"):
            world.run(_window(frameSizes=sizes))

    def test_the_stored_technical_is_read_in_the_apis_camel_case(self, world):
        world.run(_window(sliceEndSeconds=184.0))
        (rep,) = world.ctx(_window()).assets.list_representations(HOUR)
        assert rep["technical"]["frameCount"] == 2
        assert rep["technical"]["frameSizes"][1]["cropFraction"] == 0.33
        assert "frame_count" not in rep["technical"]

    def test_a_stored_camel_case_bottom_crop_is_the_same_sizes(self, world):
        world.run(_window(sliceEndSeconds=184.0, intervalSeconds=2, frameSizes=LOWER_SIZES))
        out = world.run(
            _window(sliceStartSeconds=184.0, sliceEndSeconds=190.0, frameSizes=LOWER_SIZES)
        )
        assert out.data["registered"] is True and out.data["version_id"] == "ver-2"
        # 1.1.1: a crop-only change keeps the hour's stored crop; a width change is refused.
        changed = [dict(s) for s in LOWER_SIZES]
        changed[1]["crop_fraction"] = 0.3
        kept = world.run(
            _window(sliceStartSeconds=190.0, sliceEndSeconds=194.0, frameSizes=changed)
        )
        assert kept.data["frame_sizes_kept"] is True
        assert kept.data["ocr_crop_fraction"] is None  # LOWER_SIZES has no ocr size
        stored = world.service.registrations[-1]["technical"]["frame_sizes"]
        assert stored[1]["crop_fraction"] == 0.25
        changed[1]["width"] = 800
        with pytest.raises(NodePermanentError, match="frameSizes"):
            world.run(_window(sliceStartSeconds=194.0, frameSizes=changed))


# ---------------------------------------------------------------------------
# The name-card crop setting (1.1.1)
# ---------------------------------------------------------------------------


class TestOcrCrop:
    def test_the_pipeline_value_and_the_source_value(self):
        assert h.parse_ocr_crop({}, "src-1") is None
        assert h.parse_ocr_crop({"ocrCropFraction": "0.66"}, "src-1") == 0.66
        by_source = {"ocrCropFraction": 0.5, "ocrCropFractionBySource": {"src-1": 1}}
        assert h.parse_ocr_crop(by_source, "src-1") == 1.0
        assert h.parse_ocr_crop(by_source, "src-2") == 0.5
        assert (
            h.parse_ocr_crop({"ocrCropFractionBySource": json.dumps({"src-1": 0.4})}, "src-1")
            == 0.4
        )
        for bad in (
            {"ocrCropFraction": 0},
            {"ocrCropFraction": 1.5},
            {"ocrCropFractionBySource": [1]},
        ):
            with pytest.raises(NodePermanentError, match="FILMSTRIP_SIZES_INVALID"):
                h.parse_ocr_crop(bad, "src-1")

    def test_apply_replaces_only_the_ocr_crop(self):
        sizes = h.parse_frame_sizes(None)
        assert h.apply_ocr_crop(sizes, None) == sizes
        assert h.apply_ocr_crop(sizes, 0.66)[1] == {
            "name": "ocr",
            "width": 960,
            "crop": "bottom",
            "crop_fraction": 0.66,
        }
        assert h.apply_ocr_crop(sizes, 1.0)[1] == {"name": "ocr", "width": 960, "crop": "full"}
        assert h.apply_ocr_crop(sizes, 0.66)[0] == sizes[0]
        with pytest.raises(NodePermanentError, match="no 'ocr' size"):
            h.apply_ocr_crop([sizes[0]], 0.5)

    def test_a_new_hour_takes_the_crop_and_an_open_hour_keeps_its_own(self, world):
        first = world.run(_window(sliceEndSeconds=184.0, ocrCropFraction=0.66))
        assert first.data["ocr_crop_fraction"] == 0.66
        assert (
            world.service.registrations[-1]["technical"]["frame_sizes"][1]["crop_fraction"] == 0.66
        )
        later = world.run(
            _window(
                sliceStartSeconds=184.0,
                sliceEndSeconds=190.0,
                ocrCropFractionBySource={"src-1": 0.5},
                sourceAssetId="src-1",
            )
        )
        assert later.data["frame_sizes_kept"] is True
        assert later.data["ocr_crop_fraction"] == 0.66


# ---------------------------------------------------------------------------
# Ephemeral sizes (1.1.0, person-faces)
# ---------------------------------------------------------------------------

FACES = [{"name": "faces", "width": 1280, "crop": "full"}]


class TestEphemeralSizes:
    def test_parse_accepts_zero_to_two_and_refuses_the_rest(self):
        sizes = h.parse_frame_sizes(None)
        assert h.parse_ephemeral_frame_sizes(None, sizes) == []
        assert h.parse_ephemeral_frame_sizes(FACES, sizes) == FACES
        assert h.parse_ephemeral_frame_sizes(json.dumps(FACES), sizes) == FACES
        for bad in (
            FACES * 3,
            [{"name": "scrub", "width": 1280}],  # a name the permanent list uses
            [{"name": "faces", "width": 1280, "role": "scrub"}],
            [{"name": "faces", "width": 4000}],
            [{"name": "Faces", "width": 1280}],
        ):
            with pytest.raises(NodePermanentError, match="FILMSTRIP_SIZES_INVALID"):
                h.parse_ephemeral_frame_sizes(bad, sizes)

    def test_ephemeral_frames_are_captured_tagged_and_never_registered(self, world):
        out = world.run(_window(ephemeralFrameSizes=FACES))

        assert out.data["registered"] is True
        assert out.data["faces_size"] == "present"
        assert len(world.keys("faces/")) == 30
        body = world.service.registrations[0]
        assert [c["role"] for c in body["components"]] == ["index", "frames", "frames.ocr"]
        assert "faces/" not in world.read(out.data["index_uri"]).decode()
        assert [(s["name"], s["retention"]) for s in body["technical"]["frame_sizes"]] == [
            ("scrub", "permanent"),
            ("ocr", "permanent"),
            ("faces", "ephemeral"),
        ]
        # The pending tag is cleared after registration; the retention tag stays.
        face_tags = world.tags(world.keys("faces/")[0])
        assert face_tags == [{"Key": "medialake:retention", "Value": "ephemeral"}]
        assert world.tags(world.keys("scrub/")[0]) == []

    def test_an_hour_opened_at_1_0_1_continues_with_its_two_sizes(self, world):
        """An hour opened before the upgrade keeps its scrub and ocr frames."""
        world.run(_window(sliceEndSeconds=200.0))  # two sizes, as 1.0.1 stored them
        rep = world.service.reps[0]
        for size in rep["technical"]["frame_sizes"]:
            size.pop("retention", None)

        out = world.run(
            _window(sliceStartSeconds=200.0, sliceEndSeconds=210.0, ephemeralFrameSizes=FACES)
        )

        assert out.data["registered"] is True
        assert out.data["faces_size"] == "absent"
        assert out.data["ephemeral_sizes_skipped"] == ["faces"]
        assert world.keys("faces/") == []
        assert len(world.keys("ocr/")) == 15
        assert [s["name"] for s in world.service.registrations[-1]["technical"]["frame_sizes"]] == [
            "scrub",
            "ocr",
        ]

    def test_a_conflicting_ephemeral_width_is_refused(self, world):
        world.run(_window(sliceEndSeconds=184.0, ephemeralFrameSizes=FACES))
        with pytest.raises(NodePermanentError, match="FILMSTRIP_SIZES_INVALID"):
            world.run(
                _window(
                    sliceStartSeconds=184.0,
                    ephemeralFrameSizes=[{"name": "faces", "width": 960, "crop": "full"}],
                )
            )

    def test_a_conflicting_permanent_width_is_still_refused(self, world):
        world.run(_window(sliceEndSeconds=184.0, ephemeralFrameSizes=FACES))
        sizes = [dict(s) for s in h.DEFAULT_FRAME_SIZES]
        sizes[1]["width"] = 1280
        with pytest.raises(NodePermanentError, match="frameSizes"):
            world.run(_window(frameSizes=sizes, ephemeralFrameSizes=FACES))

    def test_the_seal_of_a_three_size_hour_registers_no_faces_component(self, world):
        world.run(_window(sliceEndSeconds=190.0, ephemeralFrameSizes=FACES))
        out = world.run(_seal())
        body = world.service.registrations[-1]
        assert out.data["registered"] is True
        assert [c["role"] for c in body["components"]] == ["index", "frames", "frames.ocr"]
        assert "frames.faces" not in {c["role"] for c in body["components"]}
        # The stored list keeps the ephemeral entry, so a late window still matches.
        assert [s["name"] for s in body["technical"]["frame_sizes"]] == ["scrub", "ocr", "faces"]
        late = world.run(
            _window(sliceStartSeconds=190.0, sliceEndSeconds=194.0, ephemeralFrameSizes=FACES)
        )
        assert late.data["faces_size"] == "present"


# ---------------------------------------------------------------------------
# Seal mode
# ---------------------------------------------------------------------------


def _seal(**overrides: Any) -> dict[str, Any]:
    return {"mode": "seal", "assetId": HOUR, **overrides}


#: A custom size list with a bottom crop, as a reinstall with its own sizes would store it.
LOWER_SIZES: list[dict[str, Any]] = [
    {"name": "thumb", "role": "scrub", "width": 240, "crop": "full"},
    {"name": "lower", "width": 640, "crop": "bottom", "crop_fraction": 0.25},
]


class TestSeal:
    def test_registers_even_when_the_hashes_equal_the_stored_ones(self, world):
        world.run(_window())
        out = world.run(_seal())
        assert out.data["registered"] is True
        assert len(world.service.registrations) == 2
        assert (
            world.service.registrations[1]["components"]
            == world.service.registrations[0]["components"]
        )
        assert out.data["version"] is None  # object-version model: no integer version
        assert out.data["version_id"] == "ver-1"  # reaffirmed

    def test_registers_a_changed_set_as_a_new_version(self, world):
        world.run(_window(sliceEndSeconds=184.0))
        world.put_frame("scrub", 184000)
        world.put_frame("ocr", 184000)
        out = world.run(_seal())
        assert out.data["version"] is None  # object-version model: no integer version
        assert out.data["version_id"] == "ver-2" and out.data["frame_count"] == 3

    def test_every_registered_location_is_managed(self, world):
        world.run(_window(sliceEndSeconds=184.0))
        world.service.registrations.clear()
        world.run(_seal())
        locations = _registered_locations(world.service)
        # Root and key only: the asset service derives the bucket and managed origin.
        assert locations and all(set(loc) == {"rootId", "key"} for loc in locations)
        assert all(loc["rootId"] == MANAGED_DERIVED for loc in locations)

    def test_uses_the_stored_interval_and_sizes(self, world):
        sizes = [{"name": "thumb", "role": "scrub", "width": 240, "crop": "full"}]
        world.run(_window(sliceEndSeconds=186.0, intervalSeconds=3, frameSizes=sizes))
        out = world.run(_seal())  # defaults would be 2 s and scrub/ocr
        body = world.service.registrations[-1]
        assert body["technical"]["interval_seconds"] == 3
        assert [c["role"] for c in body["components"]] == ["index", "frames"]
        assert out.data["frame_count"] == 2

    def test_uses_the_stored_camel_case_bottom_crop_sizes(self, world):
        world.run(_window(sliceEndSeconds=186.0, intervalSeconds=3, frameSizes=LOWER_SIZES))
        out = world.run(_seal())  # the hour pipeline's defaults: 2 s, scrub/ocr
        body = world.service.registrations[-1]
        assert body["technical"]["interval_seconds"] == 3
        assert body["technical"]["frame_sizes"] == [
            {**size, "retention": "permanent"} for size in h.parse_frame_sizes(LOWER_SIZES)
        ]
        assert [c["role"] for c in body["components"]] == ["index", "frames", "frames.lower"]
        assert body["components"][2]["locations"][0]["key"] == f"{BASE}lower/"
        assert out.data["registered"] is True and out.data["frame_count"] == 2
        assert out.data["version"] is None  # object-version model: no integer version
        assert out.data["version_id"] == "ver-1"  # same listing: reaffirmed, not replaced

    def test_frames_a_failed_window_left_pending_are_cleared_by_the_seal(self, world):
        world.service.failures = [(503, "unavailable")]
        with pytest.raises(NodeTransientError):
            world.run(_window(sliceEndSeconds=186.0))
        frames = world.keys("scrub/") + world.keys("ocr/")
        assert len(frames) == 6
        assert all({"Key": "medialake:pending", "Value": "true"} in world.tags(k) for k in frames)

        out = world.run(_seal())

        assert out.data["registered"] is True and out.data["frame_count"] == 3
        for key in frames:
            assert world.tags(key) == [], key

    def test_a_pending_tag_clear_that_keeps_failing_is_seal_failed(self, world, monkeypatch):
        world.run(_window(sliceEndSeconds=184.0))

        def _denied(*_a, **_k):
            raise ClientError(
                {"Error": {"Code": "SlowDown", "Message": "slow"}}, "GetObjectTagging"
            )

        monkeypatch.setattr(h, "clear_pending_tag", _denied)
        out = world.run(_seal())
        assert out.status == "skipped" and out.data["reason"] == "seal_failed"
        assert out.data["register_attempts"] == 3

    def test_no_representation_and_no_frames_is_no_filmstrip(self, world):
        out = world.run(_seal())
        assert out.status == "skipped" and out.data["reason"] == "no_filmstrip"
        assert world.service.registrations == []

    def test_an_inactive_asset_is_skipped(self, world):
        world.service.state = "trashed"
        assert world.run(_seal()).data["reason"] == "asset_not_active"

    def test_exhausted_s3_errors_end_as_seal_failed(self, world, monkeypatch):
        world.run(_window(sliceEndSeconds=184.0))

        def _throttled(*_a, **_k):
            raise ClientError({"Error": {"Code": "SlowDown", "Message": "slow"}}, "ListObjectsV2")

        monkeypatch.setattr(world.s3, "get_paginator", _throttled)
        out = world.run(_seal())
        assert out.status == "skipped" and out.data["reason"] == "seal_failed"
        assert out.data["version"] is None  # object-version model: no integer version
        assert out.data["version_id"] == "ver-1"

    def test_exhausted_races_and_5xx_end_as_seal_failed(self, world):
        world.run(_window(sliceEndSeconds=184.0))
        world.service.failures = [(400, RACE_MESSAGE), (503, "x"), (400, RACE_MESSAGE)]
        out = world.run(_seal())
        assert out.data["reason"] == "seal_failed"
        assert out.data["register_attempts"] == 3

    def test_a_race_then_success_is_sealed(self, world):
        world.run(_window(sliceEndSeconds=184.0))
        world.service.failures = [(400, RACE_MESSAGE)]
        out = world.run(_seal())
        assert out.data["registered"] is True and out.data["register_attempts"] == 2

    def test_another_4xx_stays_fatal(self, world):
        world.run(_window(sliceEndSeconds=184.0))
        world.service.failures = [(422, "bad body")]
        with pytest.raises(NodePermanentError):
            world.run(_seal())

    def test_bad_configuration_stays_fatal(self, world):
        with pytest.raises(NodePermanentError):
            world.run(_seal(intervalSeconds=20))


# ---------------------------------------------------------------------------
# No TAMS, real ffmpeg, the image
# ---------------------------------------------------------------------------


def test_no_tams_store_client_is_opened():
    """Frames live only in managed S3: the handler names no TAMS integration at all."""
    tree = ast.parse((_ROOT / "src" / "handler.py").read_text())
    imported = [
        alias.name if isinstance(node, ast.Import) else f"{node.module}"
        for node in ast.walk(tree)
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for alias in node.names
    ]
    attributes = {node.attr for node in ast.walk(tree) if isinstance(node, ast.Attribute)}
    assert not [m for m in imported if "tams" in (m or "").lower()]
    assert not [a for a in attributes if "tams" in a.lower() or "integration" in a.lower()]


def test_the_split_graph_runs_on_real_ffmpeg(tmp_path):
    imageio_ffmpeg = pytest.importorskip("imageio_ffmpeg")
    ffmpeg = imageio_ffmpeg.get_ffmpeg_exe()
    clip = tmp_path / "clip.mp4"
    subprocess.run(
        [ffmpeg, "-hide_banner", "-loglevel", "error", "-y", "-f", "lavfi", "-i",
         "testsrc=size=1280x720:rate=25:duration=3", "-c:v", "mpeg4", str(clip)],
        check=True,
    )  # fmt: skip
    sizes = h.parse_frame_sizes(None)
    outputs = [str(tmp_path / f"{s['name']}.jpg") for s in sizes]
    assert h.grab_frame(ffmpeg, str(clip), 1.0, sizes, outputs)
    from PIL import Image  # noqa: PLC0415

    assert Image.open(outputs[0]).size == (320, 180)
    width, height = Image.open(outputs[1]).size
    assert width == 960 and 170 <= height <= 180


class TestTheImageShipsThisVersionsSource:
    def test_the_handler_source_copied_is_this_versions(self):
        version = MANIFEST["version"]
        dockerfile = (_ROOT / "Dockerfile").read_text()
        node = "extensions/nodes/append-window-filmstrip"
        assert f"COPY {node}/{version}/src/ ${{LAMBDA_TASK_ROOT}}/" in dockerfile
        assert f"COPY {node}/{version}/src/requirements.txt" in dockerfile

    def test_the_manifest_matches_the_design(self):
        assert MANIFEST["compute"]["profile"] == "HEAVY"
        assert MANIFEST["compute"]["memory_mb"] == 3008
        assert MANIFEST["compute"]["timeout_seconds"] == 300
        assert MANIFEST["max_retries"] == 2
        assert "consumes" not in MANIFEST
        params = {p["name"]: p for p in MANIFEST["parameters"]}
        assert params["frameSizes"]["default"] == h.DEFAULT_FRAME_SIZES
        assert params["intervalSeconds"]["default"] == h.DEFAULT_INTERVAL_SECONDS
