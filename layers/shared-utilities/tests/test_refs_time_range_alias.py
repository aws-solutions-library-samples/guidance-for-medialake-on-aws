"""A time range accepts ``startTime`` as well as OTIO's ``start_time``; output is unchanged."""

from __future__ import annotations

from shared_utilities.refs import parse_ref, ref_key


def _segment(start_key: str) -> dict[str, object]:
    return {
        "kind": "asset_segment",
        "assetId": "ast_1",
        "extent": {
            "kind": "time_range",
            "timeRange": {
                start_key: {"value": 10, "rate": 1},
                "duration": {"value": 5, "rate": 1},
            },
        },
    }


def test_camel_and_snake_parse_to_the_same_ref() -> None:
    snake = parse_ref(_segment("start_time"))
    camel = parse_ref(_segment("startTime"))
    assert ref_key(snake) == ref_key(camel)
    assert snake.model_dump(mode="json", by_alias=True, exclude_none=True) == camel.model_dump(
        mode="json", by_alias=True, exclude_none=True
    )


def test_output_keeps_start_time() -> None:
    dumped = parse_ref(_segment("startTime")).model_dump(mode="json", by_alias=True)
    assert "start_time" in str(dumped)
    assert "startTime" not in str(dumped)
