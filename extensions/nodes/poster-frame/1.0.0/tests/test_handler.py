"""poster-frame: one frame, one poster per asset, the same frame on the second asset.

Real ffmpeg (``imageio_ffmpeg``, the binary the ``ffmpeg-python`` layer ships) decodes
clips built here with lavfi: one second each of red, green, blue and white, so where a
frame came from is readable off its colour. S3 is moto, driven through the real
``S3Helpers`` (the staged write, the copy to the Derived key, the pending tag). The Asset
Service is a fake behind the real ``AssetAccessor``, deciding created / reaffirmed /
superseded on the components' content hashes the way ``representation_service`` does — so
what is asserted is the body the node actually sends.
"""

from __future__ import annotations

import hashlib
import io
import json
import logging
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import boto3
import handler as poster
import pytest
from medialake_node_core.locations import MANAGED_DERIVED, StorageRoots
from moto import mock_aws
from node_middleware import (
    AssetAccessor,
    NodeContractError,
    NodeInput,
    NodePermanentError,
    ResolvedComponent,
    ResolvedSubject,
    S3Helpers,
)
from PIL import Image, ImageStat

REGION = "us-east-1"
TENANT = "t-1"
PIPELINE = "p-1"
EXECUTION = "e-1"
EXEC_PREFIX = f"executions/{TENANT}/{PIPELINE}/{EXECUTION}/"
DATA_BUCKET = "pipeline-data"
DERIVED_BUCKET = "derived"
API = "https://api.example.test"
#: The window's asset (the open derived asset) and the live source asset it was cut from.
DERIVED = "01a1431f51d3_d078d073925a"
SOURCE = "01a1431f51d3_5f0c6e2b11aa"
CLIP_KEY = f"{EXEC_PREFIX}nodes/n_fetch/artifacts/clip.mp4"
CLIP_URI = f"s3://{DATA_BUCKET}/{CLIP_KEY}"
MANIFEST = Path(__file__).parents[1] / "node-manifest.json"
STAGED_KEY = f"{EXEC_PREFIX}nodes/n_poster/artifacts/poster.jpg"

#: One second each, in this order.
COLOURS = ("red", "lime", "blue", "white")


# ---------------------------------------------------------------------------
# Media
# ---------------------------------------------------------------------------


@pytest.fixture(scope="module")
def ffmpeg() -> str:
    imageio_ffmpeg = pytest.importorskip("imageio_ffmpeg")
    return imageio_ffmpeg.get_ffmpeg_exe()


def _make(ffmpeg: str, *args: str) -> None:
    subprocess.run([ffmpeg, "-hide_banner", "-loglevel", "error", "-y", *args], check=True)


@pytest.fixture(scope="module")
def media(ffmpeg: str, tmp_path_factory) -> dict[str, Path]:
    work = tmp_path_factory.mktemp("media")
    colours = work / "colours.mp4"
    inputs = [
        arg
        for colour in COLOURS
        for arg in ("-f", "lavfi", "-i", f"color=c={colour}:s=160x90:r=25:d=1")
    ]
    _make(
        ffmpeg,
        *inputs,
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=4",
        "-filter_complex", "[0:v][1:v][2:v][3:v]concat=n=4:v=1:a=0,format=yuv420p[v]",
        "-map", "[v]", "-map", "4:a",
        "-c:v", "mpeg4", "-q:v", "2", "-g", "25",
        "-c:a", "aac", "-b:a", "64k",
        "-movflags", "+faststart", str(colours),
    )  # fmt: skip
    audio = work / "audio.m4a"
    _make(
        ffmpeg,
        "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=3",
        "-c:a", "aac", "-b:a", "64k", str(audio),
    )  # fmt: skip
    return {"colours": colours, "audio": audio}


def _colour(jpeg: bytes) -> str:
    red, green, blue = ImageStat.Stat(Image.open(io.BytesIO(jpeg)).convert("RGB")).mean
    if min(red, green, blue) > 200:
        return "white"
    return COLOURS[(red, green, blue).index(max(red, green, blue))]


# ---------------------------------------------------------------------------
# The Asset Service, behind the real AssetAccessor
# ---------------------------------------------------------------------------


@dataclass
class Resp:
    status_code: int
    body: dict[str, Any]

    def json(self) -> dict[str, Any]:
        return self.body


