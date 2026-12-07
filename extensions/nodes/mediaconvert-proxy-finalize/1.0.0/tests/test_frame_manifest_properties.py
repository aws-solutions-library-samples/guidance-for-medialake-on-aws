"""Property-based tests for frame manifest generation.


Frame manifest completeness

For any list of frame files at an S3 prefix, the generated frame manifest JSON
SHALL contain an entry for every frame file with its correct S3 path and computed
timestamp based on the frame interval.
"""

from __future__ import annotations

import sys
from pathlib import Path

from hypothesis import given, settings, assume
from hypothesis import strategies as st

# Add the src directory to the path so we can import the module directly
sys.path.insert(0, str(Path(__file__).parent.parent / "src"))

# Reuse the version-unique handler module loaded by test_handler (avoids the
# bare-``handler`` sys.modules collision with the 1.0.0 suite).
import importlib.util

_HANDLER_PATH = str(Path(__file__).parent.parent / "src" / "handler.py")
_MODULE_NAME = "mediaconvert_proxy_finalize_handler_1_1_0"
if _MODULE_NAME in sys.modules:
    _handler_module = sys.modules[_MODULE_NAME]
else:
    _spec = importlib.util.spec_from_file_location(_MODULE_NAME, _HANDLER_PATH)
    assert _spec is not None and _spec.loader is not None
    _handler_module = importlib.util.module_from_spec(_spec)
    sys.modules[_MODULE_NAME] = _handler_module
    _spec.loader.exec_module(_handler_module)

generate_frame_manifest = _handler_module.generate_frame_manifest


# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------

# Valid S3 bucket names
_bucket_chars = st.text(
    alphabet="abcdefghijklmnopqrstuvwxyz0123456789-",
    min_size=3,
    max_size=63,
).filter(
    lambda s: not s.startswith("-")
    and not s.endswith("-")
    and "--" not in s
    and len(s) >= 3
)


@st.composite
def valid_bucket_names(draw: st.DrawFn) -> str:
    """Generate valid S3 bucket names."""
    start = draw(st.sampled_from("abcdefghijklmnopqrstuvwxyz0123456789"))
    middle = draw(
        st.text(
            alphabet="abcdefghijklmnopqrstuvwxyz0123456789-",
            min_size=1,
            max_size=50,
        )
    )
    end = draw(st.sampled_from("abcdefghijklmnopqrstuvwxyz0123456789"))
    name = start + middle + end
    assume(3 <= len(name) <= 63)
    assume("--" not in name)
    return name


@st.composite
def valid_frame_prefix(draw: st.DrawFn) -> str:
    """Generate a valid S3 prefix for frame files."""
    segments = draw(
        st.lists(
            st.text(
                alphabet="abcdefghijklmnopqrstuvwxyz0123456789-_",
                min_size=1,
                max_size=20,
            ),
            min_size=1,
            max_size=4,
        )
    )
    return "/".join(segments) + "/"


@st.composite
def valid_frame_files(draw: st.DrawFn, prefix: str) -> list[dict]:
    """Generate a list of frame file dicts at a given prefix."""
    count = draw(st.integers(min_value=1, max_value=50))
    extension = draw(st.sampled_from(["jpg", "jpeg", "png"]))
    files = []
    for i in range(count):
        key = f"{prefix}frame_{i:05d}.{extension}"
        size = draw(st.integers(min_value=1000, max_value=500000))
        files.append({"key": key, "size_bytes": size})
    return files


# ---------------------------------------------------------------------------
# Property tests
# ---------------------------------------------------------------------------


