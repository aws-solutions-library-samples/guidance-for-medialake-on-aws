"""Unit tests for the mediaconvert-proxy-finalize handler.

The finalize node validates the MediaConvert job outputs, probes technical
metadata, generates the frame manifest, and **emits the transcode output
location + technical metadata** for the downstream ``s3-copy`` +
``representation-register`` nodes. It no longer copies the proxy to the Derived
bucket or registers a representation itself (that moved downstream).

Tests:
- Proxy.mp4 validation (exists and missing cases)
- Frame file validation (correct count ± 1)
- Metadata extraction
- Frame manifest generation with correct timecodes
- Output contract: ``output_location`` (connector uri) + ``technical``
- No copy-to-Derived and no register_representation calls
- ProxyTranscodeCompleted event emission
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass, field
from typing import Any
from unittest.mock import MagicMock

import pytest

# Load the handler under a node-version-unique module name: the 1.0.0 suite
# imports the bare ``handler`` module, and Python caches that name in
# ``sys.modules`` — a combined test session would otherwise bind this suite to
# whichever version was imported first (generate-webvtt precedent).
import importlib.util  # noqa: E402

_HANDLER_PATH = os.path.abspath(
    os.path.join(os.path.dirname(__file__), "..", "src", "handler.py")
)
_MODULE_NAME = "mediaconvert_proxy_finalize_handler_1_1_0"
_spec = importlib.util.spec_from_file_location(_MODULE_NAME, _HANDLER_PATH)
assert _spec is not None and _spec.loader is not None
_handler_module = importlib.util.module_from_spec(_spec)
sys.modules[_MODULE_NAME] = _handler_module
_spec.loader.exec_module(_handler_module)

ProxyValidationError = _handler_module.ProxyValidationError
FrameValidationError = _handler_module.FrameValidationError
validate_proxy_exists = _handler_module.validate_proxy_exists
validate_frames_exist = _handler_module.validate_frames_exist
extract_technical_metadata = _handler_module.extract_technical_metadata
generate_frame_manifest = _handler_module.generate_frame_manifest
resolve_layout_from_output_plan = _handler_module.resolve_layout_from_output_plan
resolve_layout_from_output_paths = _handler_module.resolve_layout_from_output_paths
finalize_handler = _handler_module.handler
JOURNAL_PROXY_VALIDATED = _handler_module.JOURNAL_PROXY_VALIDATED
JOURNAL_FRAMES_VALIDATED = _handler_module.JOURNAL_FRAMES_VALIDATED
JOURNAL_METADATA_EXTRACTED = _handler_module.JOURNAL_METADATA_EXTRACTED
JOURNAL_MANIFEST_GENERATED = _handler_module.JOURNAL_MANIFEST_GENERATED
JOURNAL_COMPLETED = _handler_module.JOURNAL_COMPLETED


# ---------------------------------------------------------------------------
# Test fixtures / fakes
# ---------------------------------------------------------------------------


class FakeS3Client:
    """Fake raw boto3 S3 client.

    Records any cross-bucket copies (there should be none after the refactor)
    and serves ``head_object`` responses keyed by ``s3://bucket/key``.
    """

    def __init__(self) -> None:
        self.copies: list[dict] = []
        self.head_responses: dict[str, dict] = {}
        self.list_responses: dict[str, list[dict]] = {}

    def copy(
        self, copy_source: dict, dst_bucket: str, dst_key: str, ExtraArgs=None
    ) -> None:
        self.copies.append(
            {
                "source": copy_source,
                "dst_bucket": dst_bucket,
                "dst_key": dst_key,
                "extra": ExtraArgs,
            }
        )

    def head_object(self, Bucket: str, Key: str) -> dict:
        uri = f"s3://{Bucket}/{Key}"
        if uri in self.head_responses:
            return self.head_responses[uri]
        raise FileNotFoundError(f"Object not found: {uri}")

    def get_paginator(self, operation_name: str):
        if operation_name != "list_objects_v2":
            raise ValueError(f"Unsupported paginator: {operation_name}")
        client = self

        class _FakePaginator:
            def paginate(self, Bucket: str, Prefix: str):
                uri = f"s3://{Bucket}/{Prefix}"
                yield {"Contents": client.list_responses.get(uri, [])}

        return _FakePaginator()


@dataclass
class FakeS3Helpers:
    """Fake S3 helpers for testing."""

    head_responses: dict = field(default_factory=dict)
    list_responses: dict = field(default_factory=dict)
    json_responses: dict = field(default_factory=dict)
    client: Any = None

    def __post_init__(self) -> None:
        if self.client is None:
            self.client = FakeS3Client()
        # Mirror head/list responses onto the raw client (the handler calls
        # ctx.s3.client.head_object / ctx.s3.client.get_paginator).
        self.client.head_responses.update(self.head_responses)
        self.client.list_responses.update(self.list_responses)

    def get_json(self, s3_uri: str) -> dict:
        if s3_uri in self.json_responses:
            return self.json_responses[s3_uri]
        raise FileNotFoundError(f"Object not found: {s3_uri}")


@dataclass
class FakeAssetAccessor:
    """Fake four-axis asset accessor — records register calls (expected: none)."""

    registered: list = field(default_factory=list)
    register_error: Exception | None = None

    def register_representation(self, asset_id, **kwargs) -> dict:
        if self.register_error:
            raise self.register_error
        call = {"asset_id": asset_id, **kwargs}
        self.registered.append(call)
        return {
            "asset_id": asset_id,
            "representation_id": kwargs.get("representation_id")
            or f"rep-{len(self.registered)}",
            "purposes": kwargs.get("purposes", []),
        }


@dataclass
class FakeEventPublisher:
    """Fake event publisher for testing.

    Mirrors the real ``EventPublisher.publish(detail_type, detail)`` signature
    exactly (no ``**kwargs``) so a call using a stale keyword argument fails
    the same way it would against the real class.
    """

    published_events: list = field(default_factory=list)

    def publish(self, detail_type: str, detail: dict) -> None:
        self.published_events.append({"detail_type": detail_type, "detail": detail})


@dataclass
class FakeNodeContext:
    """Fake NodeContext for testing."""

    pipeline_id: str = "pipe-def456"
    execution_id: str = "exec-ghi789"
    correlation_id: str = "corr-jkl012"
    tenant_id: str = "t-abc123"
    node_id: str = "aws/mediaconvert-proxy-finalize"
    instance_id: str = "n_finalize_mc"
    version: str = "1.0.0"
    retry_attempt: int = 0
    parent_pipeline_id: str | None = None
    parent_execution_id: str | None = None
    config: dict = field(
        default_factory=lambda: {
            "register_artifact": True,
            "create_asset_version": True,
            "frame_interval_seconds": 1,
        }
    )
    assets: Any = None
    s3: Any = None
    time: Any = None
    events: Any = None
    http: Any = None
    logger: Any = None
    data_bucket: str = "mlake-dev-pipeline-data"
    derived_bucket: str = "mlake-dev-derived"
    execution_prefix: str = "executions/t-abc123/pipe-def456/exec-ghi789/"


@dataclass
class FakeNodeInput:
    """Fake NodeInput for testing."""

    data: dict = field(default_factory=dict)
    source_instance_id: str = "n_wait_mc"
    source_handle: str = ""
    artifacts: dict = field(default_factory=dict)


# ---------------------------------------------------------------------------
# Tests: validate_proxy_exists
# ---------------------------------------------------------------------------


class TestValidateProxyExists:
    """Tests for proxy.mp4 validation."""

    def test_proxy_exists_returns_metadata(self):
        """When proxy.mp4 exists, returns content metadata."""
        s3 = FakeS3Helpers(
            head_responses={
                "s3://mlake-dev-pipeline-data/output/proxy/proxy.mp4": {
                    "ContentLength": 5242880,
                    "ContentType": "video/mp4",
                    "LastModified": "2024-01-01T00:00:00Z",
                }
            }
        )
        ctx = FakeNodeContext(s3=s3)

        result = validate_proxy_exists(
            ctx, "mlake-dev-pipeline-data", "output/proxy/proxy.mp4"
        )

        assert result["content_length"] == 5242880
        assert result["content_type"] == "video/mp4"

    def test_proxy_missing_raises_error(self):
        """When proxy.mp4 does not exist, raises ProxyValidationError."""
        s3 = FakeS3Helpers()  # No head_responses → raises FileNotFoundError
        ctx = FakeNodeContext(s3=s3)

        with pytest.raises(ProxyValidationError, match="Proxy file not found"):
            validate_proxy_exists(
                ctx, "mlake-dev-pipeline-data", "output/proxy/proxy.mp4"
            )

    def test_empty_key_raises_error(self):
        """When no proxy key is provided, raises ProxyValidationError."""
        s3 = FakeS3Helpers()
        ctx = FakeNodeContext(s3=s3)

        with pytest.raises(ProxyValidationError, match="No proxy key provided"):
            validate_proxy_exists(ctx, "mlake-dev-pipeline-data", "")


# ---------------------------------------------------------------------------
# Tests: validate_frames_exist
# ---------------------------------------------------------------------------


class TestValidateFramesExist:
    """Tests for frame file validation."""

    def test_frames_exist_returns_sorted_list(self):
        """When frame files exist, returns sorted list of frame dicts."""
        s3 = FakeS3Helpers(
            list_responses={
                "s3://mlake-dev-pipeline-data/output/frames/": [
                    {"Key": "output/frames/frame_00002.jpg", "Size": 15000},
                    {"Key": "output/frames/frame_00000.jpg", "Size": 12000},
                    {"Key": "output/frames/frame_00001.jpg", "Size": 13000},
                ]
            }
        )
        ctx = FakeNodeContext(s3=s3)

        result = validate_frames_exist(ctx, "mlake-dev-pipeline-data", "output/frames/")

        assert len(result) == 3
        assert result[0]["key"] == "output/frames/frame_00000.jpg"
        assert result[1]["key"] == "output/frames/frame_00001.jpg"
        assert result[2]["key"] == "output/frames/frame_00002.jpg"

    def test_no_frames_raises_error(self):
        """When no frame files found, raises FrameValidationError."""
        s3 = FakeS3Helpers(
            list_responses={"s3://mlake-dev-pipeline-data/output/frames/": []}
        )
        ctx = FakeNodeContext(s3=s3)

        with pytest.raises(FrameValidationError, match="No frame files found"):
            validate_frames_exist(ctx, "mlake-dev-pipeline-data", "output/frames/")

    def test_empty_prefix_returns_empty_list(self):
        """When no frame prefix provided (frames disabled), returns empty list."""
        s3 = FakeS3Helpers()
        ctx = FakeNodeContext(s3=s3)

        result = validate_frames_exist(ctx, "mlake-dev-pipeline-data", "")

        assert result == []

    def test_excludes_prefix_directory_marker(self):
        """Directory markers (keys ending with /) are excluded from results."""
        s3 = FakeS3Helpers(
            list_responses={
                "s3://mlake-dev-pipeline-data/output/frames/": [
                    {"Key": "output/frames/", "Size": 0},
                    {"Key": "output/frames/frame_00000.jpg", "Size": 12000},
                ]
            }
        )
        ctx = FakeNodeContext(s3=s3)

        result = validate_frames_exist(ctx, "mlake-dev-pipeline-data", "output/frames/")

        assert len(result) == 1
        assert result[0]["key"] == "output/frames/frame_00000.jpg"

    def test_frame_count_matches_actual_files(self):
        """Frame count matches the number of actual frame files found."""
        frame_count = 10
        s3 = FakeS3Helpers(
            list_responses={
                "s3://mlake-dev-pipeline-data/output/frames/": [
                    {"Key": f"output/frames/frame_{i:05d}.jpg", "Size": 10000 + i}
                    for i in range(frame_count)
                ]
            }
        )
        ctx = FakeNodeContext(s3=s3)

        result = validate_frames_exist(ctx, "mlake-dev-pipeline-data", "output/frames/")

        assert len(result) == frame_count


# ---------------------------------------------------------------------------
# Tests: extract_technical_metadata
# ---------------------------------------------------------------------------


class TestExtractTechnicalMetadata:
    """Tests for technical metadata extraction."""

    def test_extracts_from_proxy_metadata_and_job_handle(self):
        """Extracts metadata from HeadObject response and job handle."""
        proxy_metadata = {"content_length": 5242880, "content_type": "video/mp4"}
        job_handle = {
            "event_source": "aws.mediaconvert",
            "job_id": "job-123",
            "metadata": {
                "video_codec": "H265",
                "output_width": 1920,
                "output_height": 1080,
                "max_bitrate_kbps": 5000,
                "duration_seconds": 120.5,
            },
        }
        ctx = FakeNodeContext(s3=FakeS3Helpers())

        result = extract_technical_metadata(ctx, proxy_metadata, job_handle, "")

        assert result["file_size_bytes"] == 5242880
        assert result["codec"] == "H265"
        assert result["resolution"]["width"] == 1920
        assert result["resolution"]["height"] == 1080
        assert result["bitrate_kbps"] == 5000
        assert result["duration_seconds"] == 120.5

    def test_enriches_from_terminal_event(self):
        """Enriches metadata from terminal event when available."""
        terminal_event_ref = "s3://bucket/events/terminal.json"
        terminal_event = {
            "detail": {
                "outputGroupDetails": [
                    {
                        "outputDetails": [
                            {
                                "videoDetails": {
                                    "widthInPx": 1920,
                                    "heightInPx": 1080,
                                },
                                "durationInMs": 125000,
                            }
                        ]
                    }
                ]
            }
        }
        s3 = FakeS3Helpers(json_responses={terminal_event_ref: terminal_event})
        ctx = FakeNodeContext(s3=s3)
        proxy_metadata = {"content_length": 5000000}
        job_handle = {"metadata": {}}

        result = extract_technical_metadata(
            ctx, proxy_metadata, job_handle, terminal_event_ref
        )

        assert result["resolution"]["width"] == 1920
        assert result["resolution"]["height"] == 1080
        assert result["duration_seconds"] == 125.0

    def test_multi_group_event_enriches_from_proxy_output_only(self):
        """2.x events carry proxy + frame-sequence groups; the frame group's
        320px videoDetails must not overwrite the proxy resolution."""
        terminal_event_ref = "s3://bucket/events/terminal.json"
        proxy_uri = "s3://bucket/exec/proxy/source_proxy.mp4"
        terminal_event = {
            "detail": {
                "outputGroupDetails": [
                    {
                        "outputDetails": [
                            {
                                "outputFilePaths": [proxy_uri],
                                "videoDetails": {
                                    "widthInPx": 1920,
                                    "heightInPx": 1080,
                                },
                                "durationInMs": 125000,
                            }
                        ]
                    },
                    {
                        "outputDetails": [
                            {
                                "outputFilePaths": [
                                    "s3://bucket/exec/frames/frame_0000001.jpg"
                                ],
                                "videoDetails": {
                                    "widthInPx": 320,
                                    "heightInPx": 180,
                                },
                                "durationInMs": 125000,
                            }
                        ]
                    },
                ]
            }
        }
        s3 = FakeS3Helpers(json_responses={terminal_event_ref: terminal_event})
        ctx = FakeNodeContext(s3=s3)

        result = extract_technical_metadata(
            ctx,
            {"content_length": 5000000},
            {"metadata": {}},
            terminal_event_ref,
            proxy_s3_uri=proxy_uri,
        )

        assert result["resolution"]["width"] == 1920
        assert result["resolution"]["height"] == 1080
        assert result["duration_seconds"] == 125.0

    def test_unmatched_proxy_uri_falls_back_to_all_outputs(self):
        """Convention-fallback proxy keys never appear in the event's
        outputFilePaths — enrichment then considers every output (1.0.0
        behavior) rather than silently skipping."""
        terminal_event_ref = "s3://bucket/events/terminal.json"
        terminal_event = {
            "detail": {
                "outputGroupDetails": [
                    {
                        "outputDetails": [
                            {
                                "outputFilePaths": ["s3://bucket/other/out.mp4"],
                                "videoDetails": {
                                    "widthInPx": 1280,
                                    "heightInPx": 720,
                                },
                                "durationInMs": 60000,
                            }
                        ]
                    }
                ]
            }
        }
        s3 = FakeS3Helpers(json_responses={terminal_event_ref: terminal_event})
        ctx = FakeNodeContext(s3=s3)

        result = extract_technical_metadata(
            ctx,
            {"content_length": 1000},
            {"metadata": {}},
            terminal_event_ref,
            proxy_s3_uri="s3://bucket/exec/proxy/convention_fallback.mp4",
        )

        assert result["resolution"]["width"] == 1280
        assert result["resolution"]["height"] == 720
        assert result["duration_seconds"] == 60.0

    def test_handles_missing_terminal_event_gracefully(self):
        """When terminal event cannot be read, proceeds with base metadata."""
        s3 = FakeS3Helpers()  # get_json will raise
        ctx = FakeNodeContext(s3=s3)
        proxy_metadata = {"content_length": 3000000}
        job_handle = {"metadata": {"video_codec": "H264"}}

        result = extract_technical_metadata(
            ctx, proxy_metadata, job_handle, "s3://bucket/missing.json"
        )

        assert result["file_size_bytes"] == 3000000
        assert result["codec"] == "H264"


# ---------------------------------------------------------------------------
# Tests: generate_frame_manifest
# ---------------------------------------------------------------------------


class TestGenerateFrameManifest:
    """Tests for frame manifest generation."""

    def test_generates_manifest_with_correct_timecodes(self):
        """Frame timecodes are computed from index * interval_seconds."""
        frame_files = [
            {"key": "frames/frame_00000.jpg", "size_bytes": 10000},
            {"key": "frames/frame_00001.jpg", "size_bytes": 11000},
            {"key": "frames/frame_00002.jpg", "size_bytes": 12000},
        ]

        manifest = generate_frame_manifest(
            frame_files=frame_files,
            data_bucket="test-bucket",
            frame_prefix="frames/",
            source_asset_id="asset-123",
            interval_seconds=2,
            frame_format="JPEG",
            frame_width=320,
        )

        assert manifest["total_frames"] == 3
        assert manifest["frames"][0]["timecode"] == "00:00:00:00"
        assert manifest["frames"][1]["timecode"] == "00:00:02:00"
        assert manifest["frames"][2]["timecode"] == "00:00:04:00"

    def test_float_interval_does_not_break_timecode_formatting(self):
        """A float interval must not reach the ``:02d`` timecode formatting.

        The config schema says integer, but a hand-written pipeline config or an
        output-plan frame entry can still supply 2.0 — which used to raise
        ValueError and fail the whole finalize over a cosmetic timecode. The
        manifest still echoes the value it was given."""
        frame_files = [
            {"key": "frames/frame_00000.jpg", "size_bytes": 1},
            {"key": "frames/frame_00001.jpg", "size_bytes": 1},
        ]

        manifest = generate_frame_manifest(
            frame_files=frame_files,
            data_bucket="test-bucket",
            frame_prefix="frames/",
            source_asset_id="asset-123",
            interval_seconds=2.0,
        )

        assert manifest["frames"][1]["timecode"] == "00:00:02:00"
        assert manifest["interval_seconds"] == 2.0

    def test_manifest_s3_uris_are_correct(self):
        """Each frame entry has the correct S3 URI."""
        frame_files = [
            {"key": "output/frames/frame_00000.jpg", "size_bytes": 10000},
        ]

        manifest = generate_frame_manifest(
            frame_files=frame_files,
            data_bucket="my-bucket",
            frame_prefix="output/frames/",
            source_asset_id="asset-456",
            interval_seconds=1,
        )

        assert (
            manifest["frames"][0]["s3_uri"]
            == "s3://my-bucket/output/frames/frame_00000.jpg"
        )

    def test_manifest_metadata_fields(self):
        """Manifest contains correct metadata fields."""
        frame_files = [{"key": "f/frame_00000.png", "size_bytes": 5000}]

        manifest = generate_frame_manifest(
            frame_files=frame_files,
            data_bucket="bucket",
            frame_prefix="f/",
            source_asset_id="asset-789",
            interval_seconds=5,
            frame_format="PNG",
            frame_width=640,
        )

        assert manifest["version"] == "1.0"
        assert manifest["source_asset_id"] == "asset-789"
        assert manifest["interval_seconds"] == 5
        assert manifest["format"] == "PNG"
        assert manifest["width"] == 640

    def test_large_timecodes_format_correctly(self):
        """Timecodes for long videos format hours/minutes correctly."""
        frame_files = [
            {"key": f"f/frame_{i:05d}.jpg", "size_bytes": 1000} for i in range(3662)
        ]

        manifest = generate_frame_manifest(
            frame_files=frame_files,
            data_bucket="bucket",
            frame_prefix="f/",
            source_asset_id="asset-long",
            interval_seconds=1,
        )

        assert manifest["frames"][3661]["timecode"] == "01:01:01:00"

    def test_empty_frame_list_produces_empty_manifest(self):
        """Empty frame list produces manifest with zero frames."""
        manifest = generate_frame_manifest(
            frame_files=[],
            data_bucket="bucket",
            frame_prefix="f/",
            source_asset_id="asset-empty",
            interval_seconds=1,
        )

        assert manifest["total_frames"] == 0
        assert manifest["frames"] == []


# ---------------------------------------------------------------------------
# Tests: output contract — output_location + technical, no copy/register
# ---------------------------------------------------------------------------


def _make_complete_inputs() -> FakeNodeInput:
    return FakeNodeInput(
        data={
            "job_handle": {
                "event_source": "aws.mediaconvert",
                "job_id": "job-456",
                "metadata": {
                    "source_asset_id": "asset-xyz",
                    "video_codec": "H265",
                    "output_width": 1920,
                    "output_height": 1080,
                    "max_bitrate_kbps": 5000,
                    "frame_format": "JPEG",
                    "frame_width": 320,
                },
            },
            "terminal_status": "COMPLETE",
            "terminal_event_ref": "",
            "output_paths": {
                "proxy_prefix": "output/proxy",
                "frame_prefix": "output/frames/",
            },
            "completed_at": "2024-06-15T12:00:00Z",
        }
    )


def _make_complete_s3() -> FakeS3Helpers:
    return FakeS3Helpers(
        head_responses={
            "s3://mlake-dev-pipeline-data/output/proxy/proxy.mp4": {
                "ContentLength": 10000000,
                "ContentType": "video/mp4",
            }
        },
        list_responses={
            "s3://mlake-dev-pipeline-data/output/frames/": [
                {"Key": "output/frames/frame_00000.jpg", "Size": 10000},
                {"Key": "output/frames/frame_00001.jpg", "Size": 11000},
            ]
        },
    )


class TestOutputContract:
    """Finalize emits the transcode output location + technical; no copy/register."""

    def test_emits_output_location_in_connector_bucket(self):
        s3 = _make_complete_s3()
        assets = FakeAssetAccessor()
        ctx = FakeNodeContext(
            s3=s3, assets=assets, logger=MagicMock(), events=FakeEventPublisher()
        )

        result = finalize_handler.__wrapped__(ctx, _make_complete_inputs())

        loc = result.data["output_location"]
        assert loc["bucket"] == "mlake-dev-pipeline-data"
        assert loc["key"] == "output/proxy/proxy.mp4"
        assert loc["uri"] == "s3://mlake-dev-pipeline-data/output/proxy/proxy.mp4"

    def test_emits_technical_metadata(self):
        s3 = _make_complete_s3()
        ctx = FakeNodeContext(
            s3=s3,
            assets=FakeAssetAccessor(),
            logger=MagicMock(),
            events=FakeEventPublisher(),
        )

        result = finalize_handler.__wrapped__(ctx, _make_complete_inputs())

        technical = result.data["technical"]
        assert technical["codec"] == "H265"
        assert technical["file_size_bytes"] == 10000000

    def test_emits_source_asset_id_passthrough(self):
        """source_asset_id is forwarded at the top level for the downstream s3-copy."""
        s3 = _make_complete_s3()
        ctx = FakeNodeContext(
            s3=s3,
            assets=FakeAssetAccessor(),
            logger=MagicMock(),
            events=FakeEventPublisher(),
        )

        result = finalize_handler.__wrapped__(ctx, _make_complete_inputs())

        assert result.data["source_asset_id"] == "asset-xyz"

    def test_does_not_copy_to_derived(self):
        s3 = _make_complete_s3()
        ctx = FakeNodeContext(
            s3=s3,
            assets=FakeAssetAccessor(),
            logger=MagicMock(),
            events=FakeEventPublisher(),
        )

        finalize_handler.__wrapped__(ctx, _make_complete_inputs())

        assert s3.client.copies == []

    def test_does_not_register_representation(self):
        s3 = _make_complete_s3()
        assets = FakeAssetAccessor()
        ctx = FakeNodeContext(
            s3=s3, assets=assets, logger=MagicMock(), events=FakeEventPublisher()
        )

        finalize_handler.__wrapped__(ctx, _make_complete_inputs())

        assert assets.registered == []

    def test_uses_explicit_output_key_when_present(self):
        """The producer's explicit proxy_key/output_bucket take precedence."""
        s3 = FakeS3Helpers(
            head_responses={
                "s3://connector-bkt/some/where/source-name.mp4": {
                    "ContentLength": 7777,
                    "ContentType": "video/mp4",
                }
            },
            list_responses={},
        )
        ctx = FakeNodeContext(
            s3=s3,
            assets=FakeAssetAccessor(),
            logger=MagicMock(),
            events=FakeEventPublisher(),
        )
        inputs = FakeNodeInput(
            data={
                "job_handle": {"metadata": {"source_asset_id": "asset-xyz"}},
                "terminal_status": "COMPLETE",
                "terminal_event_ref": "",
                "output_paths": {
                    "output_bucket": "connector-bkt",
                    "proxy_key": "some/where/source-name.mp4",
                    "frame_prefix": "",
                },
                "completed_at": "2024-06-15T12:00:00Z",
            }
        )

        result = finalize_handler.__wrapped__(ctx, inputs)

        loc = result.data["output_location"]
        assert loc["bucket"] == "connector-bkt"
        assert loc["key"] == "some/where/source-name.mp4"
        assert loc["uri"] == "s3://connector-bkt/some/where/source-name.mp4"


