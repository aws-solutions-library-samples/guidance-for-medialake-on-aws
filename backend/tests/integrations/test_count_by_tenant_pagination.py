"""``count_by_tenant`` must sum every COUNT page.

One ``Select=COUNT`` page covers at most 1 MB of index entries, so a tenant
with many integrations was undercounted and admitted integrations past
``MAX_INTEGRATIONS_PER_TENANT``.
"""

from __future__ import annotations


class _PagedTable:
    def __init__(self, counts):
        self._counts = list(counts)
        self.calls: list[dict] = []

    def query(self, **kwargs):
        self.calls.append(kwargs)
        count = self._counts.pop(0)
        response = {"Count": count, "ScannedCount": count}
        if self._counts:
            response["LastEvaluatedKey"] = {"GSI1PK": "x", "GSI1SK": str(len(self.calls))}
        return response


def _repo(table):
    from integrations.infra.repositories import IntegrationRepository

    return IntegrationRepository(table=table)


def test_count_sums_every_page():
    table = _PagedTable([300, 250, 7])

    assert _repo(table).count_by_tenant("t-1") == 557
    assert len(table.calls) == 3
    assert table.calls[0].get("Select") == "COUNT"
    assert "ExclusiveStartKey" in table.calls[1]


def test_single_page_is_unchanged():
    table = _PagedTable([12])
    assert _repo(table).count_by_tenant("t-1") == 12
    assert len(table.calls) == 1