class TestFrameManifestCompletenessProperty:
    """Frame manifest completeness.


    For any list of frame files at an S3 prefix, the generated frame manifest
    JSON SHALL contain an entry for every frame file with its correct S3 path
    and computed timestamp based on the frame interval.
    """

    @settings(max_examples=200)
    @given(
        bucket=valid_bucket_names(),
        prefix=valid_frame_prefix(),
        interval=st.integers(min_value=1, max_value=60),
        frame_format=st.sampled_from(["JPEG", "PNG"]),
        frame_width=st.integers(min_value=64, max_value=1920),
        num_frames=st.integers(min_value=1, max_value=50),
    )
    def test_manifest_contains_entry_for_every_frame(
        self,
        bucket: str,
        prefix: str,
        interval: int,
        frame_format: str,
        frame_width: int,
        num_frames: int,
    ) -> None:
        """Manifest has exactly one entry per frame file."""
        ext = "jpg" if frame_format == "JPEG" else "png"
        frame_files = [
            {"key": f"{prefix}frame_{i:05d}.{ext}", "size_bytes": 10000 + i}
            for i in range(num_frames)
        ]

        manifest = generate_frame_manifest(
            frame_files=frame_files,
            data_bucket=bucket,
            frame_prefix=prefix,
            source_asset_id="asset-123",
            interval_seconds=interval,
            frame_format=frame_format,
            frame_width=frame_width,
        )

        # Manifest has correct total_frames count
        assert manifest["total_frames"] == num_frames
        assert len(manifest["frames"]) == num_frames

    @settings(max_examples=200)
    @given(
        bucket=valid_bucket_names(),
        prefix=valid_frame_prefix(),
        interval=st.integers(min_value=1, max_value=60),
        num_frames=st.integers(min_value=1, max_value=50),
    )
    def test_manifest_frame_s3_paths_are_correct(
        self,
        bucket: str,
        prefix: str,
        interval: int,
        num_frames: int,
    ) -> None:
        """Each manifest entry has the correct S3 URI for its frame file."""
        frame_files = [
            {"key": f"{prefix}frame_{i:05d}.jpg", "size_bytes": 5000 + i}
            for i in range(num_frames)
        ]

        manifest = generate_frame_manifest(
            frame_files=frame_files,
            data_bucket=bucket,
            frame_prefix=prefix,
            source_asset_id="asset-456",
            interval_seconds=interval,
            frame_format="JPEG",
            frame_width=320,
        )

        for i, entry in enumerate(manifest["frames"]):
            expected_uri = f"s3://{bucket}/{frame_files[i]['key']}"
            assert entry["s3_uri"] == expected_uri
            assert entry["index"] == i
            assert entry["size_bytes"] == frame_files[i]["size_bytes"]

    @settings(max_examples=200)
    @given(
        bucket=valid_bucket_names(),
        prefix=valid_frame_prefix(),
        interval=st.integers(min_value=1, max_value=60),
        num_frames=st.integers(min_value=1, max_value=50),
    )
    def test_manifest_timecodes_based_on_interval(
        self,
        bucket: str,
        prefix: str,
        interval: int,
        num_frames: int,
    ) -> None:
        """Each frame's timecode is computed as index * interval_seconds."""
        frame_files = [
            {"key": f"{prefix}frame_{i:05d}.jpg", "size_bytes": 1000}
            for i in range(num_frames)
        ]

        manifest = generate_frame_manifest(
            frame_files=frame_files,
            data_bucket=bucket,
            frame_prefix=prefix,
            source_asset_id="asset-789",
            interval_seconds=interval,
            frame_format="JPEG",
            frame_width=320,
        )

        for i, entry in enumerate(manifest["frames"]):
            expected_seconds = i * interval
            hours = expected_seconds // 3600
            minutes = (expected_seconds % 3600) // 60
            seconds = expected_seconds % 60
            expected_timecode = f"{hours:02d}:{minutes:02d}:{seconds:02d}:00"
            assert entry["timecode"] == expected_timecode

    @settings(max_examples=100)
    @given(
        bucket=valid_bucket_names(),
        prefix=valid_frame_prefix(),
        interval=st.integers(min_value=1, max_value=60),
        frame_format=st.sampled_from(["JPEG", "PNG"]),
        frame_width=st.integers(min_value=64, max_value=1920),
    )
    def test_manifest_metadata_fields_correct(
        self,
        bucket: str,
        prefix: str,
        interval: int,
        frame_format: str,
        frame_width: int,
    ) -> None:
        """Manifest metadata fields reflect the input parameters."""
        frame_files = [{"key": f"{prefix}frame_00000.jpg", "size_bytes": 1000}]

        manifest = generate_frame_manifest(
            frame_files=frame_files,
            data_bucket=bucket,
            frame_prefix=prefix,
            source_asset_id="asset-meta",
            interval_seconds=interval,
            frame_format=frame_format,
            frame_width=frame_width,
        )

        assert manifest["version"] == "1.0"
        assert manifest["source_asset_id"] == "asset-meta"
        assert manifest["interval_seconds"] == interval
        assert manifest["format"] == frame_format
        assert manifest["width"] == frame_width