# ---------------------------------------------------------------------------
# Tests: ProxyTranscodeCompleted event emission
# ---------------------------------------------------------------------------


class TestProxyTranscodeCompletedEvent:
    """Tests for ProxyTranscodeCompleted domain event emission."""

    def test_emits_event_with_correct_fields(self):
        """Handler emits ProxyTranscodeCompleted event with all required fields."""
        events = FakeEventPublisher()
        s3 = FakeS3Helpers(
            head_responses={
                "s3://mlake-dev-pipeline-data/output/proxy/proxy.mp4": {
                    "ContentLength": 5000000,
                    "ContentType": "video/mp4",
                }
            },
            list_responses={
                "s3://mlake-dev-pipeline-data/output/frames/": [
                    {"Key": "output/frames/frame_00000.jpg", "Size": 10000},
                    {"Key": "output/frames/frame_00001.jpg", "Size": 11000},
                ]
            },
        )
        ctx = FakeNodeContext(
            s3=s3, events=events, assets=FakeAssetAccessor(), logger=MagicMock()
        )
        inputs = FakeNodeInput(
            data={
                "job_handle": {
                    "event_source": "aws.mediaconvert",
                    "job_id": "job-123",
                    "metadata": {"source_asset_id": "asset-abc"},
                },
                "terminal_status": "COMPLETE",
                "terminal_event_ref": "",
                "output_paths": {
                    "proxy_prefix": "output/proxy",
                    "frame_prefix": "output/frames/",
                },
                "completed_at": "2024-01-01T00:00:00Z",
            }
        )

        finalize_handler.__wrapped__(ctx, inputs)

        assert len(events.published_events) == 1
        event = events.published_events[0]
        assert event["detail_type"] == "ProxyTranscodeCompleted"
        assert event["detail"]["tenant_id"] == "t-abc123"
        assert event["detail"]["pipeline_id"] == "pipe-def456"
        assert event["detail"]["execution_id"] == "exec-ghi789"
        assert event["detail"]["correlation_id"] == "corr-jkl012"
        assert event["detail"]["source_asset_id"] == "asset-abc"
        assert event["detail"]["frame_count"] == 2
        assert event["detail"]["completed_at"] == "2024-01-01T00:00:00Z"