class FakeAssetService:
    """``GET /v1/assets/{id}`` and ``POST /v1/assets/{id}/representations``."""

    def __init__(self) -> None:
        self.reps: dict[str, list[dict[str, Any]]] = {}
        self.reads: list[str] = []
        self.registrations: list[tuple[str, dict[str, Any]]] = []

    def get(self, url: str, **_kw: Any) -> Resp:
        asset_id = url.rsplit("/v1/assets/", 1)[1]
        self.reads.append(asset_id)
        reps = self.reps.get(asset_id, [])
        return Resp(200, {"data": {"assetId": asset_id, "representations": reps}})

    def post(self, url: str, json: dict[str, Any] | None = None, **_kw: Any) -> Resp:
        assert json is not None
        asset_id = url.split("/v1/assets/", 1)[1].split("/", 1)[0]
        self.registrations.append((asset_id, json))
        rep_id = json.get("representationId") or "rep-minted"
        incoming = [c.get("contentHash") for c in json["components"]]
        reps = self.reps.setdefault(asset_id, [])
        current = next((r for r in reps if r["representationId"] == rep_id), None)
        created, superseded = current is None, None
        if current is None:
            current = {
                "representationId": rep_id,
                "purposes": list(json["purposes"]),
                "structure": json["structure"],
                "technical": dict(json["technical"]),
                "_n": 1,
                "versionId": "ver-1",
                "components": [],
            }
            reps.append(current)
        elif [c.get("contentHash") for c in current["components"]] != incoming:
            superseded = current["versionId"]
            current["_n"] += 1
            current["versionId"] = f"ver-{current['_n']}"
        current["components"] = [
            {
                "componentId": f"comp-{rep_id}",
                "kind": c["kind"],
                "format": c["format"],
                "contentHash": c.get("contentHash"),
                "locations": [dict(loc) for loc in c["locations"]],
            }
            for c in json["components"]
        ]
        return Resp(
            201,
            {
                "data": {
                    "assetId": asset_id,
                    "representationId": rep_id,
                    "versionId": current["versionId"],
                    "created": created,
                    "supersededFrom": superseded,
                    "components": [
                        {"componentId": c["componentId"], "kind": c["kind"], "format": c["format"]}
                        for c in current["components"]
                    ],
                }
            },
        )

    def add_poster(self, asset_id: str, representation_id: str) -> None:
        self.reps.setdefault(asset_id, []).append(
            {
                "representationId": representation_id,
                "purposes": ["still/thumbnail"],
                "versionId": "ver-1",
                "components": [{"componentId": "c", "kind": "image", "contentHash": "0" * 64}],
            }
        )

    def registered_on(self) -> list[str]:
        return [asset_id for asset_id, _ in self.registrations]


# ---------------------------------------------------------------------------
# The node context
# ---------------------------------------------------------------------------


@dataclass
class FakeCtx:
    s3: S3Helpers
    assets: AssetAccessor
    config: dict[str, Any] = field(default_factory=dict)
    tenant_id: str = TENANT
    instance_id: str = "n_poster"
    derived_bucket: str = DERIVED_BUCKET
    subject: Any = None
    subject_asset_ids: list[str] = field(default_factory=list)
    #: A real logger: ``extra`` keys that collide with LogRecord attributes raise.
    logger: Any = field(default_factory=lambda: logging.getLogger("poster-frame-test"))


