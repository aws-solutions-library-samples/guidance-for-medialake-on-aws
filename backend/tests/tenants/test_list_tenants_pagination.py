"""``list_tenants`` must read every Scan page and never default to [].

One Scan page is capped at 1 MB and the ``entity_type`` filter is applied after
the page is read, so a single page silently dropped every tenant past it; and a
read error returned ``[]`` — "no tenants" — instead of failing.
"""

from __future__ import annotations

import sys
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from botocore.exceptions import ClientError

_src = str(Path(__file__).resolve().parents[2] / "src")
if _src not in sys.path:
    sys.path.insert(0, _src)


def _tenant(i: int) -> dict:
    return {
        "PK": f"TENANT#t{i}",
        "SK": "META",
        "entity_type": "TENANT",
        "tenant_id": f"t{i}",
        "name": f"Tenant {i}",
        "status": "active",
    }


class _PagedTable:
    def __init__(self, pages):
        self._pages = list(pages)
        self.calls: list[dict] = []

    def scan(self, **kwargs):
        self.calls.append(kwargs)
        page = self._pages.pop(0)
        response = {"Items": page}
        if self._pages:
            response["LastEvaluatedKey"] = {"PK": page[-1]["PK"], "SK": "META"}
        return response


def _repo(table):
    from infra.repository import TenantRepository

    repo = TenantRepository("tenants-test")
    repo._table = table
    return repo


def test_every_page_is_read():
    table = _PagedTable([[_tenant(1), _tenant(2)], [_tenant(3)], [_tenant(4)]])

    tenants = _repo(table).list_tenants()

    assert sorted(t.tenant_id for t in tenants) == ["t1", "t2", "t3", "t4"]
    assert len(table.calls) == 3
    assert "ExclusiveStartKey" in table.calls[1]
    assert "ExclusiveStartKey" in table.calls[2]


def test_status_filter_rides_every_page():
    table = _PagedTable([[_tenant(1)], [_tenant(2)]])

    _repo(table).list_tenants(status_filter="active")

    for call in table.calls:
        assert ":status" in call["ExpressionAttributeValues"]
        assert "#status = :status" in call["FilterExpression"]


def test_read_failure_propagates_instead_of_reading_as_no_tenants():
    table = MagicMock()
    table.scan.side_effect = ClientError(
        {"Error": {"Code": "ProvisionedThroughputExceededException", "Message": "slow"}}, "Scan"
    )

    with pytest.raises(ClientError):
        _repo(table).list_tenants()
