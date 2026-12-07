"""scripts/replay-entity-type-catalog.py: refill the type catalogs an empty control table lost.

The script turns the Schema Service's ``Block`` / ``BlockVersion`` rows into the
``BlockVersionPublished`` envelopes the ``project_schema_types`` worker reads. These tests build
the rows in moto in the shape the schema repository writes, run the script's envelopes through
the real worker, and check the catalog writes it makes.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from pathlib import Path
from unittest.mock import patch

import boto3
import pytest
from moto import mock_aws

REPO_ROOT = Path(__file__).resolve().parents[4]
_spec = importlib.util.spec_from_file_location(
    "_replay_entity_type_catalog", REPO_ROOT / "scripts/replay-entity-type-catalog.py"
)
assert _spec and _spec.loader
script = importlib.util.module_from_spec(_spec)
sys.modules["_replay_entity_type_catalog"] = script
_spec.loader.exec_module(script)

TENANT = "default"


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "entities")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "entities")
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")


def _block(
    block_id, namespace, scope, *, status="active", updated_at="2026-11-17T03:43:39Z", **extra
):
    return {
        "PK": f"TENANT#{TENANT}",
        "SK": f"BLOCK#{block_id}",
        "Type": "Block",
        "tenant_id": TENANT,
        "block_id": block_id,
        "namespace": namespace,
        "scope": scope,
        "status": status,
        "plane": "asset",
        "display_name": extra.pop("display_name", namespace),
        "presentation": extra.pop("presentation", {"icon": None, "list_columns": []}),
        "updated_at": updated_at,
        **extra,
    }


def _version(block_id, major, *, status="active", published_at="2026-11-17T03:20:24Z", **extra):
    return {
        "PK": f"TENANT#{TENANT}",
        "SK": f"BLOCK#{block_id}#MAJOR#{major:05d}",
        "Type": "BlockVersion",
        "tenant_id": TENANT,
        "block_id": block_id,
        "major": major,
        "status": status,
        "published_at": published_at,
        "content_hash": f"hash-{block_id}-{major}",
        "key_policy": extra.pop("key_policy", []),
        **extra,
    }


def _contract(targets):
    return {
        "allow_circular": False,
        "cardinality": "many_to_many",
        "endpoint_constraints": {},
        "hierarchy": False,
        "reverse_label": "Performances",
        "source_types": ["set"],
        "target_types": targets,
    }


@pytest.fixture()
def schema_rows():
    with mock_aws():
        table = boto3.resource("dynamodb", region_name="us-east-1").create_table(
            TableName="m2-dev-schema",
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        rows = [
            _block(
                "blk-artist",
                "entity.artist",
                "entity",
                display_name="Artist",
                presentation={"plural_display_name": "Artists", "icon": "mic", "list_columns": []},
                updated_at="2026-11-18T10:00:00Z",
            ),
            _version("blk-artist", 1, key_policy=["name"]),
            _block("blk-performed-by", "relationship.performed-by", "relationship"),
            _version("blk-performed-by", 1, relationship=_contract(["artist"])),
            _version(
                "blk-performed-by",
                2,
                relationship=_contract(["artist", "band"]),
                published_at="2026-11-17T04:00:00Z",
            ),
            _version("blk-performed-by", 3, status="draft", relationship=_contract(["x"])),
            _block("blk-old", "relationship.performed-at", "relationship", status="deprecated"),
            _version("blk-old", 1, relationship=_contract(["festival"])),
            _block("blk-unpublished", "entity.venue", "entity"),
            _block("blk-asset", "asset.c3", "asset"),
            _version("blk-asset", 1),
        ]
        for row in rows:
            table.put_item(Item=row)
        yield boto3.client("dynamodb", region_name="us-east-1")


def test_one_detail_per_active_type_block_at_its_highest_active_major(schema_rows):
    blocks, versions = script.block_rows(schema_rows, "m2-dev-schema")
    details, skipped = script.publish_details(blocks, versions)

    assert [(d["namespace"], d["major"]) for d in details] == [
        ("entity.artist", 1),
        ("relationship.performed-by", 2),
    ]
    assert sorted(skipped) == [
        "default entity.venue: no published active major",
        "default relationship.performed-at: block is deprecated",
    ]
    artist, performed_by = details
    assert artist["relationship"] == {}
    assert artist["key_policy"] == ["name"]
    # The later of the block's edit and the version's publish, so a replay never reverts.
    assert artist["updated_at"] == "2026-11-18T10:00:00Z"
    assert performed_by["relationship"]["target_types"] == ["artist", "band"]
    assert performed_by["updated_at"] == "2026-11-17T04:00:00Z"
    # Plain JSON: DynamoDB's Decimal must not reach json.dumps.
    json.dumps([script.envelope(d, "2026-11-21T00:00:00Z") for d in details])


def test_the_worker_projects_what_the_script_sends(schema_rows, lambda_context):
    blocks, versions = script.block_rows(schema_rows, "m2-dev-schema")
    details, _ = script.publish_details(blocks, versions)
    event = {
        "Records": [
            {
                "messageId": f"m{n}",
                "body": json.dumps(script.envelope(detail, "2026-11-21T00:00:00Z")),
                "receiptHandle": f"h{n}",
                "eventSource": "aws:sqs",
            }
            for n, detail in enumerate(details)
        ]
    }
    with patch("workers.project_schema_types.handler._repository") as repository:
        from workers.project_schema_types.handler import handler

        result = handler(event, lambda_context)

    assert result["batchItemFailures"] == []
    args, kwargs = repository.upsert_entity_type.call_args
    assert args[:2] == (TENANT, "blk-artist")
    assert kwargs["slug"] == "artist"
    assert kwargs["plural_display_name"] == "Artists"
    assert kwargs["icon"] == "mic"
    args, kwargs = repository.upsert_relationship_type.call_args
    assert args[:2] == (TENANT, "blk-performed-by")
    assert kwargs["name"] == "performed-by"
    assert kwargs["source_types"] == ["set"]
    assert kwargs["target_types"] == ["artist", "band"]
    assert kwargs["reverse_label"] == "Performances"
