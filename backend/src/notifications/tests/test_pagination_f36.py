"""Unread count and mark-all-read must consume every DynamoDB page.

A single ``Query`` page is capped at 1 MB of evaluated items; the badge count
and "mark all as read" used to stop there. We cannot make moto emit a 1 MB
page, so the table is stubbed to hand back ``LastEvaluatedKey`` across pages
and the assertions check that every page was consumed.
"""

from __future__ import annotations

import os
from unittest.mock import MagicMock

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")
os.environ.setdefault("AWS_REGION", "us-east-1")

from utils import dynamodb as ddb_mod  # noqa: E402


def _repo_with_pages(pages: list[dict]) -> tuple[ddb_mod.NotificationRepository, MagicMock]:
    repo = ddb_mod.NotificationRepository(table_name="t")
    table = MagicMock()
    table.query.side_effect = pages
    repo._table = table  # the ``table`` property is lazily built from this slot
    return repo, table


class TestUnreadCountPaginates:
    def test_sums_counts_across_pages(self):
        repo, table = _repo_with_pages(
            [
                {"Count": 3, "LastEvaluatedKey": {"PK": "USER#u", "SK": "NOTIF#a"}},
                {"Count": 2, "LastEvaluatedKey": {"PK": "USER#u", "SK": "NOTIF#b"}},
                {"Count": 4},
            ]
        )
        assert repo.get_unread_count("t", "u") == 9
        assert table.query.call_count == 3
        # Each follow-up query resumes from the previous page's cursor.
        assert table.query.call_args_list[1].kwargs["ExclusiveStartKey"] == {
            "PK": "USER#u",
            "SK": "NOTIF#a",
        }
        assert table.query.call_args_list[2].kwargs["ExclusiveStartKey"] == {
            "PK": "USER#u",
            "SK": "NOTIF#b",
        }

    def test_single_page_unchanged(self):
        repo, table = _repo_with_pages([{"Count": 5}])
        assert repo.get_unread_count("t", "u") == 5
        assert table.query.call_count == 1


class TestMarkAllAsReadPaginates:
    def test_updates_rows_from_every_page(self):
        repo, table = _repo_with_pages(
            [
                {
                    "Items": [{"PK": "USER#u", "SK": "NOTIF#1"}],
                    "LastEvaluatedKey": {"PK": "USER#u", "SK": "NOTIF#1"},
                },
                {"Items": [{"PK": "USER#u", "SK": "NOTIF#2"}, {"PK": "USER#u", "SK": "NOTIF#3"}]},
            ]
        )
        repo.mark_all_as_read("t", "u")
        assert table.query.call_count == 2
        updated = {c.kwargs["Key"]["SK"] for c in table.update_item.call_args_list}
        assert updated == {"NOTIF#1", "NOTIF#2", "NOTIF#3"}
