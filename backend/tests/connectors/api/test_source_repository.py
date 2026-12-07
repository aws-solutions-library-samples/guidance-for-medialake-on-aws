"""The ``SOURCE#`` rows a sources connector keeps in its own partition (repository)."""

from __future__ import annotations

import boto3
import pytest
from moto import mock_aws

from connectors.api.repository import ConnectorRepository
from connectors.domain.keys import connector_pk

TABLE = "test-connectors"
PK = connector_pk("t1", "c1")


@pytest.fixture
def repo(monkeypatch):
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        ddb.create_table(
            TableName=TABLE,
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
        repository = ConnectorRepository(
            connectors_table_name=TABLE, version_table_name="test-versions"
        )
        repository.table = ddb.Table(TABLE)
        yield repository


def _state(repo, ref: str, **fields) -> None:
    """A state row as the worker writes it (absent values as null)."""
    repo.table.put_item(
        Item={
            "PK": PK,
            "SK": f"SOURCESTATE#{ref}",
            "source_ref": ref,
            "asset_id": None,
            "head": None,
            "end": None,
            "error": None,
            **fields,
        }
    )


class TestWatch:
    def test_a_watched_source_is_a_row_in_the_connector_partition(self, repo) -> None:
        row = repo.watch_source("t1", "c1", "s1", label="Studio", added_by="u1")

        assert row["source_ref"] == "s1"
        assert row["status"] == "watching"
        assert row["label"] == "Studio"
        assert row["added_by"] == "u1"
        stored = repo.table.get_item(Key={"PK": PK, "SK": "SOURCE#s1"})["Item"]
        assert not any(key.startswith("GSI") for key in stored)

    def test_watching_again_keeps_when_and_by_whom_and_the_label(self, repo) -> None:
        first = repo.watch_source("t1", "c1", "s1", label="Studio", added_by="u1")
        again = repo.watch_source("t1", "c1", "s1", label=None, added_by="u2")

        assert again["added_at"] == first["added_at"]
        assert again["added_by"] == "u1"
        assert again["label"] == "Studio"
        relabelled = repo.watch_source("t1", "c1", "s1", label="Studio A", added_by="u2")
        assert relabelled["label"] == "Studio A"

    def test_get_source(self, repo) -> None:
        assert repo.get_source("t1", "c1", "s1") is None
        repo.watch_source("t1", "c1", "s1", label=None, added_by="u1")
        assert repo.get_source("t1", "c1", "s1")["status"] == "watching"


class TestList:
    def test_each_source_with_its_state_ordered_by_ref(self, repo) -> None:
        repo.watch_source("t1", "c1", "s2", label=None, added_by="u1")
        repo.watch_source("t1", "c1", "s1", label=None, added_by="u1")
        _state(repo, "s1", asset_id="a1", head="100")
        # A state row whose source is no longer watched is not listed.
        _state(repo, "s9", asset_id="a9")
        repo.table.put_item(Item={"PK": PK, "SK": "INFO", "connector_id": "c1"})

        rows = repo.list_sources("t1", "c1")

        assert [source["source_ref"] for source, _ in rows] == ["s1", "s2"]
        assert rows[0][1]["asset_id"] == "a1"
        assert rows[1][1] is None

    def test_another_connector_s_sources_are_not_listed(self, repo) -> None:
        repo.watch_source("t1", "c2", "s1", label=None, added_by="u1")
        assert repo.list_sources("t1", "c1") == []


class TestUnwatch:
    def test_the_source_row_goes_and_the_state_row_stays(self, repo) -> None:
        repo.watch_source("t1", "c1", "s1", label=None, added_by="u1")
        _state(repo, "s1", asset_id="a1")

        assert repo.unwatch_source("t1", "c1", "s1") is True
        assert repo.unwatch_source("t1", "c1", "s1") is False
        assert repo.get_source("t1", "c1", "s1") is None
        assert "Item" in repo.table.get_item(Key={"PK": PK, "SK": "SOURCESTATE#s1"})
        assert repo.get_source_state("t1", "c1", "s1")["asset_id"] == "a1"
        assert repo.get_source_state("t1", "c1", "s2") is None


class TestConnectorDeletion:
    def test_every_source_and_state_row_goes_and_nothing_else(self, repo) -> None:
        for ref in ("s1", "s2"):
            repo.watch_source("t1", "c1", ref, label=None, added_by="u1")
            _state(repo, ref)
        repo.table.put_item(Item={"PK": PK, "SK": "INFO", "connector_id": "c1"})
        repo.table.put_item(Item={"PK": PK, "SK": "SYNC#2026", "connector_id": "c1"})

        assert repo.delete_source_rows("t1", "c1") == 4

        remaining = repo.table.scan()["Items"]
        assert sorted(item["SK"] for item in remaining) == ["INFO", "SYNC#2026"]
