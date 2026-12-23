"""Presentation-art provenance rows against moto.

What is worth testing here is the READ BOUND, because it is the one property a
mocked repository cannot show and the one that only fails on the largest tenant:

* ``list_for_tenant`` is bounded and SAYS SO. A credits register that silently
  returns the first page as though it were the whole register understates what the
  tenant displays, which for a licence obligation is the failure that matters.
* ``list_for_entity`` is deliberately unbounded, and safely so — its row count is
  the slot vocabulary, not anything a caller can grow.
* The ``ARTREG#`` register enumerates art and nothing else, so a tenant partition
  full of other projections cannot leak into it.

"""

from __future__ import annotations

import os
import sys
from pathlib import Path

import boto3
import pytest
from moto import mock_aws

from tests._support.activity import make_test_ctx

_entities_src = str(Path(__file__).resolve().parents[2].parent / "src" / "entities")
if _entities_src not in sys.path:
    sys.path.insert(0, _entities_src)

TABLE_NAME = "test-entities-display-art"
os.environ.setdefault("ENTITIES_DATA_TABLE_NAME", TABLE_NAME)
os.environ.setdefault("ENTITIES_CONTROL_TABLE_NAME", TABLE_NAME)

from infra import display_art_repository as repo_module  # noqa: E402
from infra.display_art_repository import (  # noqa: E402
    TENANT_ART_SCAN_LIMIT,
    DisplayArtRepository,
)

TENANT = "tenant-1"


@pytest.fixture()
def repo(monkeypatch):
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", TABLE_NAME)
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", TABLE_NAME)
    monkeypatch.setenv("AWS_DEFAULT_REGION", "us-east-1")
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "testing")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "testing")
    with mock_aws():
        dynamodb = boto3.resource("dynamodb", region_name="us-east-1")
        dynamodb.create_table(
            TableName=TABLE_NAME,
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
        monkeypatch.setattr(repo_module, "_resource", None)
        from infra import entity_writes

        monkeypatch.setattr(entity_writes, "_client_cache", None)
        yield DisplayArtRepository()


def _put(repo: DisplayArtRepository, entity_id: str, slot: str = "poster") -> dict:
    # Art is only written for a live entity, so the entity's CORE row comes first.
    boto3.resource("dynamodb", region_name="us-east-1").Table(TABLE_NAME).put_item(
        Item={"PK": f"TENANT#{TENANT}#ENTITY#{entity_id}", "SK": "CORE", "status": "active"}
    )
    return repo.put(
        TENANT,
        entity_id,
        slot,
        object_key=f"tenant/{TENANT}/entity/{entity_id}/{slot}/abc.webp",
        media_path=f"/media/display/tenant/{TENANT}/entity/{entity_id}/{slot}/abc.webp",
        content_type="image/webp",
        content_hash="h" * 64,
        size_bytes=1024,
        width=800,
        height=1200,
        origin="human",
        created_by="user-1",
        ctx=make_test_ctx(),
    )


class TestTenantReadIsBoundedAndSaysSo:
    def test_a_short_register_is_complete(self, repo):
        for index in range(5):
            _put(repo, f"e-{index}")

        rows, has_more = repo.list_for_tenant(TENANT)

        assert len(rows) == 5
        assert has_more is False

    def test_the_bound_truncates_and_reports_it(self, repo):
        """The property that only shows up on a large tenant.

        Exercised with an explicit small limit rather than by writing
        ``TENANT_ART_SCAN_LIMIT`` rows, which would be a slow test of the same
        branch. The production default is asserted separately.
        """
        for index in range(12):
            _put(repo, f"e-{index:03d}")

        rows, has_more = repo.list_for_tenant(TENANT, limit=10)

        assert len(rows) == 10
        assert has_more is True, "a truncated register must announce itself"

    def test_an_exactly_full_page_is_not_reported_as_truncated(self, repo):
        """Off-by-one guard: exactly ``limit`` rows is a COMPLETE register.

        Reporting truncation here would put a permanent "incomplete" warning on a
        register that is in fact whole.
        """
        for index in range(10):
            _put(repo, f"e-{index:03d}")

        rows, has_more = repo.list_for_tenant(TENANT, limit=10)

        assert len(rows) == 10
        assert has_more is False

    def test_the_default_bound_is_the_documented_constant(self, repo):
        _put(repo, "e-1")

        rows, has_more = repo.list_for_tenant(TENANT)

        assert TENANT_ART_SCAN_LIMIT == 1000
        assert len(rows) == 1
        assert has_more is False

    def test_rows_are_scoped_to_one_tenant(self, repo):
        _put(repo, "e-1")
        boto3.resource("dynamodb", region_name="us-east-1").Table(TABLE_NAME).put_item(
            Item={"PK": "TENANT#tenant-2#ENTITY#e-9", "SK": "CORE", "status": "active"}
        )
        repo.put(
            "tenant-2",
            "e-9",
            "poster",
            object_key="tenant/tenant-2/entity/e-9/poster/z.webp",
            media_path="/media/display/tenant/tenant-2/entity/e-9/poster/z.webp",
            content_type="image/webp",
            content_hash="z" * 64,
            size_bytes=1,
            width=800,
            height=1200,
            origin="human",
            created_by="user-2",
            ctx=make_test_ctx(),
        )

        rows, _ = repo.list_for_tenant(TENANT)

        assert [row["entity_id"] for row in rows] == ["e-1"]

    def test_only_art_rows_are_enumerated(self, repo):
        """The ``ARTREG#`` register must not pick up other projections.

        The register is rendered directly from these rows, so a stray row from
        another projection would surface as a broken credit entry.
        """
        _put(repo, "e-1")
        boto3.resource("dynamodb", region_name="us-east-1").Table(TABLE_NAME).put_item(
            Item={"PK": f"TENANT#{TENANT}", "SK": "ENTITYTYPE#e-1", "entity_id": "e-1"}
        )

        rows, _ = repo.list_for_tenant(TENANT)

        assert len(rows) == 1
        assert rows[0]["SK"].startswith("ARTREG#")


class TestPerEntityReadStaysUnbounded:
    def test_every_slot_comes_back(self, repo):
        """Bounded per tenant, unbounded per entity — the split is deliberate.

        Delete and merge both enumerate an entity's art and must see all of it; a
        slot they missed would leave an orphaned object nothing reclaims.
        """
        for slot in ("poster", "banner", "square"):
            _put(repo, "e-1", slot)

        rows = repo.list_for_entity(TENANT, "e-1")

        assert {row["slot"] for row in rows} == {"poster", "banner", "square"}

    def test_delete_all_returns_every_object_key_to_reclaim(self, repo):
        for slot in ("poster", "banner"):
            _put(repo, "e-1", slot)

        keys = repo.delete_all_for_entity(TENANT, "e-1")

        assert len(keys) == 2
        assert repo.list_for_entity(TENANT, "e-1") == []
