"""scripts/validate-restore-cutover.py: refuse a cutover that would resurrect purged entities.

The decisions live in pure functions over a tombstone and two tables, so these tests drive
them on moto with the shapes the purge saga writes: a completed tombstone, one still
``in_progress``, and a partition the restore brought back.
"""

from __future__ import annotations

import importlib.util
import json
import sys
from datetime import UTC, datetime
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

REPO_ROOT = Path(__file__).resolve().parents[3]
_spec = importlib.util.spec_from_file_location(
    "_validate_restore_cutover", REPO_ROOT / "scripts/validate-restore-cutover.py"
)
assert _spec and _spec.loader
script = importlib.util.module_from_spec(_spec)
sys.modules["_validate_restore_cutover"] = script
_spec.loader.exec_module(script)

RESTORE_POINT = datetime(2026, 11, 10, 8, 30, tzinfo=UTC)
BEFORE = "2026-11-09T12:00:00+00:00"
AFTER = "2026-11-12T12:00:00+00:00"


@pytest.fixture()
def tables(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "test")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "test")
    with mock_aws():
        resource = boto3.resource("dynamodb", region_name="us-east-1")
        made = {}
        for name in ("live-control", "restored-data", "live-data"):
            made[name] = resource.create_table(
                TableName=name,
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
        made["resource"] = resource
        yield made


def tombstone(tenant="t1", entity="e1", *, status="completed", started=AFTER, completed=AFTER):
    item = {
        "PK": f"TENANT#{tenant}",
        "SK": f"ERASED#{entity}",
        "item_type": "erasure_record",
        "tenant_id": tenant,
        "entity_id": entity,
        "reason": "trash_expired",
        "status": status,
        "started_at": started,
    }
    if completed:
        item["completed_at"] = completed
    return item


def restore_rows(table, tenant="t1", entity="e1", count=3):
    pk = f"TENANT#{tenant}#ENTITY#{entity}"
    table.put_item(Item={"PK": pk, "SK": "CORE", "name": "must never be printed"})
    for i in range(count - 1):
        table.put_item(Item={"PK": pk, "SK": f"ACT#{i:04d}"})


def rows(table, tenant="t1", entity="e1") -> int:
    from boto3.dynamodb.conditions import Key

    return len(
        table.query(KeyConditionExpression=Key("PK").eq(f"TENANT#{tenant}#ENTITY#{entity}"))[
            "Items"
        ]
    )


class TestWhichTombstonesTheRestorePointLacks:
    @pytest.mark.parametrize(
        ("overrides", "expected"),
        [
            ({"started": BEFORE, "completed": BEFORE}, False),  # already in the restore
            ({"started": AFTER, "completed": AFTER}, True),
            ({"started": BEFORE, "completed": AFTER}, True),  # finished after the restore
            ({"started": AFTER, "completed": BEFORE}, True),  # started after (clock skew)
            ({"status": "in_progress", "started": BEFORE, "completed": None}, True),
            ({"status": "completed", "started": BEFORE, "completed": None}, True),
            ({"started": "garbage", "completed": BEFORE}, False),
            ({"started": BEFORE, "completed": "garbage"}, True),  # unreadable: check it
        ],
    )
    def test_needs_checking(self, overrides, expected):
        assert script.needs_checking(tombstone(**overrides), RESTORE_POINT) is expected

    def test_a_restore_point_without_a_zone_is_taken_as_utc(self):
        assert script.parse_time("2026-11-10T08:30:00") == RESTORE_POINT
        assert script.parse_time("2026-11-10T10:30:00+02:00") == RESTORE_POINT
        assert script.parse_time("2026-11-10T08:30:00Z") == RESTORE_POINT


class TestReadingTombstones:
    def test_only_purge_tombstones_are_read(self, tables):
        control = tables["live-control"]
        control.put_item(Item=tombstone("t1", "e1"))
        control.put_item(Item=tombstone("t2", "e2"))
        control.put_item(Item={"PK": "TENANT#t1", "SK": "FACEINDEXERASED#c1", "item_type": "x"})
        control.put_item(Item={"PK": "TENANT#t1", "SK": "PROFILE#p", "item_type": "other"})
        found = {(i["tenant_id"], i["entity_id"]) for i in script.read_tombstones(control)}
        assert found == {("t1", "e1"), ("t2", "e2")}

    def test_a_tenant_limits_the_read(self, tables):
        control = tables["live-control"]
        control.put_item(Item=tombstone("t1", "e1"))
        control.put_item(Item=tombstone("t2", "e2"))
        found = [i["entity_id"] for i in script.read_tombstones(control, tenant="t2")]
        assert found == ["e2"]

    def test_a_row_without_ids_is_skipped(self, tables):
        control = tables["live-control"]
        control.put_item(Item={**tombstone(), "entity_id": ""})
        assert list(script.read_tombstones(control)) == []


class TestValidate:
    def run(self, tables, **kwargs):
        return script.validate(
            control_table=tables["live-control"],
            data_table=tables["restored-data"],
            restore_point=RESTORE_POINT,
            **kwargs,
        )

    def test_no_tombstones_is_safe(self, tables):
        result = self.run(tables)
        assert result["safeToCutOver"] and result["checked"] == 0

    def test_a_newer_purge_the_restored_table_still_holds_is_refused(self, tables):
        tables["live-control"].put_item(Item=tombstone())
        restore_rows(tables["restored-data"])
        result = self.run(tables)
        assert not result["safeToCutOver"]
        assert result["unapplied"] == [
            {"tenantId": "t1", "entityId": "e1", "reason": "trash_expired", "status": "completed"}
        ]

    def test_a_purge_already_applied_to_the_restored_table_is_fine(self, tables):
        tables["live-control"].put_item(Item=tombstone())
        result = self.run(tables)
        assert result["safeToCutOver"] and result["checked"] == 1

    def test_a_purge_the_restore_point_already_contains_is_not_checked(self, tables):
        tables["live-control"].put_item(Item=tombstone(started=BEFORE, completed=BEFORE))
        restore_rows(tables["restored-data"])
        result = self.run(tables)
        assert result["checked"] == 0 and result["safeToCutOver"]

    def test_a_purge_still_in_progress_in_the_live_system_counts(self, tables):
        """The entity is irreversibly purging live; the restore must not bring it back."""
        tables["live-control"].put_item(
            Item=tombstone(status="in_progress", started=BEFORE, completed=None)
        )
        restore_rows(tables["restored-data"])
        assert not self.run(tables)["safeToCutOver"]

    def test_one_unapplied_purge_among_many_refuses(self, tables):
        for entity in ("a", "b", "c"):
            tables["live-control"].put_item(Item=tombstone(entity=entity))
        restore_rows(tables["restored-data"], entity="b")
        result = self.run(tables)
        assert [u["entityId"] for u in result["unapplied"]] == ["b"]
        assert result["checked"] == 3

    def test_another_tenants_entity_with_the_same_id_is_not_confused(self, tables):
        tables["live-control"].put_item(Item=tombstone(tenant="t1", entity="shared"))
        restore_rows(tables["restored-data"], tenant="t2", entity="shared")
        assert self.run(tables)["safeToCutOver"]

    def test_apply_empties_only_the_unapplied_partitions_and_re_checks(self, tables):
        tables["live-control"].put_item(Item=tombstone(entity="gone"))
        restore_rows(tables["restored-data"], entity="gone", count=250)  # more than one page
        restore_rows(tables["restored-data"], entity="kept", count=3)
        result = self.run(tables, apply=True)
        assert result["safeToCutOver"] and result["applied"] == 250
        assert rows(tables["restored-data"], entity="gone") == 0
        assert rows(tables["restored-data"], entity="kept") == 3

    def test_without_apply_nothing_is_written(self, tables):
        tables["live-control"].put_item(Item=tombstone())
        restore_rows(tables["restored-data"])
        self.run(tables)
        assert rows(tables["restored-data"]) == 3

    def test_apply_never_touches_the_live_table(self, tables):
        tables["live-control"].put_item(Item=tombstone())
        restore_rows(tables["restored-data"])
        restore_rows(tables["live-data"])
        self.run(tables, apply=True)
        assert rows(tables["live-data"]) == 3


class TestCommand:
    BASE = [
        "--live-control-table", "live-control",
        "--restored-data-table", "restored-data",
        "--restore-point", "2026-11-10T08:30:00Z",
    ]  # fmt: skip

    def main(self, tables, *extra):
        return script.main([*self.BASE, *extra], resource=tables["resource"])

    def test_exit_zero_when_safe(self, tables, capsys):
        tables["live-control"].put_item(Item=tombstone())
        assert self.main(tables) == 0
        assert "OK" in capsys.readouterr().out

    def test_exit_one_and_ids_only_when_unapplied(self, tables, capsys):
        tables["live-control"].put_item(Item=tombstone(entity="e9"))
        restore_rows(tables["restored-data"], entity="e9")
        assert self.main(tables) == 1
        out = capsys.readouterr().out
        assert "UNAPPLIED" in out and "e9" in out and "REFUSE" in out
        assert "must never be printed" not in out

    def test_json_output(self, tables, capsys):
        tables["live-control"].put_item(Item=tombstone(entity="e9"))
        restore_rows(tables["restored-data"], entity="e9")
        assert self.main(tables, "--json") == 1
        result = json.loads(capsys.readouterr().out)
        assert result["safeToCutOver"] is False and result["unapplied"][0]["entityId"] == "e9"

    def test_apply_then_exit_zero(self, tables, capsys):
        tables["live-control"].put_item(Item=tombstone())
        restore_rows(tables["restored-data"])
        assert self.main(tables, "--apply", "--live-data-table", "live-data") == 0
        assert rows(tables["restored-data"]) == 0
        assert "applied: deleted 3 rows" in capsys.readouterr().out

    def test_apply_requires_the_live_table_name(self, tables, capsys):
        assert self.main(tables, "--apply") == 2
        assert "--live-data-table" in capsys.readouterr().err

    def test_apply_refuses_when_the_target_is_the_live_table(self, tables, capsys):
        assert self.main(tables, "--apply", "--live-data-table", "restored-data") == 2
        assert "live data table" in capsys.readouterr().err

    def test_a_bad_restore_point_is_a_usage_error(self, tables, capsys):
        code = script.main(
            [
                "--live-control-table",
                "a",
                "--restored-data-table",
                "b",
                "--restore-point",
                "yesterday",
            ],
            resource=tables["resource"],
        )
        assert code == 2 and "ISO-8601" in capsys.readouterr().err

    def test_the_restored_table_cannot_be_the_control_table(self, tables):
        code = script.main(
            [
                "--live-control-table", "same",
                "--restored-data-table", "same",
                "--restore-point", "2026-11-10T08:30:00Z",
            ],
            resource=tables["resource"],
        )  # fmt: skip
        assert code == 2