# ---------------------------------------------------------------------------
# Tests: Full handler integration
# ---------------------------------------------------------------------------


class TestHandlerIntegration:
    """Integration tests for the full handler flow."""

    def test_full_flow_emits_location_technical_and_manifest(self):
        """Full handler flow: output_location + technical + frame manifest, no copy/register."""
        events = FakeEventPublisher()
        assets = FakeAssetAccessor()
        s3 = FakeS3Helpers(
            head_responses={
                "s3://mlake-dev-pipeline-data/output/proxy/proxy.mp4": {
                    "ContentLength": 10000000,
                    "ContentType": "video/mp4",
                }
            },
            list_responses={
                "s3://mlake-dev-pipeline-data/output/frames/": [
                    {"Key": "output/frames/frame_00000.jpg", "Size": 10000},
                    {"Key": "output/frames/frame_00001.jpg", "Size": 11000},
                    {"Key": "output/frames/frame_00002.jpg", "Size": 12000},
                ]
            },
        )
        ctx = FakeNodeContext(
            s3=s3,
            events=events,
            assets=assets,
            logger=MagicMock(),
            config={
                "register_artifact": True,
                "create_asset_version": True,
                "frame_interval_seconds": 2,
            },
        )

        result = finalize_handler.__wrapped__(ctx, _make_complete_inputs())

        # Output location is the transcode output in the connector/data bucket.
        loc = result.data["output_location"]
        assert loc["uri"] == "s3://mlake-dev-pipeline-data/output/proxy/proxy.mp4"
        assert loc["bucket"] == "mlake-dev-pipeline-data"
        assert loc["key"] == "output/proxy/proxy.mp4"

        # Technical metadata is probed and emitted.
        assert result.data["technical"]["codec"] == "H265"

        # Frame manifest.
        manifest = result.data["frame_manifest"]
        assert manifest["total_frames"] == 3
        assert manifest["interval_seconds"] == 2

        # No copy to Derived, no representation registered (moved downstream).
        assert s3.client.copies == []
        assert assets.registered == []

        # Event still emitted.
        assert len(events.published_events) == 1

    def test_flow_without_asset_service(self):
        """Handler still emits output_location + technical when no asset service is wired."""
        events = FakeEventPublisher()
        s3 = FakeS3Helpers(
            head_responses={
                "s3://mlake-dev-pipeline-data/output/proxy/proxy.mp4": {
                    "ContentLength": 5000000,
                    "ContentType": "video/mp4",
                }
            },
            list_responses={
                "s3://mlake-dev-pipeline-data/output/frames/": [
                    {"Key": "output/frames/frame_00000.jpg", "Size": 10000},
                ]
            },
        )
        ctx = FakeNodeContext(
            s3=s3,
            events=events,
            assets=None,  # No asset service
            logger=MagicMock(),
            config={
                "register_artifact": False,
                "create_asset_version": False,
                "frame_interval_seconds": 1,
            },
        )
        inputs = FakeNodeInput(
            data={
                "job_handle": {
                    "event_source": "aws.mediaconvert",
                    "job_id": "job-789",
                    "metadata": {},
                },
                "terminal_status": "COMPLETE",
                "terminal_event_ref": "",
                "output_paths": {
                    "proxy_prefix": "output/proxy",
                    "frame_prefix": "output/frames/",
                },
                "completed_at": "2024-06-15T12:00:00Z",
            }
        )

        result = finalize_handler.__wrapped__(ctx, inputs)

        assert result.data["output_location"]["uri"].startswith(
            "s3://mlake-dev-pipeline-data/"
        )
        assert "technical" in result.data
        assert len(events.published_events) == 1


