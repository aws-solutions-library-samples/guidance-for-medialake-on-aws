"""Operator model routes emit ModelProfileChanged.

Found earlier: create, edit and retire wrote the profile with no event, so
nothing downstream learned that a model was added, changed or retired. Each
write now lands one ModelProfileChanged (added, edited, retired) in the same
transaction as the profile, valid against its event schema. A retire of a retired
profile writes nothing.
"""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema
from boto3.dynamodb.conditions import Key

_SCHEMA = (
    Path(__file__).resolve().parents[4]
    / "contracts"
    / "events"
    / "model-profile-changed.schema.json"
)
OPERATOR = "agents:read,platform.agents:manage"


def _changes(table):
    rows = table.query(
        KeyConditionExpression=Key("PK").eq("TENANT#SYSTEM") & Key("SK").begins_with("OUTBOX#")
    )["Items"]
    schema = json.loads(_SCHEMA.read_text())
    out = []
    for row in rows:
        if row["detail_type"] != "ModelProfileChanged":
            continue
        jsonschema.Draft202012Validator(schema).validate(
            {
                "detail-type": row["detail_type"],
                "source": "media-lake.agents",
                "detail": json.loads(json.dumps(row["detail"], default=str)),
            }
        )
        out.append((row["detail"]["model_profile_id"], row["detail"]["change"]))
    return sorted(out, key=lambda c: ["added", "edited", "retired"].index(c[1]))


def test_model_writes_emit_model_profile_changed(invoke, agents_backend, claims):
    op = claims(tenant="t-1", user="op", permissions=OPERATOR)
    created = invoke(
        "POST",
        "/agents/models",
        claims=op,
        body={
            "displayName": "Sonnet",
            "providerModelId": "anthropic.sonnet",
            "modalities": ["text"],
        },
        headers={"Idempotency-Key": "key-model-0001"},
    )
    assert created["statusCode"] == 201, created["body"]
    mp = created["body"]["data"]["id"]
    assert (
        invoke("PATCH", f"/agents/models/{mp}", claims=op, body={"displayName": "Sonnet 2"})[
            "statusCode"
        ]
        == 200
    )
    assert invoke("DELETE", f"/agents/models/{mp}", claims=op)["statusCode"] == 204
    assert invoke("DELETE", f"/agents/models/{mp}", claims=op)["statusCode"] == 204
    assert _changes(agents_backend) == [(mp, "added"), (mp, "edited"), (mp, "retired")]


def test_only_operators_write_models(invoke, agents_backend, claims):
    admin = claims(tenant="t-1", user="a", permissions="agents:read,agents:manage")
    refused = invoke(
        "POST",
        "/agents/models",
        claims=admin,
        body={"displayName": "X", "providerModelId": "x"},
        headers={"Idempotency-Key": "key-model-0002"},
    )
    assert refused["statusCode"] == 403
    assert _changes(agents_backend) == []
