"""Skill and skill-version routes on the Fabric registry."""

from __future__ import annotations

import json
from pathlib import Path

import jsonschema
from c1_schemas import validate

_EVENTS = Path(__file__).resolve().parents[4] / "contracts" / "events"
EDITOR = "skills:create,skills:edit,skills:delete"


def _post(invoke, claims, path, body, key="key-00000001"):
    return invoke("POST", path, claims=claims, body=body, headers={"Idempotency-Key": key})


def _outbox(table, tenant):
    from boto3.dynamodb.conditions import Key

    rows = table.query(
        KeyConditionExpression=Key("PK").eq(f"TENANT#{tenant}") & Key("SK").begins_with("OUTBOX#")
    )["Items"]
    return {row["detail_type"]: row for row in rows}


def _check_event(row, name):
    schema = json.loads((_EVENTS / f"{name}.schema.json").read_text())
    event = {
        "detail-type": row["detail_type"],
        "source": "media-lake.agents",
        "detail": json.loads(json.dumps(row["detail"], default=str)),
    }
    jsonschema.Draft202012Validator(schema).validate(event)


def test_skill_crud_c1(invoke, agents_backend, claims):
    editor = claims(tenant="t-1", user="u-1", permissions=EDITOR)

    created = _post(
        invoke, editor, "/agents/skills", {"ownerScope": "tenant", "name": "asset-triage"}
    )
    assert created["statusCode"] == 201, created["body"]
    skill = created["body"]["data"]
    validate("Skill", skill)
    assert (skill["status"], skill["defaultVersion"], skill["requestedToolIds"]) == (
        "draft",
        None,
        [],
    )
    skill_id = skill["id"]
    _check_event(_outbox(agents_backend, "t-1")["SkillCreated"], "skill-created")

    published = _post(
        invoke,
        editor,
        f"/agents/skills/{skill_id}/versions",
        {
            "description": "Does one thing. Use when asked.",
            "instructions": "Triage the asset.",
            "requestedToolIds": [],
        },
        key="key-00000002",
    )
    assert published["statusCode"] == 201, published["body"]
    validate("SkillVersion", published["body"]["data"])
    assert published["body"]["data"]["version"] == "1"
    _check_event(_outbox(agents_backend, "t-1")["SkillVersionPublished"], "skill-version-published")

    versions = invoke("GET", f"/agents/skills/{skill_id}/versions", claims=editor)["body"]["data"][
        "items"
    ]
    assert [v["version"] for v in versions] == ["1"]

    # The templates destination sets the default with PATCH.
    activated = invoke(
        "PATCH", f"/agents/skills/{skill_id}", claims=editor, body={"defaultVersion": "1"}
    )
    assert activated["statusCode"] == 200, activated["body"]
    validate("Skill", activated["body"]["data"])
    assert (activated["body"]["data"]["defaultVersion"], activated["body"]["data"]["status"]) == (
        "1",
        "active",
    )

    renamed = invoke("PATCH", f"/agents/skills/{skill_id}", claims=editor, body={"name": "triage"})
    assert renamed["statusCode"] == 422, renamed["body"]  # a skill's name is fixed

    listed = invoke("GET", "/agents/skills", claims=editor, query={"ownerScope": "tenant"})
    assert [s["id"] for s in listed["body"]["data"]["items"]] == [skill_id]
    assert (
        invoke("GET", "/agents/skills", claims=editor, query={"ownerScope": "platform"})["body"][
            "data"
        ]["items"]
        == []
    )

    assert invoke("DELETE", f"/agents/skills/{skill_id}", claims=editor)["statusCode"] == 204
    assert (
        invoke("GET", f"/agents/skills/{skill_id}", claims=editor)["body"]["data"]["status"]
        == "retired"
    )
    _check_event(_outbox(agents_backend, "t-1")["SkillDeleted"], "skill-deleted")