# ---------------------------------------------------------------------------
# Tests: 1.1.0 — mediaconvert-submit 2.x output_plan job-handle shape
# ---------------------------------------------------------------------------

_PLAN_BUCKET = "mlake-dev-pipeline-data"
_PLAN_PROXY_PREFIX = (
    "executions/t-abc123/pipe-def456/exec-ghi789/n_submit/outputs/00_proxy/"
)
_PLAN_FRAMES_PREFIX = (
    "executions/t-abc123/pipe-def456/exec-ghi789/n_submit/outputs/01_frames/"
)


def _make_output_plan() -> list[dict]:
    return [
        {
            "index": 0,
            "kind": "proxy_video",
            "name": "proxy",
            "name_modifier": "_proxy",
            "output_bucket": _PLAN_BUCKET,
            "output_prefix": _PLAN_PROXY_PREFIX,
            "codec": "H265",
            "rate_control": "QVBR",
            "quality_level": 7,
            "max_height": 1080,
            "max_bitrate_kbps": 5000,
            "container": "MP4",
            "audio_codec": "AAC",
            "audio_bitrate_kbps": 128,
            "audio_channels": 2,
            "audio_sample_rate": 48000,
        },
        {
            "index": 1,
            "kind": "frame_sequence",
            "name": "frames",
            "name_modifier": "frame_",
            "output_bucket": _PLAN_BUCKET,
            "output_prefix": _PLAN_FRAMES_PREFIX,
            "format": "JPEG",
            "interval_seconds": 5,
            "width": 320,
        },
    ]


