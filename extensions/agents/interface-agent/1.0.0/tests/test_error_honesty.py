"""Error honesty in the background-removal flow.

Two error paths used to describe unrelated faults as properties of the user's
image:

* an S3 AccessDenied on the source object surfaced as "your file is too small"
  (real files were 7–38 KB against a 100-BYTE threshold);
* an HTTP 403 from the Models Service surfaced as "format incompatibility or
  the image being too small".

Both messages misdirected diagnosis at the asset when the fault was
authorization/configuration. These tests pin the honest behaviour: a failed
FETCH is never a size statement, and a non-2xx from the Models Service is
never an image diagnosis.
"""

from __future__ import annotations

from unittest.mock import patch

import pytest

import server
from server import (
    AssetSourceUnavailableError,
    ModelsServiceError,
    _handle_background_removal,
)


def _drain(gen):
    return list(gen)


def _texts(events):
    return " ".join(e.get("text", "") for e in events if e.get("type") == "delta")


def _labels(events):
    return [e.get("label", "") for e in events if e.get("type") == "tool_step"]


class TestFetchFailureIsNeverASizeStatement:
    def test_access_denied_does_not_mention_file_size(self):
        with patch.object(
            server,
            "_fetch_asset_image",
            side_effect=AssetSourceUnavailableError(
                "I don't have permission to read this asset's source file from "
                "storage (S3 access denied)."
            ),
        ):
            events = _drain(_handle_background_removal("asset-1", {}, "t-1"))

        text = _texts(events)
        assert "too small" not in text.lower()
        assert "test file" not in text.lower()
        assert "access denied" in text.lower() or "permission" in text.lower()
        # The step is reported as a FAILED fetch, not a completed small-file demo.
        assert any("could not fetch" in label.lower() for label in _labels(events))

    def test_fetch_failure_does_not_offer_the_save_demo_flow(self):
        """The old path 'demonstrated the flow' with a save action for a file it
        never fetched."""
        with patch.object(
            server,
            "_fetch_asset_image",
            side_effect=AssetSourceUnavailableError("Storage fetch failed."),
        ):
            events = _drain(_handle_background_removal("asset-1", {}, "t-1"))

        assert not any(e.get("type") == "response_action" for e in events)

    def test_a_genuinely_tiny_file_still_gets_the_small_file_message(self):
        """The small-file branch is only reachable WITH the bytes in hand."""
        with patch.object(server, "_fetch_asset_image", return_value=b"x" * 10):
            events = _drain(_handle_background_removal("asset-1", {}, "t-1"))

        assert "too small" in _texts(events).lower()


class TestModelsServiceFailureIsNeverAnImageDiagnosis:
    def test_http_403_does_not_mention_format_or_size(self):
        with (
            patch.object(server, "_fetch_asset_image", return_value=b"x" * 5000),
            patch.object(
                server,
                "_call_background_removal",
                side_effect=ModelsServiceError(
                    "The Models Service refused this runtime's request (HTTP 403)."
                ),
            ),
        ):
            events = _drain(_handle_background_removal("asset-1", {}, "t-1"))

        text = _texts(events)
        assert "format" not in text.lower()
        assert "too small" not in text.lower()
        assert "403" in text or "refused" in text.lower()

    def test_unexpected_model_output_is_not_blamed_on_the_image(self):
        """result_bytes=None now means 'the model responded without an image' —
        a service/model-config statement, not an image one."""
        with (
            patch.object(server, "_fetch_asset_image", return_value=b"x" * 5000),
            patch.object(server, "_call_background_removal", return_value=None),
        ):
            events = _drain(_handle_background_removal("asset-1", {}, "t-1"))

        text = _texts(events)
        assert "format incompatibility" not in text.lower()
        assert "being too small" not in text.lower()
        assert "not a statement about your image" in text.lower()


class TestFetchRaisesTypedErrors:
    def test_access_denied_from_s3_raises_with_a_permission_reason(self):
        class _Denied(Exception):
            def __init__(self):
                super().__init__("denied")
                self.response = {"Error": {"Code": "AccessDenied"}}

        class _S3:
            def get_object(self, **_kw):
                raise _Denied()

        with (
            patch.object(server, "_resolve_asset_uri", return_value="s3://b/k.jpg"),
            patch.object(server, "_get_s3", return_value=_S3()),
        ):
            with pytest.raises(AssetSourceUnavailableError) as exc:
                server._fetch_asset_image("asset-1", "t-1")

        assert "permission" in exc.value.user_reason.lower()
        assert "too small" not in exc.value.user_reason.lower()

    def test_unresolvable_uri_raises_not_returns_none(self):
        with patch.object(server, "_resolve_asset_uri", return_value=None):
            with pytest.raises(AssetSourceUnavailableError):
                server._fetch_asset_image("asset-1", "t-1")