def test_a_skill_carries_no_code_BR4_11(invoke, agents_backend, claims):
    editor = claims(tenant="t-1", user="u-1", permissions=EDITOR)
    skill_id = _post(invoke, editor, "/agents/skills", {"ownerScope": "tenant", "name": "s"})[
        "body"
    ]["data"]["id"]
    resp = _post(
        invoke,
        editor,
        f"/agents/skills/{skill_id}/versions",
        {
            "description": "Does one thing. Use when asked.",
            "instructions": "x",
            "code": "import os",
        },
        key="key-00000003",
    )
    assert resp["statusCode"] == 422


def test_team_and_user_owners_need_their_switch_BR3_2(invoke, agents_backend, claims):
    """A new tenant has every owner switch off, so both are refused."""
    editor = claims(tenant="t-1", user="u-1", permissions=EDITOR)
    for scope, body, key in (
        ("team", {"ownerScope": "team", "name": "s", "teamId": "tm"}, "key-0000000t"),
        ("user", {"ownerScope": "user", "name": "s"}, "key-0000000u"),
    ):
        resp = _post(invoke, editor, "/agents/skills", body, key=key)
        assert resp["statusCode"] == 403, (scope, resp["body"])
    # A teamId on a user skill is a bad body, whatever the switch.
    bad = _post(
        invoke,
        editor,
        "/agents/skills",
        {"ownerScope": "user", "name": "s", "teamId": "tm"},
        key="key-0000000x",
    )
    assert bad["statusCode"] == 422


def test_skill_owner_checks(invoke, agents_backend, claims):
    viewer = claims(tenant="t-1", user="u-2", permissions="agents:read")
    assert (
        _post(invoke, viewer, "/agents/skills", {"ownerScope": "tenant", "name": "s"})["statusCode"]
        == 403
    )
    editor = claims(tenant="t-1", user="u-1", permissions=EDITOR)
    platform = _post(
        invoke,
        editor,
        "/agents/skills",
        {"ownerScope": "platform", "name": "s"},
        key="key-0000000p",
    )
    assert platform["statusCode"] == 403


def test_another_tenants_skill_is_not_found(invoke, agents_backend, claims):
    other = claims(tenant="t-2", user="u-9", permissions=EDITOR)
    skill_id = _post(invoke, other, "/agents/skills", {"ownerScope": "tenant", "name": "theirs"})[
        "body"
    ]["data"]["id"]
    mine = claims(tenant="t-1", user="u-1", permissions=EDITOR)
    assert invoke("GET", f"/agents/skills/{skill_id}", claims=mine)["statusCode"] == 404
    assert invoke("DELETE", f"/agents/skills/{skill_id}", claims=mine)["statusCode"] == 404


def test_versions_list_newest_first_with_semver_versions(invoke, agents_backend, claims):
    """Starter skills are hydrated with semver versions; listing them used to raise a 400."""
    editor = claims(tenant="t-1", user="u-1", permissions=EDITOR)
    skill_id = _post(
        invoke, editor, "/agents/skills", {"ownerScope": "tenant", "name": "starter-skill"}
    )["body"]["data"]["id"]
    published = _post(
        invoke,
        editor,
        f"/agents/skills/{skill_id}/versions",
        {"description": "Does one thing.", "instructions": "Do it.", "requestedToolIds": []},
        key="key-00000002",
    )
    assert published["statusCode"] == 201, published["body"]

    # The template importer writes the package's semver; clone the stored row under those.
    stored = [
        item for item in agents_backend.scan()["Items"] if item["SK"].endswith(f"{skill_id}#VER#1")
    ]
    assert len(stored) == 1
    for label in ("1.0.0", "1.10.0", "1.2.0"):
        agents_backend.put_item(
            Item={**stored[0], "SK": stored[0]["SK"][: -len("1")] + label, "version": label}
        )
    agents_backend.delete_item(Key={"PK": stored[0]["PK"], "SK": stored[0]["SK"]})

    listed = invoke("GET", f"/agents/skills/{skill_id}/versions", claims=editor)
    assert listed["statusCode"] == 200, listed["body"]
    assert [v["version"] for v in listed["body"]["data"]["items"]] == ["1.10.0", "1.2.0", "1.0.0"]