def _make_plan_inputs(output_paths: dict | None = None) -> FakeNodeInput:
    return FakeNodeInput(
        data={
            "job_handle": {
                "event_source": "aws.mediaconvert",
                "job_id": "job-v2-789",
                "metadata": {
                    "source_asset_id": "asset-v2",
                    "source_representation_id": "rep-src",
                    "source_uri": "s3://ingest/masters/show-101.mxf",
                    "source_basename": "show-101",
                    "output_plan": _make_output_plan(),
                },
            },
            "terminal_status": "COMPLETE",
            "terminal_event_ref": "",
            "output_paths": output_paths
            or {
                "output_bucket": _PLAN_BUCKET,
                "proxy_uri": f"s3://{_PLAN_BUCKET}/{_PLAN_PROXY_PREFIX}show-101_proxy.mp4",
                "proxy_key": f"{_PLAN_PROXY_PREFIX}show-101_proxy.mp4",
            },
            "completed_at": "2026-07-20T12:00:00Z",
        }
    )


def _make_plan_s3() -> FakeS3Helpers:
    return FakeS3Helpers(
        head_responses={
            f"s3://{_PLAN_BUCKET}/{_PLAN_PROXY_PREFIX}show-101_proxy.mp4": {
                "ContentLength": 20000000,
                "ContentType": "video/mp4",
            }
        },
        list_responses={
            f"s3://{_PLAN_BUCKET}/{_PLAN_FRAMES_PREFIX}": [
                {
                    "Key": f"{_PLAN_FRAMES_PREFIX}show-101frame_.0000001.jpg",
                    "Size": 9000,
                },
                {
                    "Key": f"{_PLAN_FRAMES_PREFIX}show-101frame_.0000002.jpg",
                    "Size": 9100,
                },
            ]
        },
    )


