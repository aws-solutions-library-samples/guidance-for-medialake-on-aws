"""Regional DLC digests."""

from __future__ import annotations

import pytest

from models.runtime.dlc_digests import dlc_parts, load_dlc_digests
from models.runtime.errors import ErrorCode, PlacementError

from .paths import REPO_ROOT

TABLE = REPO_ROOT / "extensions" / "models" / "dlc-digests.yaml"
PT = (
    "763104351884.dkr.ecr.us-east-1.amazonaws.com/pytorch-inference"
    "@sha256:f5c4556668fe14fb9b7f97db0dd54cca324736c6ecd9cfa390b08c5c5aab0172"
)
TEI = (
    "683313688378.dkr.ecr.us-east-1.amazonaws.com/tei-cpu"
    "@sha256:dace9216b7e8e5f807dbad67acb9c21f045fc16b53480cb56dd2ada75a280dd0"
)


def test_a_resolved_region_gets_the_regional_registry_and_the_same_digest() -> None:
    table = load_dlc_digests(TABLE)
    got = table.regional_uri(PT, "eu-central-1")
    assert got == PT.replace("us-east-1", "eu-central-1")
    assert table.regional_uri(PT, "us-east-1") == PT  # its own region: unchanged


def test_an_unresolved_region_is_dlc_digest_unresolved() -> None:
    with pytest.raises(PlacementError) as exc:
        load_dlc_digests(TABLE).regional_uri(TEI, "eu-west-1")
    assert exc.value.code == ErrorCode.DLC_DIGEST_UNRESOLVED
    unknown = PT.replace("f5c45566", "00000000")
    with pytest.raises(PlacementError):
        load_dlc_digests(TABLE).regional_uri(unknown, "eu-west-1")


def test_only_allowed_dlc_registries_are_dlc() -> None:
    assert dlc_parts(PT) == {
        "account": "763104351884",
        "region": "us-east-1",
        "repository": "pytorch-inference",
        "digest": PT.split("@")[1],
    }
    other = PT.replace("763104351884", "123456789012")
    assert dlc_parts(other) is None
    assert load_dlc_digests(TABLE).regional_uri(other, "eu-west-1") == other
