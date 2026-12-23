"""A published row survives every later write, majors and minors alike.

The original failure: the next major was derived from ``block.latest_major + 1``, publish
never advanced the counter, and an unconditional put wrote a draft over published major 1,
emptying its field snapshot and content hash. Every published version now has its own row,
keyed by the full ``MAJOR.MINOR.PATCH``, and every write of one is conditional:

1. **Publish moves the counter in its own transaction**, so the next major is a new number.
2. **A stale counter still cannot overwrite.** The new row is a create
   (``attribute_not_exists``), so a counter that failed to advance aims the write at an
   existing row and is refused with ``SCHEMA-063`` rather than replacing it.
3. **A minor or patch changes only the status of the row it supersedes.**

Covers SCHEMA-063 for rows; the draft flow itself is in ``test_draft_flow.py``.
"""

from __future__ import annotations

from domain.vocabulary import VersionStatus

from .test_draft_flow import (
    _BLOCK,
    _COUNT,
    _V1,
    TENANT,
    _call,
    _draft_and_publish,
    _publish_first,
    _ref,
)
from .test_draft_flow import context as context  # noqa: F401 - fixture
from .test_draft_flow import repo as repo_fixture

repo = repo_fixture


def test_publish_advances_latest_major_so_the_next_major_is_a_new_number(repo) -> None:
    _publish_first()
    assert repo.get_block(TENANT, _BLOCK).latest_major == 1
    status, body = _draft_and_publish([_ref(_V1[0]["fieldId"], "title", required=True)])
    assert status == 200, body
    assert body["data"]["version"]["version"] == "2.0.0"
    assert repo.get_block_version(TENANT, _BLOCK, 1, 0, 0).content_hash


def test_a_stale_counter_cannot_overwrite_a_published_row(repo) -> None:
    first = _publish_first()
    block = repo.get_block(TENANT, _BLOCK)
    # A counter that failed to advance: the next major would be 1 again.
    repo.put_block(TENANT, block.model_copy(update={"latest_major": 0, "revision": 0}))
    status, _body, _ = _call("POST", "/draft", {"fields": _V1})
    assert status == 201
    # Drop the base so the classifier sees a first version and aims at 1.0.0.
    draft = repo.get_draft(TENANT, _BLOCK)
    repo.delete_draft(TENANT, _BLOCK)
    repo.put_draft(
        TENANT,
        draft.model_copy(update={"base_version": None, "revision": 0}),
        expect_new=True,
    )
    status, body, _ = _call("POST", "/draft/publish")
    assert status == 409, body
    assert body["error"]["code"] == "SCHEMA-063"
    stored = repo.get_block_version(TENANT, _BLOCK, 1, 0, 0)
    assert stored.status is VersionStatus.ACTIVE
    assert stored.content_hash == first["version"]["contentHash"]
    assert stored.field_snapshot


def test_a_minor_changes_only_the_status_of_the_row_it_supersedes(repo) -> None:
    _publish_first()
    before = repo.get_block_version(TENANT, _BLOCK, 1, 0, 0)
    status, body = _draft_and_publish([*_V1, _ref(_COUNT, "count")])
    assert status == 200, body
    after = repo.get_block_version(TENANT, _BLOCK, 1, 0, 0)
    assert after.status is VersionStatus.SUPERSEDED
    assert after.model_dump(exclude={"status"}) == before.model_dump(exclude={"status"})
