"""Review-queue notifications.

A review that lands in a queue with nobody named tells the queue's user members; members
who belong only through a team are not notified individually (``ReviewQueued`` lists user
members only). An overdue review whose queue has no members tells the requester that
nobody can pick it up.
"""

from __future__ import annotations

import reviews_bridge_handler as bridge

# Pin ``config``/``models`` to the notifications-local modules before importing
# the handler (src/config would otherwise shadow the bare import).
from utils import dynamodb as _ddb  # noqa: F401


def test_a_queued_review_notifies_each_human_member():
    plan = bridge._plan_for(
        "ReviewQueued",
        {
            "review_id": "r-1",
            "title": "Merge two people",
            "notify_user_ids": ["m1", "service:agent", "m2"],
        },
    )
    assert [row[0] for row in plan] == ["m1", "m2"]
    assert all(row[3] == "Review waiting in your queue" for row in plan)


def test_a_queued_review_with_no_members_notifies_nobody():
    assert bridge._plan_for("ReviewQueued", {"review_id": "r-1", "notify_user_ids": []}) == []
    assert bridge._plan_for("ReviewQueued", {"review_id": "r-1"}) == []


def test_an_unstaffed_overdue_review_tells_the_requester_why():
    plan = bridge._plan_for(
        "ReviewSlaBreached",
        {"review_id": "r-1", "requested_by": "req", "needs_staffing": True},
    )
    assert [(row[0], row[3]) for row in plan] == [("req", "Review has nobody to pick it up")]
    assert "no members" in plan[0][4]


def test_a_staffed_overdue_review_says_overdue():
    plan = bridge._plan_for(
        "ReviewSlaBreached",
        {"review_id": "r-1", "requested_by": "req", "needs_staffing": False},
    )
    assert [(row[0], row[3]) for row in plan] == [("req", "Review overdue")]
