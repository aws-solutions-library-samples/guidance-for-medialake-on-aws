"""ResourceManifest must round-trip esm_uuid and default it for old manifests."""

from __future__ import annotations

from pipelines.domain.resource_manifest import ResourceManifest


def test_esm_uuid_round_trips():
    m = ResourceManifest(esm_uuid="esm-uuid-123")
    restored = ResourceManifest.from_dict(m.to_dict())
    assert restored.esm_uuid == "esm-uuid-123"


def test_old_manifest_without_esm_uuid_defaults_empty():
    # A manifest dict written before this field existed.
    old = {"iam_role_arn": "arn:aws:iam::1:role/r", "sfn_arn": "arn:sfn"}
    restored = ResourceManifest.from_dict(old)
    assert restored.esm_uuid == ""


def test_step_dlq_fields_round_trip():
    m = ResourceManifest(
        step_dlq_arn="arn:aws:sqs:us-east-1:1:pl-x-step-dlq",
        step_dlq_url="https://sqs/pl-x-step-dlq",
    )
    restored = ResourceManifest.from_dict(m.to_dict())
    assert restored.step_dlq_arn == "arn:aws:sqs:us-east-1:1:pl-x-step-dlq"
    assert restored.step_dlq_url == "https://sqs/pl-x-step-dlq"


def test_old_manifest_without_step_dlq_defaults_empty():
    old = {"iam_role_arn": "arn:aws:iam::1:role/r", "sfn_arn": "arn:sfn"}
    restored = ResourceManifest.from_dict(old)
    assert restored.step_dlq_arn == ""
    assert restored.step_dlq_url == ""