class TestOutputPlanShape:
    """Finalize resolves proxy + frames from a 2.x output_plan job handle."""

    def test_resolves_proxy_from_router_primary_path(self):
        ctx = FakeNodeContext(
            s3=_make_plan_s3(),
            assets=FakeAssetAccessor(),
            logger=MagicMock(),
            events=FakeEventPublisher(),
        )
        result = finalize_handler.__wrapped__(ctx, _make_plan_inputs())

        loc = result.data["output_location"]
        assert loc["bucket"] == _PLAN_BUCKET
        assert loc["key"] == f"{_PLAN_PROXY_PREFIX}show-101_proxy.mp4"

    def test_frame_manifest_uses_plan_entry_settings(self):
        ctx = FakeNodeContext(
            s3=_make_plan_s3(),
            assets=FakeAssetAccessor(),
            logger=MagicMock(),
            events=FakeEventPublisher(),
        )
        result = finalize_handler.__wrapped__(ctx, _make_plan_inputs())

        manifest = result.data["frame_manifest"]
        assert manifest["total_frames"] == 2
        # interval/format/width come from the frame_sequence plan entry, not
        # the node config (config default is 1s).
        assert manifest["interval_seconds"] == 5
        assert manifest["format"] == "JPEG"
        assert manifest["width"] == 320
        assert manifest["frames"][1]["timecode"] == "00:00:05:00"

    def test_technical_prefers_plan_codec_and_bitrate(self):
        ctx = FakeNodeContext(
            s3=_make_plan_s3(),
            assets=FakeAssetAccessor(),
            logger=MagicMock(),
            events=FakeEventPublisher(),
        )
        result = finalize_handler.__wrapped__(ctx, _make_plan_inputs())

        technical = result.data["technical"]
        assert technical["codec"] == "H265"
        assert technical["bitrate_kbps"] == 5000
        assert technical["file_size_bytes"] == 20000000

    def test_ignores_router_primary_path_from_frame_group(self):
        """When the router's first output path is a frame image (frame group
        listed first in the terminal event), the proxy is located from the
        terminal event's full path list instead."""
        frame_uri = (
            f"s3://{_PLAN_BUCKET}/{_PLAN_FRAMES_PREFIX}show-101frame_.0000001.jpg"
        )
        proxy_uri = f"s3://{_PLAN_BUCKET}/{_PLAN_PROXY_PREFIX}show-101_proxy.mp4"
        s3 = _make_plan_s3()
        s3.json_responses["s3://evt/terminal.json"] = {
            "detail": {
                "outputGroupDetails": [
                    {"outputDetails": [{"outputFilePaths": [frame_uri]}]},
                    {"outputDetails": [{"outputFilePaths": [proxy_uri]}]},
                ]
            }
        }
        inputs = _make_plan_inputs(
            output_paths={"output_bucket": _PLAN_BUCKET, "proxy_uri": frame_uri}
        )
        inputs.data["terminal_event_ref"] = "s3://evt/terminal.json"
        ctx = FakeNodeContext(
            s3=s3,
            assets=FakeAssetAccessor(),
            logger=MagicMock(),
            events=FakeEventPublisher(),
        )
        result = finalize_handler.__wrapped__(ctx, inputs)

        assert result.data["output_location"]["uri"] == proxy_uri

    def test_convention_fallback_when_no_actual_paths(self):
        """With no router path and no terminal event, the proxy key falls back
        to the MediaConvert naming convention from the plan entry."""
        inputs = _make_plan_inputs(output_paths={})
        ctx = FakeNodeContext(
            s3=_make_plan_s3(),
            assets=FakeAssetAccessor(),
            logger=MagicMock(),
            events=FakeEventPublisher(),
        )
        result = finalize_handler.__wrapped__(ctx, inputs)

        assert (
            result.data["output_location"]["key"]
            == f"{_PLAN_PROXY_PREFIX}show-101_proxy.mp4"
        )

    def test_proxy_only_plan_skips_frames(self):
        """A plan without a frame_sequence entry produces an empty manifest."""
        inputs = _make_plan_inputs()
        inputs.data["job_handle"]["metadata"]["output_plan"] = [_make_output_plan()[0]]
        ctx = FakeNodeContext(
            s3=_make_plan_s3(),
            assets=FakeAssetAccessor(),
            logger=MagicMock(),
            events=FakeEventPublisher(),
        )
        result = finalize_handler.__wrapped__(ctx, inputs)

        assert result.data["frame_manifest"]["total_frames"] == 0


