"""The audit erasure worker deletes tenant documents by query as the activity-audit role.

The ``write`` action group is ``indices:data/write/*``, which includes
``indices:data/write/delete/byquery``. No wider group (``manage``, ``crud`` with admin
actions) is needed: the worker does not ``slice``, so it never calls
``indices:admin/shards/search_shards``. This pins that the role keeps ``write`` on both
index families and gains nothing wider.
"""

from __future__ import annotations

import re
from pathlib import Path

SOURCE = (Path(__file__).resolve().parents[2] / "stacks" / "data_plane_stack.py").read_text()


def _category_block() -> str:
    match = re.search(
        r"register_category\(\s*OpenSearchCategory\(\s*name=OsConst\.CATEGORY_ACTIVITY_AUDIT,(.*?)\)\s*\)",
        SOURCE,
        re.S,
    )
    assert match, "activity-audit category not found"
    return match.group(1)


def test_role_covers_both_log_families_with_write() -> None:
    block = _category_block()
    assert 'index_patterns=["activity-*", "audit-*"]' in block
    assert 'allowed_actions=["create_index", "write", "read"]' in block


def test_role_holds_no_admin_action_group() -> None:
    block = _category_block()
    for wider in ("manage", "indices_all", "search_shards"):
        assert wider not in block