@dataclass
class World:
    s3: Any
    service: FakeAssetService
    media: dict[str, Path]

    def run(
        self,
        config: dict[str, Any],
        *,
        subject: Any = None,
        subject_ids: tuple[str, ...] = (DERIVED,),
        data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        ctx = FakeCtx(
            s3=S3Helpers(
                bucket=DATA_BUCKET,
                tenant_id=TENANT,
                pipeline_id=PIPELINE,
                execution_id=EXECUTION,
                correlation_id="c-1",
                s3_client=self.s3,
                execution_prefix=EXEC_PREFIX,
            ),
            assets=AssetAccessor(
                content_bucket="content",
                tenant_id=TENANT,
                s3_client=self.s3,
                http_client=self.service,
                asset_service_url=API,
                pipeline_run_id=EXECUTION,
                node_run_id="nr-1",
                storage_roots=StorageRoots(buckets={MANAGED_DERIVED: DERIVED_BUCKET}),
            ),
            config=config,
            subject=subject,
            subject_asset_ids=list(subject_ids),
        )
        return poster.handler.__wrapped__(ctx, NodeInput(data=data or {})).data

    def put(self, key: str, path: Path) -> str:
        self.s3.upload_file(str(path), DATA_BUCKET, key)
        return f"s3://{DATA_BUCKET}/{key}"

    def derived_keys(self) -> list[str]:
        listing = self.s3.list_objects_v2(Bucket=DERIVED_BUCKET)
        return sorted(obj["Key"] for obj in listing.get("Contents", []))

    def read(self, uri: str) -> bytes:
        bucket, _, key = uri.removeprefix("s3://").partition("/")
        return self.s3.get_object(Bucket=bucket, Key=key)["Body"].read()


@pytest.fixture
def world(monkeypatch, media) -> World:
    monkeypatch.setenv("AWS_DEFAULT_REGION", REGION)
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    with mock_aws():
        s3 = boto3.client("s3", region_name=REGION)
        s3.create_bucket(Bucket=DATA_BUCKET)
        s3.create_bucket(Bucket=DERIVED_BUCKET)
        s3.upload_file(str(media["colours"]), DATA_BUCKET, CLIP_KEY)
        yield World(s3=s3, service=FakeAssetService(), media=media)


def _config(**overrides: Any) -> dict[str, Any]:
    """The poster pipeline wiring, resolved: the window's clip, its asset, its source."""
    return {
        "sourceUri": CLIP_URI,
        "assetId": DERIVED,
        "alsoAssetId": SOURCE,
        "onlyIfAbsent": True,
        "offsetSeconds": 2,
        **overrides,
    }


# ---------------------------------------------------------------------------
# The frame
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(("offset", "colour"), [(0.5, "red"), (1.5, "lime"), (2.5, "blue")])
def test_the_frame_is_taken_at_the_offset(world, offset, colour):
    out = world.run(_config(alsoAssetId="", offsetSeconds=offset))

    assert out["outcome"] == "registered"
    assert out["poster"]["offset_seconds"] == offset
    assert (out["poster"]["width"], out["poster"]["height"]) == (160, 90)
    assert _colour(world.read(out["poster"]["uri"])) == colour


def test_an_offset_past_the_end_takes_the_last_frame(world):
    out = world.run(_config(alsoAssetId="", offsetSeconds=99))

    assert out["outcome"] == "registered"
    assert _colour(world.read(out["poster"]["uri"])) == "white"
    # Reported as the clip's end: the last frame, not a frame at 99 s.
    assert out["poster"]["offset_seconds"] == pytest.approx(4.0, abs=0.1)


def test_with_no_known_length_a_frame_past_the_end_falls_back_to_the_first(ffmpeg, media, tmp_path):
    frame = poster.extract_frame(
        ffmpeg, media["colours"], tmp_path, offset_seconds=99, duration_seconds=None
    )
    assert frame is not None
    assert frame.offset_seconds == 0.0
    assert _colour(frame.data) == "red"


def test_the_probe_reads_the_picture_and_the_length(ffmpeg, media):
    clip = poster.probe(ffmpeg, media["colours"])
    assert clip.has_picture is True
    assert clip.duration_seconds == pytest.approx(4.0, abs=0.1)
    assert poster.probe(ffmpeg, media["audio"]).has_picture is False


def test_an_audio_only_source_is_skipped_as_no_video(world):
    uri = world.put(f"{EXEC_PREFIX}nodes/n_fetch/artifacts/audio.m4a", world.media["audio"])

    out = world.run(_config(sourceUri=uri))

    assert out == {
        "asset_id": DERIVED,
        "outcome": "skipped",
        "reason": "no_video",
        "poster": None,
        "also": {
            "asset_id": SOURCE,
            "outcome": "skipped",
            "reason": "unchanged",
            "representation_id": None,
        },
    }
    assert world.service.registrations == []
    assert world.derived_keys() == []


def test_a_reference_that_resolved_to_nothing_is_no_video_without_reading_anything(world):
    """stage-media-range's ``video`` is null on a window with no picture, so the resolver
    leaves the reference as its literal text."""
    out = world.run(_config(sourceUri="{{nodes.fetch.output.video.uri}}"))

    assert (out["outcome"], out["reason"]) == ("skipped", "no_video")
    assert world.service.registrations == []
    assert world.derived_keys() == []


# ---------------------------------------------------------------------------
# One poster per asset
# ---------------------------------------------------------------------------


def test_an_asset_with_a_poster_is_skipped_and_the_second_asset_left_untouched(world):
    world.service.add_poster(DERIVED, "rep-1a2b3c4d")

    out = world.run(_config())

    assert (out["outcome"], out["reason"], out["poster"]) == ("skipped", "present", None)
    assert out["also"] == {
        "asset_id": SOURCE,
        "outcome": "skipped",
        "reason": "unchanged",
        "representation_id": None,
    }
    assert world.service.registrations == []
    assert world.service.reads == [DERIVED], "the second asset is not even read"
    assert world.derived_keys() == []


def test_a_first_poster_goes_to_both_assets_each_under_its_own_identity(world):
    out = world.run(_config())

    assert out["outcome"] == "registered"
    sha = out["poster"]["sha256"]
    derived_rep = poster.poster_representation_id(TENANT, DERIVED)
    source_rep = poster.poster_representation_id(TENANT, SOURCE)
    assert derived_rep != source_rep
    assert out["poster"]["representation_id"] == derived_rep
    assert out["poster"]["registration"] == "created"
    assert out["also"] == {
        "asset_id": SOURCE,
        "outcome": "registered",
        "reason": None,
        "representation_id": source_rep,
    }
    # The second asset first: the primary asset's poster is what makes the next run skip.
    assert world.service.registered_on() == [SOURCE, DERIVED]
    expected = {
        SOURCE: f"tenant/{TENANT}/assets/{SOURCE}/representations/{source_rep}"
        f"/sha256-{sha[:16]}/poster.jpg",
        DERIVED: f"tenant/{TENANT}/assets/{DERIVED}/representations/{derived_rep}"
        f"/sha256-{sha[:16]}/poster.jpg",
    }
    for asset_id, body in world.service.registrations:
        rep_id = derived_rep if asset_id == DERIVED else source_rep
        assert body["representationId"] == rep_id
        [location] = body["components"][0]["locations"]
        assert location == {"rootId": MANAGED_DERIVED, "key": expected[asset_id]}
    assert out["poster"]["uri"] == f"s3://{DERIVED_BUCKET}/{expected[DERIVED]}"
    assert world.derived_keys() == sorted(expected.values())
    for key in expected.values():
        head = world.s3.head_object(Bucket=DERIVED_BUCKET, Key=key)
        assert head["ContentType"] == "image/jpeg"
        # Registered, so the orphan sweep's pending tag is cleared.
        assert world.s3.get_object_tagging(Bucket=DERIVED_BUCKET, Key=key)["TagSet"] == []
        assert world.s3.get_object(Bucket=DERIVED_BUCKET, Key=key)["Body"].read() == world.read(
            out["poster"]["uri"]
        )
    # Staged once in the step's own folder, which is what the step inspector shows.
    staged = world.s3.get_object(Bucket=DATA_BUCKET, Key=STAGED_KEY)["Body"].read()
    assert staged == world.read(out["poster"]["uri"])


def test_the_register_body_carries_the_content_hash_and_the_managed_origin(world):
    out = world.run(_config(alsoAssetId=""))

    [(asset_id, body)] = world.service.registrations
    jpeg = world.read(out["poster"]["uri"])
    assert asset_id == DERIVED
    assert body["purposes"] == ["still/thumbnail"]
    assert body["structure"] == "single_file"
    assert body["technical"] == {
        "media_type": "image",
        "format": "jpeg",
        "width": 160,
        "height": 90,
    }
    assert body["sizeBytes"] == len(jpeg)
    assert body["representationId"] == poster.poster_representation_id(TENANT, DERIVED)
    assert body["components"] == [
        {
            "kind": "image",
            "format": "jpeg",
            "role": "primary",
            "contentHash": out["poster"]["sha256"],
            "checksumAlgorithm": "SHA256",
            "sizeBytes": len(jpeg),
            "locations": [
                {"rootId": MANAGED_DERIVED, "key": out["poster"]["uri"].split("/", 3)[3]}
            ],
        }
    ]
    assert out["poster"]["sha256"] == hashlib.sha256(jpeg).hexdigest()
    # The accessor stamps the run, so the catalog can attribute the poster to it.
    assert body["producedBy"]["nodeRunId"] == "nr-1"
    # A frame from a staged clip names no representation it was derived from.
    assert "derivedFrom" not in body


def test_the_same_bytes_twice_land_on_the_same_key_and_identity(world):
    first = world.run(_config(onlyIfAbsent=False, offsetSeconds=2.5))
    again = world.run(_config(onlyIfAbsent=False, offsetSeconds=2.5))

    assert again["poster"]["uri"] == first["poster"]["uri"]
    assert again["poster"]["representation_id"] == first["poster"]["representation_id"]
    assert again["poster"]["sha256"] == first["poster"]["sha256"]
    assert (again["poster"]["registration"], again["poster"]["version_id"]) == (
        "reaffirmed",
        "ver-1",
    )
    # Nothing new reached the derived asset, so nothing is passed on.
    assert again["also"]["outcome"] == "skipped" and again["also"]["reason"] == "unchanged"
    assert world.service.registered_on() == [SOURCE, DERIVED, DERIVED]
    assert len(world.derived_keys()) == 2


def test_a_new_frame_supersedes_the_same_representation_and_refreshes_the_second_asset(world):
    first = world.run(_config(onlyIfAbsent=False, offsetSeconds=0.5))
    second = world.run(_config(onlyIfAbsent=False, offsetSeconds=2.5))

    assert second["poster"]["representation_id"] == first["poster"]["representation_id"]
    assert second["poster"]["uri"] != first["poster"]["uri"]
    assert (second["poster"]["registration"], second["poster"]["version_id"]) == (
        "superseded",
        "ver-2",
    )
    assert second["also"]["outcome"] == "registered"
    [source_rep] = world.service.reps[SOURCE]
    assert source_rep["versionId"] == "ver-2"
    key = source_rep["components"][0]["locations"][0]["key"]
    assert _colour(world.read(f"s3://{DERIVED_BUCKET}/{key}")) == "blue"
    # Both renders' bytes survive: the version history still resolves.
    assert len(world.derived_keys()) == 4


def test_without_a_source_uri_the_subject_file_is_used(world):
    uri = world.put("proxies/viewing.mp4", world.media["colours"])
    subject = ResolvedSubject(
        asset_id=DERIVED,
        representation_id="rep-proxy",
        purpose="proxy/viewing",
        purpose_requested=["proxy/viewing", "source/original"],
        structure="single_file",
        components=[ResolvedComponent(component_id="comp-1", role="primary", uri=uri)],
        primary_component_id="comp-1",
    )

    out = world.run({"offsetSeconds": 1.5}, subject=subject)

    assert out["asset_id"] == DERIVED, "assetId defaults to the run's subject"
    assert out["outcome"] == "registered"
    assert _colour(world.read(out["poster"]["uri"])) == "lime"
    [(_, body)] = world.service.registrations
    assert body["derivedFrom"] == {"representation_id": "rep-proxy"}


def test_the_asset_defaults_to_the_upstream_asset_id_on_a_run_without_a_subject(world):
    out = world.run(
        {"sourceUri": CLIP_URI}, subject_ids=(), data={"asset_id": DERIVED, "slice": {}}
    )
    assert out["asset_id"] == DERIVED
    assert world.service.registered_on() == [DERIVED]


@pytest.mark.parametrize("also", [DERIVED, "", "{{nodes.window.output.params.source_asset_id}}"])
def test_no_second_asset_when_it_is_the_asset_itself_empty_or_unresolved(world, also):
    """Segmentation 'none': the window's asset IS the Source asset — one poster, once."""
    out = world.run(_config(alsoAssetId=also))

    assert out["outcome"] == "registered"
    assert out["also"] is None
    assert world.service.registered_on() == [DERIVED]


def test_another_producers_poster_on_the_second_asset_is_left_alone(world):
    world.service.add_poster(SOURCE, "rep-1a2b3c4d")

    out = world.run(_config())

    assert out["outcome"] == "registered"
    assert out["also"] == {
        "asset_id": SOURCE,
        "outcome": "skipped",
        "reason": "present",
        "representation_id": None,
    }
    assert world.service.registered_on() == [DERIVED]


def test_refreshing_never_duplicates_another_producers_poster(world):
    world.service.add_poster(DERIVED, "rep-1a2b3c4d")

    out = world.run(_config(onlyIfAbsent=False))

    assert (out["outcome"], out["reason"]) == ("skipped", "present")
    assert world.service.registrations == []


# ---------------------------------------------------------------------------
# Failures
# ---------------------------------------------------------------------------


def test_a_source_that_is_not_media_fails_permanently(world):
    world.s3.put_object(Bucket=DATA_BUCKET, Key="junk.mp4", Body=b"<html>AccessDenied</html>")
    with pytest.raises(NodePermanentError, match="cannot read"):
        world.run(_config(sourceUri=f"s3://{DATA_BUCKET}/junk.mp4"))
    assert world.service.registrations == []


def test_a_missing_source_object_fails_permanently(world):
    with pytest.raises(NodePermanentError, match="does not exist"):
        world.run(_config(sourceUri=f"s3://{DATA_BUCKET}/gone.mp4"))


@pytest.mark.parametrize(
    ("config", "kwargs", "match"),
    [
        (_config(sourceUri="https://cdn.example.test/a.mp4"), {}, "s3://"),
        (_config(assetId="{{nodes.fetch.output.asset_id}}"), {}, "did not resolve"),
        ({"sourceUri": CLIP_URI}, {"subject_ids": ()}, "no asset"),
        ({"assetId": DERIVED}, {}, "no source video"),
    ],
    ids=["not-s3", "unresolved-asset", "no-asset", "no-source"],
)
def test_misconfiguration_is_a_contract_error(world, config, kwargs, match):
    with pytest.raises(NodeContractError, match=match):
        world.run(config, **kwargs)
    assert world.service.registrations == []


# ---------------------------------------------------------------------------
# Pure helpers
# ---------------------------------------------------------------------------


def test_the_identity_is_stable_per_asset_and_per_tenant():
    rep = poster.poster_representation_id(TENANT, DERIVED)
    assert rep == poster.poster_representation_id(TENANT, DERIVED)
    assert rep.startswith("rep-poster-") and len(rep) == len("rep-poster-") + 20
    assert rep != poster.poster_representation_id(TENANT, SOURCE)
    assert rep != poster.poster_representation_id("t-2", DERIVED)
    with pytest.raises(NodeContractError):
        poster.poster_representation_id(TENANT, "")


def test_the_key_is_tenant_first_and_content_addressed():
    sha = "ab" * 32
    assert poster.poster_key(TENANT, DERIVED, "rep-poster-x", sha) == (
        f"tenant/{TENANT}/assets/{DERIVED}/representations/rep-poster-x"
        f"/sha256-{sha[:16]}/poster.jpg"
    )


def test_jpeg_dimensions_reads_the_frame_header(ffmpeg, media, tmp_path):
    frame = poster.extract_frame(
        ffmpeg, media["colours"], tmp_path, offset_seconds=0, duration_seconds=4.0
    )
    assert frame is not None
    assert poster.jpeg_dimensions(frame.data) == (160, 90)
    with pytest.raises(ValueError, match="not a JPEG"):
        poster.jpeg_dimensions(b"\x89PNG\r\n")


# ---------------------------------------------------------------------------
# The contract
# ---------------------------------------------------------------------------


def test_the_output_is_the_declared_output(world):
    from medialake_node_core.output_contract import assert_output_matches_manifest, load_manifest

    manifest = load_manifest(MANIFEST)
    registered = world.run(_config())
    assert_output_matches_manifest(registered, manifest, handle="poster", label="registered")

    alone = world.run(_config(assetId=SOURCE, alsoAssetId="", onlyIfAbsent=False))
    also_fields = ["also.asset_id", "also.outcome", "also.reason", "also.representation_id"]
    assert_output_matches_manifest(
        alone, manifest, handle="poster", absent_ok=also_fields, label="no second asset"
    )

    skipped = world.run(_config())
    poster_fields = [
        "poster.uri",
        "poster.width",
        "poster.height",
        "poster.sha256",
        "poster.representation_id",
        "poster.offset_seconds",
        "poster.version",
        "poster.version_id",
        "poster.registration",
    ]
    assert skipped["outcome"] == "skipped"
    assert_output_matches_manifest(
        skipped, manifest, handle="poster", absent_ok=poster_fields, label="skipped"
    )


def test_the_manifest_declares_what_the_handler_relies_on():
    manifest = json.loads(MANIFEST.read_text())
    assert manifest["layers"] == ["ffmpeg-python"]
    assert manifest["consumes"] == {
        "subject": "optional",
        "accepts": ["proxy/viewing", "source/original"],
        "components": "primary",
    }
    defaults = {p["name"]: p.get("default") for p in manifest["parameters"]}
    assert defaults == {
        "sourceUri": "",
        "assetId": "",
        "offsetSeconds": poster.DEFAULT_OFFSET_SECONDS,
        "onlyIfAbsent": True,
        "alsoAssetId": "",
        "jpegQuality": poster.DEFAULT_JPEG_QUALITY,
    }
    assert all(isinstance(p["face"], bool) for p in manifest["parameters"])
