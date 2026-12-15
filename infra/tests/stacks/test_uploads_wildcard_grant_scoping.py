"""The uploads role's wildcard S3 grant must stay region-constrained.

The bucket axis is deliberately ``*`` (a connector bucket can be any bucket, and
they are created at runtime), so ``aws:RequestedRegion`` is the only thing
keeping that grant from reaching every S3 bucket in every region the account can
touch. S3 bucket ARNs cannot carry a region, so there is no ARN-level
alternative. If this condition is dropped, the ceiling silently widens.
"""

from __future__ import annotations

import json
import pathlib

import pytest

TEMPLATE = (
    pathlib.Path(__file__).resolve().parents[3]
    / "cdk.out"
    / "m2-dev-UploadsServiceStack.template.json"
)

UPLOAD_OBJECT_ACTIONS = {"s3:PutObject", "s3:PutObjectTagging"}


def _upload_statements() -> list[dict]:
    if not TEMPLATE.exists():
        pytest.skip("no synthesized template available (run cdk synth first)")
    doc = json.loads(TEMPLATE.read_text())
    found = []
    for res in doc["Resources"].values():
        if res["Type"] != "AWS::IAM::Policy":
            continue
        for stmt in res["Properties"]["PolicyDocument"]["Statement"]:
            actions = stmt.get("Action") or []
            if isinstance(actions, str):
                actions = [actions]
            if UPLOAD_OBJECT_ACTIONS.issubset(set(actions)):
                found.append(stmt)
    return found


class TestWildcardUploadGrantIsRegionScoped:
    def test_a_wildcard_upload_statement_exists(self):
        assert _upload_statements(), (
            "no PutObject/PutObjectTagging statement found in the uploads stack — "
            "if the connector upload grant moved, update this guardrail"
        )

    def test_wildcard_bucket_grant_carries_a_region_condition(self):
        for stmt in _upload_statements():
            resources = stmt.get("Resource") or []
            if isinstance(resources, str):
                resources = [resources]
            # ``NotResource`` is the wildcard minus the platform buckets.
            if "NotResource" not in stmt and not any(
                str(r) in ("arn:aws:s3:::*", "arn:aws:s3:::*/*") for r in resources
            ):
                continue  # a narrowly scoped statement needs no region ceiling
            conditions = stmt.get("Condition") or {}
            requested = conditions.get("StringEquals", {}).get("aws:RequestedRegion")
            assert requested, (
                "the wildcard S3 upload grant lost its aws:RequestedRegion "
                "condition — that widens it to every bucket in every region"
            )

    def test_object_and_bucket_arn_patterns_are_both_present(self):
        """Object actions need ``*/*``; a bucket-only ARN authorizes none of them."""
        for stmt in _upload_statements():
            resources = stmt.get("Resource") or []
            if isinstance(resources, str):
                resources = [resources]
            flat = [str(r) for r in resources]
            if "NotResource" in stmt or "arn:aws:s3:::*" not in flat:
                continue
            assert "arn:aws:s3:::*/*" in flat, (
                "bucket-only ARN authorizes no object action (PutObject etc.)"
            )
