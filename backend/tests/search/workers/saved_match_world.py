"""Fakes for the saved-match worker tests.

OpenSearch is a fake that holds content documents and registered saved matches (each with a
Python predicate standing in for the percolator query). The two DynamoDB tables run on moto.
"""

from __future__ import annotations

import os
import time

import boto3
import pytest
from domain.saved_match import SavedMatchRecord, canonical_rule
from infra import saved_match_state as state
from infra import saved_match_store as store
from moto import mock_aws
from workers.saved_match import logic

T = "tnt_0000000000000001"
OTHER = "tnt_0000000000000002"
R1 = "collection:c1:rule:r1"
R2 = "collection:c1:rule:r2"
_NOW = "2026-01-01T00:00:00+00:00"


class FakeOpenSearch:
    """Content read aliases and the percolator index, with every call recorded."""

    def __init__(self):
        self.documents: dict[tuple[str, str, str], dict] = {}
        self.rules: dict[str, dict] = {}
        self.calls: list[tuple[str, dict]] = []
        self.reads_until_visible = 0

    def put(self, tenant, kind, doc_id, seq, **fields):
        """Store a document the way the indexers do: ``_id`` and ``doc_id`` are ``{tenant}:{id}``."""
        index_id = f"{tenant}:{doc_id}"
        self.documents[(tenant, kind, index_id)] = {
            "document_kind": kind,
            "tenant_id": tenant,
            "doc_seq": seq,
            "doc_id": index_id,
            **fields,
        }

    def search(self, index, body):
        self.calls.append((index, body))
        if index.startswith("saved-matches_"):
            return self._percolate(index, body)
        return self._read(body)

    def _read(self, body):
        filters = body["query"]["bool"]["filter"]
        tenant = next(f["term"]["tenant_id"] for f in filters if "tenant_id" in f["term"])
        kind = next(f["term"]["document_kind"] for f in filters if "document_kind" in f["term"])
        if self.reads_until_visible > 0:
            self.reads_until_visible -= 1
            return {"hits": {"hits": []}}
        hits = []
        for doc_id in body["query"]["bool"]["must"][0]["ids"]["values"]:
            source = self.documents.get((tenant, kind, doc_id))
            if source is not None:
                hits.append({"_id": doc_id, "_source": dict(source)})
        return {"hits": {"hits": hits}}

    def _percolate(self, index, body):
        clauses = body["query"]["bool"]["filter"]
        tenant = next(f["term"]["tenant_id"] for f in clauses if "tenant_id" in f["term"])
        target = next(
            f["term"]["saved_match_target"] for f in clauses if "saved_match_target" in f["term"]
        )
        assert index == f"saved-matches_{tenant}"
        document = body["query"]["bool"]["must"][0]["percolate"]["document"]
        hits = []
        for saved_match_id, rule in sorted(self.rules.items()):
            if (
                rule["tenant"] == tenant
                and rule["target"] == target
                and rule["predicate"](document)
            ):
                hits.append(
                    {
                        "_id": saved_match_id,
                        "_source": {
                            "saved_match_id": saved_match_id,
                            "owner_ref": rule["owner_ref"],
                            "saved_match_version": rule["version"],
                        },
                    }
                )
        return {"hits": {"hits": hits}}

    def percolations(self):
        return [c for c in self.calls if c[0].startswith("saved-matches_")]

    def reads(self):
        return [c for c in self.calls if not c[0].startswith("saved-matches_")]


def _create_tables():
    for env_var, module in ((store.TABLE_ENV_VAR, store), (state.TABLE_ENV_VAR, state)):
        name = f"{env_var.lower()}-test"
        os.environ[env_var] = name
        boto3.client("dynamodb").create_table(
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
        module._resource = None
    store._client = None


class World:
    """Fake OpenSearch plus the real stores, with helpers to register and run events."""

    def __init__(self):
        self.os = FakeOpenSearch()
        self.sleeps: list[float] = []

    def register(self, tenant, owner, predicate, *, version=1, target="asset"):
        saved_match_id = f"sm_{owner}_{tenant}"
        record = SavedMatchRecord(
            tenant, owner, saved_match_id, target, version, canonical_rule({"v": version})
        )
        store.put(record, _NOW)
        self.os.rules[saved_match_id] = {
            "tenant": tenant,
            "owner_ref": owner,
            "version": version,
            "target": target,
            "predicate": predicate,
        }
        return saved_match_id

    def deregister(self, tenant, owner):
        store.delete(tenant, owner)
        self.os.rules.pop(f"sm_{owner}_{tenant}", None)

    def event(self, seq, *, tenant=T, kind="asset", doc_id="a1", deleted=False, age=0.0):
        emitted = time.time() - age if age else None
        return logic.DocumentEvent(tenant, kind, doc_id, seq, deleted, emitted_at=emitted)

    def run(self, event):
        return logic.process(event, client=self.os, sleep=self.sleeps.append)

    def state(self, tenant=T, kind="asset", doc_id="a1"):
        return state.get(tenant, kind, doc_id)


@pytest.fixture
def world(monkeypatch):
    with mock_aws():
        monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
        _create_tables()
        yield World()


def tagged(tag):
    return lambda doc: tag in (doc.get("tags") or [])


def by_type(name):
    return lambda doc: doc.get("asset_type") == name
