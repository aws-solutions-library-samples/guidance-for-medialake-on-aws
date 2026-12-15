"""The TAMS side of the platform's source asset location contract."""

from __future__ import annotations

import re

import pytest
from source_location import source_identity_uri, source_location, source_ref_for, store_for

#: The platform's rule (contracts/source-asset-location/source-asset-location.schema.json),
#: pinned here because a connector package is built and tested on its own, without the
#: repository beside it. The contracts suite validates the schema itself.
URI_PATTERN = r"^source://[a-z0-9._~-]{1,128}/[a-z0-9._~-]{1,128}$"
SOURCE_REF_PATTERN = r"^[a-z0-9._~-]{1,128}$"

ENDPOINT = "https://tams.example.test/Prod/"
SRC = "AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA"
FLOW = "44444444-4444-4444-8444-444444444444"


def test_the_location_satisfies_the_shared_contract():
    location = source_location(ENDPOINT, SRC, FLOW)
    assert location["provider"] == "source"
    assert re.fullmatch(URI_PATTERN, location["uri"])
    assert re.fullmatch(SOURCE_REF_PATTERN, location["locator"]["sourceRef"])


def test_identity_is_the_store_host_and_the_lower_cased_source_id():
    assert store_for(ENDPOINT) == "tams.example.test"
    assert source_ref_for(SRC) == SRC.lower()
    assert source_identity_uri(ENDPOINT, SRC) == f"source://tams.example.test/{SRC.lower()}"
    location = source_location(ENDPOINT, SRC, FLOW)
    assert location["provider"] == "source"
    assert location["locator"] == {
        "sourceRef": SRC.lower(),
        "endpoint": "https://tams.example.test/Prod",
        "flowId": FLOW,
    }


def test_the_flow_never_reaches_the_identity():
    assert FLOW not in source_identity_uri(ENDPOINT, SRC)
    assert source_identity_uri(ENDPOINT, SRC) == source_identity_uri(ENDPOINT, SRC.lower())


def test_the_locator_carries_no_credential():
    forbidden = ("secret", "token", "password", "credential")
    for key in source_location(ENDPOINT, SRC, FLOW)["locator"]:
        assert not any(fragment in key.lower() for fragment in forbidden)


@pytest.mark.parametrize(
    "source_id",
    (
        "",
        "not-a-uuid",
        "{aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa}",
        "11111111-1111-6111-8111-111111111111",
    ),
)
def test_a_value_that_is_not_a_tams_source_id_is_refused(source_id: str):
    with pytest.raises(ValueError, match="invalid TAMS Source id"):
        source_ref_for(source_id)


def test_an_endpoint_without_a_host_is_refused():
    with pytest.raises(ValueError, match="no host"):
        store_for("Prod")
