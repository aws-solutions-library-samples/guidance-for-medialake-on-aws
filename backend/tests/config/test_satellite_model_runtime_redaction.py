"""A satellite's ``model_runtime`` extension never leaves through the satellite API.

The extension holds the model location role ARN, its
external ID and key ARNs. The satellite routes render ``SatelliteResponse``, an explicit
projection, so the extension and its secrets must not appear in it.
"""

from __future__ import annotations

import json

from config.api.models import SatelliteResponse
from config.domain.satellite_models import SatelliteRecord

EXTENSION = {
    "location_id": "loc-eu-central-1-a",
    "external_id": "f" * 64,
    "location_role_arn": "arn:aws:iam::210987654321:role/ml-dev-modelctl-eu-central-1-location",
    "signing_key_arn": "arn:aws:kms:eu-central-1:210987654321:key/abc",
}


def _item() -> dict:
    return {
        "satellite_id": "sat-1",
        "tenant_id": "PLATFORM",
        "region": "eu-central-1",
        "account_id": "210987654321",
        "type": "same-account",
        "status": "active",
        "model_runtime": EXTENSION,
    }


def test_the_record_defaults_to_the_aws_partition_and_keeps_the_extension() -> None:
    record = SatelliteRecord.model_validate(_item())
    assert record.partition == "aws" and record.model_runtime == EXTENSION


def test_neither_a_repository_dict_nor_a_record_renders_the_extension() -> None:
    for source in (_item(), SatelliteRecord.model_validate(_item())):
        body = json.dumps(
            SatelliteResponse.from_domain(source).model_dump(mode="json", by_alias=True)
        )
        assert "modelRuntime" not in body and "model_runtime" not in body
        assert (
            "f" * 64 not in body
            and "modelctl-eu-central-1-location" not in body
            and ":key/" not in body
        )