class TestResolveLayoutHelpers:
    def test_output_paths_layout_matches_1x_behavior(self):
        ctx = FakeNodeContext(s3=FakeS3Helpers())
        layout = resolve_layout_from_output_paths(
            ctx, {"proxy_prefix": "out/proxy", "frame_prefix": "out/frames/"}
        )
        assert layout["data_bucket"] == "mlake-dev-pipeline-data"
        assert layout["proxy_key"] == "out/proxy/proxy.mp4"
        assert layout["frame_prefix"] == "out/frames/"

    def test_output_plan_layout_carries_frame_settings(self):
        ctx = FakeNodeContext(s3=FakeS3Helpers())
        layout = resolve_layout_from_output_plan(
            ctx,
            _make_output_plan(),
            {},
            {"source_basename": "show-101"},
            "",
        )
        assert layout["frame_prefix"] == _PLAN_FRAMES_PREFIX
        assert layout["frame_interval_seconds"] == 5
        assert layout["frame_format"] == "JPEG"
        assert layout["frame_width"] == 320
        assert layout["plan_proxy_entry"]["codec"] == "H265"


# ---------------------------------------------------------------------------
# Tests: 1.2.0 — audio_stem plan entry (mediaconvert-submit 2.1.0)
# ---------------------------------------------------------------------------


_PLAN_STEM_PREFIX = (
    "executions/t-abc123/pipe-def456/exec-ghi789/n_submit/outputs/02_stem/"
)


def _make_stem_plan() -> list[dict]:
    """Proxy + frames + a full-length AAC audio stem."""
    return [
        *_make_output_plan(),
        {
            "index": 2,
            "kind": "audio_stem",
            "name": "stem",
            "name_modifier": "_stem",
            "output_bucket": _PLAN_BUCKET,
            "output_prefix": _PLAN_STEM_PREFIX,
            "container": "MP4",
            "audio_codec": "AAC",
            "audio_bitrate_kbps": 128,
            "audio_channels": 2,
            "audio_sample_rate": 48000,
        },
    ]


def _make_stem_inputs(terminal_event_ref: str = "") -> FakeNodeInput:
    inputs = _make_plan_inputs()
    inputs.data["job_handle"]["metadata"]["output_plan"] = _make_stem_plan()
    inputs.data["terminal_event_ref"] = terminal_event_ref
    return inputs


def _make_stem_s3(**extra_json: dict) -> FakeS3Helpers:
    s3 = _make_plan_s3()
    s3.client.head_responses[
        f"s3://{_PLAN_BUCKET}/{_PLAN_STEM_PREFIX}show-101_stem.mp4"
    ] = {"ContentLength": 2_100_000, "ContentType": "audio/mp4"}
    s3.json_responses.update(extra_json)
    return s3


