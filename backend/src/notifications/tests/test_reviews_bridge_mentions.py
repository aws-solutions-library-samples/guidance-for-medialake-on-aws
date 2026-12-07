"""Review comment-mention fan-out is deduped, capped, and human-only.

``reviews_bridge_handler._plan_for("CommentCreated", detail)`` turns a
CommentCreated event's ``mentions`` list into one notification per recipient.
Without controls, a comment mentioning the same person twice sent two bells and
a comment with many mentions produced unbounded fan-out. These tests lock in:

* duplicate mentions collapse to ONE notification (first-seen order preserved);
* service principals (``service:*``) are excluded;
* the recipient count is capped at ``MAX_MENTION_RECIPIENTS`` (50).

Author-exclusion is deliberately NOT asserted: the CommentCreated event carries
no author field, so it cannot be done in the bridge.
"""

from __future__ import annotations

import reviews_bridge_handler as bridge

# Pin ``config``/``models`` to the notifications-local modules before importing
# the handler (src/config would otherwise shadow the bare import).
from utils import dynamodb as _ddb  # noqa: F401

MAX = bridge.MAX_MENTION_RECIPIENTS


def _recipients(mentions):
    plan = bridge._plan_for("CommentCreated", {"mentions": mentions, "review_id": "r-1"})
    return [row[0] for row in plan]


def test_single_mention_one_notification():
    assert _recipients(["u-1"]) == ["u-1"]


def test_duplicate_mentions_dedupe_preserving_order():
    assert _recipients(["u-2", "u-1", "u-2", "u-1", "u-2"]) == ["u-2", "u-1"]


def test_service_principals_excluded():
    assert _recipients(["service:indexer", "u-1", "service:router"]) == ["u-1"]


def test_empty_or_missing_mentions_yield_nothing():
    assert _recipients([]) == []
    assert [r[0] for r in bridge._plan_for("CommentCreated", {"review_id": "r-1"})] == []


def test_fan_out_capped_at_max():
    many = [f"user-{i}" for i in range(MAX + 25)]
    out = _recipients(many)
    assert len(out) == MAX
    # The cap keeps the FIRST MAX distinct recipients.
    assert out == many[:MAX]


def test_cap_counts_distinct_recipients_not_raw_mentions():
    # 60 raw mentions but only 10 distinct -> all 10 kept (under the cap),
    # proving the cap is on distinct recipients, not list length.
    distinct = [f"user-{i}" for i in range(10)]
    noisy = distinct * 6  # 60 entries, 10 distinct
    out = _recipients(noisy)
    assert out == distinct
