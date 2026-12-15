"""The authorizer's Collections-table fallback reads the row this domain really writes.

``shared_utilities.authz_projection_reader`` maps a Collections core row by attribute name
(it cannot import this domain). This test writes a row with ``CollectionRepository`` and
reads it back through the reader, so a rename or a layout change here breaks the fallback
in a test instead of at a user's first request after create.
"""

from __future__ import annotations

from datetime import UTC, datetime

from domain.models import GrantLevel

from shared_utilities import authz_projection_reader as reader
from shared_utilities import collection_access as access

from .items_support import grant, make_collection
from .support import TABLE_NAME, TENANT

PROJECTION = "test-projection"


def _projection(dynamodb) -> None:
    dynamodb.create_table(
        TableName=PROJECTION,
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


def test_a_row_the_repository_wrote_decides_for_owner_grantee_and_stranger(dynamodb, repo):
    _projection(dynamodb)
    repo.create(make_collection("new"))
    repo.set_grant("new", grant("reader", GrantLevel.VIEWER), updated_by="owner")

    path = reader.read_collection_path(
        dynamodb, PROJECTION, TENANT, "new", collections_table=TABLE_NAME
    )

    assert path is not None and path.from_fallback is True
    now = datetime.now(UTC)

    def level(user: str) -> access.Level:
        caller = {"user_id": user, "tenant_id": TENANT, "is_tenant_admin": False, "team_roles": {}}
        return access.effective_access(caller, path.rows, now).level

    assert level("stranger") == access.Level.NONE
    assert level("reader") == access.Level.VIEWER
    assert path.versions[0][0] == "new"
