"""The TAMS store preview window is a bounded deploy setting.

``AssetService.TAMS_PREVIEW_WINDOW_SECONDS`` bounds what the connector-creation preview
plays and every player-facing segments query it makes; the media Lambda clamps the value
it reads to the same bounds (``backend/src/media/api/routes/tams_preview.py``).
"""

from __future__ import annotations

from pathlib import Path

from constants import AssetService

_STACK = Path(__file__).resolve().parents[1] / "stacks" / "asset_service_stack.py"


def test_the_window_is_within_its_bounds():
    assert 300 <= AssetService.TAMS_PREVIEW_WINDOW_SECONDS <= 14_400
    assert AssetService.TAMS_PREVIEW_WINDOW_SECONDS == 3600


def test_the_media_lambda_reads_it_from_the_constant():
    source = _STACK.read_text(encoding="utf-8")
    assert '"TAMS_PREVIEW_WINDOW_SECONDS": str(AssetService.TAMS_PREVIEW_WINDOW_SECONDS)' in source