class TestAudioStemFinalize:
    """1.2.0 emits the stem location + audio technical alongside the proxy."""

    def _run(self, s3: FakeS3Helpers, inputs: FakeNodeInput):
        ctx = FakeNodeContext(
            s3=s3,
            assets=FakeAssetAccessor(),
            logger=MagicMock(),
            events=FakeEventPublisher(),
        )
        return finalize_handler.__wrapped__(ctx, inputs)

    def test_layout_resolves_stem_by_convention(self):
        ctx = FakeNodeContext(
            s3=_make_stem_s3(),
            assets=FakeAssetAccessor(),
            logger=MagicMock(),
            events=FakeEventPublisher(),
        )
        layout = resolve_layout_from_output_plan(
            ctx,
            _make_stem_plan(),
            {},
            {"source_basename": "show-101"},
            "",
        )
        assert layout["stem_key"] == f"{_PLAN_STEM_PREFIX}show-101_stem.mp4"
        # The proxy resolution is untouched by the third plan entry.
        assert layout["proxy_key"].endswith("show-101_proxy.mp4")

    def test_emits_stem_location_and_audio_technical(self):
        result = self._run(_make_stem_s3(), _make_stem_inputs())

        loc = result.data["audio_stem_location"]
        assert loc == {
            "uri": f"s3://{_PLAN_BUCKET}/{_PLAN_STEM_PREFIX}show-101_stem.mp4",
            "bucket": _PLAN_BUCKET,
            "key": f"{_PLAN_STEM_PREFIX}show-101_stem.mp4",
        }
        tech = result.data["audio_technical"]
        assert tech["mediaType"] == "audio"
        assert tech["codec"] == "AAC"
        assert tech["content_type"] == "audio/mp4"
        assert tech["file_size_bytes"] == 2_100_000
        # The PROXY technical is unchanged — the stem never overwrites it.
        assert result.data["technical"]["codec"] == "H265"

    def test_stem_duration_comes_from_its_own_event_output(self):
        """durationInMs is matched by the STEM's file path, so the proxy's
        (video-conformed, shorter) duration can never be mistaken for it."""
        terminal_ref = "s3://mlake-dev-pipeline-data/events/terminal.json"
        stem_uri = f"s3://{_PLAN_BUCKET}/{_PLAN_STEM_PREFIX}show-101_stem.mp4"
        proxy_uri = f"s3://{_PLAN_BUCKET}/{_PLAN_PROXY_PREFIX}show-101_proxy.mp4"
        terminal_event = {
            "detail": {
                "outputGroupDetails": [
                    {
                        "outputDetails": [
                            {
                                "outputFilePaths": [proxy_uri],
                                "durationInMs": 18_000,
                                "videoDetails": {"widthInPx": 1920, "heightInPx": 1080},
                            }
                        ]
                    },
                    {
                        "outputDetails": [
                            {"outputFilePaths": [stem_uri], "durationInMs": 130_603}
                        ]
                    },
                ]
            }
        }
        s3 = _make_stem_s3(**{terminal_ref: terminal_event})

        result = self._run(s3, _make_stem_inputs(terminal_event_ref=terminal_ref))

        assert result.data["audio_technical"]["duration_seconds"] == 130.603
        # Proxy duration stays the proxy's own.
        assert result.data["technical"]["duration_seconds"] == 18.0

    def test_no_stem_in_plan_emits_none(self):
        """2.x plans without a stem (and 1.x flat shapes) are unaffected."""
        result = self._run(_make_plan_s3(), _make_plan_inputs())
        assert result.data["audio_stem_location"] is None
        assert result.data["audio_technical"] is None

    def test_missing_stem_object_fails_the_finalize(self):
        """A COMPLETE job that promised a stem but produced none is an error."""
        s3 = _make_plan_s3()  # no stem head_response registered
        with pytest.raises(Exception, match="Audio stem not found"):
            self._run(s3, _make_stem_inputs())


# ---------------------------------------------------------------------------
# Tests: 1.2.1 — frames-only jobs (no proxy_video plan entry)
# ---------------------------------------------------------------------------


def _make_frames_only_inputs() -> FakeNodeInput:
    """A 2.x handle whose plan carries ONLY the frame sequence — the shape the
    two-job split produces (padded proxies run in a separate job because
    PadVideo requires every output group to carry an audio output)."""
    inputs = _make_plan_inputs(output_paths={"output_bucket": _PLAN_BUCKET})
    frames_entry = [e for e in _make_output_plan() if e["kind"] == "frame_sequence"]
    inputs.data["job_handle"]["metadata"]["output_plan"] = frames_entry
    return inputs


class TestFramesOnlyJob:
    """1.2.1 tolerates plans without a proxy_video entry."""

    def _run(self, s3: FakeS3Helpers, inputs: FakeNodeInput):
        events = FakeEventPublisher()
        ctx = FakeNodeContext(
            s3=s3, assets=FakeAssetAccessor(), logger=MagicMock(), events=events
        )
        return finalize_handler.__wrapped__(ctx, inputs), events

    def test_frames_only_plan_succeeds_without_proxy(self):
        result, _ = self._run(_make_plan_s3(), _make_frames_only_inputs())
        assert result.data["output_location"] is None
        assert result.data["technical"] == {}
        # Frames are still validated + manifested exactly as before.
        assert result.data["frame_manifest"]["total_frames"] == 2
        assert result.data["source_asset_id"] == "asset-v2"

    def test_frames_only_plan_publishes_no_proxy_event(self):
        _, events = self._run(_make_plan_s3(), _make_frames_only_inputs())
        assert events.published_events == []

    def test_proxy_plans_unchanged(self):
        """Regression: a plan WITH a proxy keeps 1.2.0 behavior end to end."""
        result, events = self._run(_make_plan_s3(), _make_plan_inputs())
        assert result.data["output_location"]["key"].endswith("show-101_proxy.mp4")
        assert result.data["technical"]["codec"] == "H265"
        assert len(events.published_events) == 1

    def test_1x_flat_handles_still_require_a_proxy(self):
        """The proxy-optional path is scoped to 2.x plans — a 1.x flat handle
        with no proxy key keeps failing loudly (unchanged behavior)."""
        inputs = _make_complete_inputs()
        inputs.data["output_paths"] = {"frame_prefix": "output/frames/"}
        s3 = _make_complete_s3()
        ctx = FakeNodeContext(
            s3=s3,
            assets=FakeAssetAccessor(),
            logger=MagicMock(),
            events=FakeEventPublisher(),
        )
        with pytest.raises(Exception, match="[Pp]roxy"):
            finalize_handler.__wrapped__(ctx, inputs)
