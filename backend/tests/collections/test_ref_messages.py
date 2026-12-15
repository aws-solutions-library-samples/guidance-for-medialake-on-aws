"""A refused item reference says what is wrong in plain words, never validator text."""

from __future__ import annotations

import pytest
from domain.items_service import _problem_of, _ref_item


def _message(raw: object) -> str:
    with pytest.raises(Exception) as caught:
        _ref_item(raw)
    return _problem_of(caught.value)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ({"kind": "folder", "assetId": "a"}, "kind must be one of asset, asset_segment, entity"),
        ({"assetId": "a"}, "kind must be one of asset, asset_segment, entity"),
        ({"kind": "asset"}, "assetId is required"),
    ],
)
def test_plain_messages(raw: object, expected: str) -> None:
    assert _message(raw) == expected


@pytest.mark.parametrize(
    "raw",
    [
        {"kind": "folder", "assetId": "a"},
        {"kind": "asset"},
        {"kind": "asset", "assetId": "a", "unexpected": 1},
    ],
)
def test_no_validator_wording(raw: object) -> None:
    message = _message(raw)
    for leak in (
        "Input tag",
        "Field required",
        "pydantic",
        "errors.pydantic.dev",
        "validation error",
    ):
        assert leak not in message
