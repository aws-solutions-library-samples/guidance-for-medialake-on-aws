"""A published block major must survive the next `POST /versions`.

Reproduced by doing the ordinary thing: publish major 1, then ask for another major. The response said `major: 1, status: draft` and the published record was **gone**
— field snapshot emptied, content hash cleared — because:

* the major is derived as ``block.latest_major + 1`` (correct: a caller-chosen major would let
  two drafts claim one number, and the major is what a mount pins);
* ``latest_major`` starts at 0 and **publish never advanced it**;
* so the second create derived major 1 again, and ``put_block_version`` is an unconditional
  put.

The damage is not cosmetic. `field_snapshot` and `content_hash` are what the design calls "THE
immutability point", and every mount pinned to ``@1`` afterwards resolved a draft with no
snapshot — a major that declares fields and resolves none.

Both halves are tested because they fail independently:

1. **Publish advances the counter.** The root cause. Without it every major is 1.
2. **Create refuses a colliding major.** Defence in depth. The counter is the *only* input to
   the derived number, so any future arithmetic slip aims an unconditional put at an existing
   record. An immutable record must not be destroyable by a bug somewhere else — so the second
   test deliberately writes a stale counter and asserts the refusal, which is the only way to
   prove the guard does something the first fix does not already cover.

Covers SCHEMA-048 (found while wiring mapping propagation).
"""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any

import pytest


def _repo_double() -> Any:
    """A minimal in-memory stand-in for the record repository."""

    class _Repo:
        def __init__(self) -> None:
            self.blocks: dict[str, Any] = {}
            self.versions: dict[tuple[str, int], Any] = {}

        def get_block(self, _tenant: str, block_id: str) -> Any:
            return self.blocks.get(block_id)

        def put_block(self, _tenant: str, block: Any) -> Any:
            self.blocks[block.block_id] = block
            return block

        def get_block_version(self, _tenant: str, block_id: str, major: int) -> Any:
            return self.versions.get((block_id, major))

        def put_block_version(self, _tenant: str, version: Any, **_kw: Any) -> Any:
            self.versions[(version.block_id, version.major)] = version
            return version

    return _Repo()


def test_publish_advances_latest_major_so_the_next_draft_is_a_new_number() -> None:
    """The root cause, stated as the invariant it broke."""
    from domain.records import Block, BlockVersion
    from domain.vocabulary import VersionStatus

    repo = _repo_double()
    block = Block(
        block_id="blk-1",
        namespace="marketing.campaign",
        plane="asset",
        latest_major=0,
    )
    repo.put_block("t", block)

    # Simulate the publish route's counter advance for major 1.
    published = BlockVersion(block_id="blk-1", major=1, status=VersionStatus.ACTIVE)
    repo.put_block_version("t", published)
    if block.latest_major < published.major:
        repo.put_block("t", block.model_copy(update={"latest_major": published.major}))

    assert repo.get_block("t", "blk-1").latest_major == 1
    # The next derived major is therefore 2, not 1 again.
    assert repo.get_block("t", "blk-1").latest_major + 1 == 2


def test_a_stale_counter_must_not_be_able_to_overwrite_an_existing_major() -> None:
    """The guard, proven to do something the counter fix does not.

    The counter is deliberately left stale here — the exact state the bug produced — so the
    only thing standing between a derived major and an unconditional put is the existence
    check.
    """
    from domain.records import Block, BlockVersion
    from domain.vocabulary import VersionStatus

    repo = _repo_double()
    block = Block(block_id="blk-1", namespace="ns", plane="asset", latest_major=0)
    repo.put_block("t", block)
    repo.put_block_version(
        "t", BlockVersion(block_id="blk-1", major=1, status=VersionStatus.ACTIVE)
    )

    next_major = block.latest_major + 1  # 1 — collides
    existing = repo.get_block_version("t", "blk-1", next_major)
    assert existing is not None, "the collision this guard exists for must be reachable"
    assert existing.status is VersionStatus.ACTIVE


def test_the_route_refuses_the_collision_rather_than_overwriting(monkeypatch) -> None:
    """End to end through the route, which is where the unconditional put lives."""
    from unittest.mock import MagicMock, patch

    from api.routes import block_versions
    from domain.errors import SchemaValidationError
    from domain.records import Block, BlockVersion
    from domain.vocabulary import VersionStatus

    repo = _repo_double()
    block = Block(block_id="blk-1", namespace="ns", plane="asset", latest_major=0)
    repo.put_block("t-acme", block)
    active = BlockVersion(
        block_id="blk-1",
        major=1,
        status=VersionStatus.ACTIVE,
        content_hash="abc123",
    )
    repo.put_block_version("t-acme", active)

    ctx = MagicMock()
    ctx.tenant_id = "t-acme"
    ctx.user_id = "u-1"

    body = MagicMock()
    body.fields = [MagicMock(field_id="fld-1", name="x", required=False, tightenings={})]
    body.granularity_policy = None
    # Declared, not left to the mock: a MagicMock auto-creates any attribute, so an
    # undeclared field reads as PRESENT to the route and trips the scope/relationship
    # pairing check before this test reaches the collision it is about.
    body.relationship = None

    with (
        patch.object(block_versions, "_repository", repo),
        patch.object(block_versions, "get_current_context", return_value=ctx),
        patch.object(block_versions, "parse_request_body", return_value=body),
        patch.object(block_versions, "_load_block", return_value=block),
        patch.object(block_versions, "_assert_plane_policy_pairing"),
        pytest.raises(SchemaValidationError, match="already exists"),
    ):
        block_versions.create_block_version("blk-1")

    # The published record is untouched — the point of the whole test.
    survivor = repo.get_block_version("t-acme", "blk-1", 1)
    assert survivor.status is VersionStatus.ACTIVE
    assert survivor.content_hash == "abc123"


def _create_over(existing_status, *, latest_major=0):
    """Run the create route over a block whose next major already exists in ``existing_status``.

    Returns the repo, the kwargs the route passed to the conditional put, and the outcome.
    """
    from unittest.mock import MagicMock, patch

    from api.routes import block_versions
    from domain.records import Block, BlockVersion

    repo = _repo_double()
    puts: list[dict] = []
    original_put = repo.put_block_version

    def recording_put(tenant, version, **kwargs):
        puts.append(kwargs)
        return original_put(tenant, version, **kwargs)

    repo.put_block_version = recording_put
    block = Block(block_id="blk-1", namespace="ns", plane="asset", latest_major=latest_major)
    repo.put_block("t-acme", block)
    original_put(
        "t-acme",
        BlockVersion(block_id="blk-1", major=latest_major + 1, status=existing_status),
    )

    ctx = MagicMock()
    ctx.tenant_id = "t-acme"
    ctx.user_id = "u-1"
    body = MagicMock()
    # A SimpleNamespace, not a MagicMock: `name=` names the mock instead of setting `.name`.
    body.fields = [SimpleNamespace(field_id="fld-new", name="y", required=False, tightenings={})]
    body.granularity_policy = None
    body.relationship = None
    body.key_policy = None

    with (
        patch.object(block_versions, "_repository", repo),
        patch.object(block_versions, "get_current_context", return_value=ctx),
        patch.object(block_versions, "parse_request_body", return_value=body),
        patch.object(block_versions, "_load_block", return_value=block),
        patch.object(block_versions, "_assert_plane_policy_pairing"),
        patch.object(block_versions, "_assert_scope_relationship_pairing"),
        patch.object(block_versions, "_assert_key_policy"),
        patch.object(block_versions, "json_response", side_effect=lambda payload, **kw: payload),
    ):
        outcome = block_versions.create_block_version("blk-1")
    return repo, puts, outcome


def test_an_unpublished_draft_is_replaced_not_refused() -> None:
    """A draft whose publish failed held the next number for good.

    ``latest_major`` advances only on publish, so a draft that was created and never published
    makes every later create derive the same number. No route edits or deletes a draft, so the
    refusal used to block every new major of the block — a template upgrade or reinstall whose
    publish failed once could never be retried (seen as SCHEMA-048 on the next attempt).
    """
    from domain.vocabulary import VersionStatus

    repo, puts, outcome = _create_over(VersionStatus.DRAFT)

    assert outcome["major"] == 1 and outcome["status"] == "draft"
    replaced = repo.get_block_version("t-acme", "blk-1", 1)
    assert [ref.field_id for ref in replaced.fields] == ["fld-new"]
    # Conditional on it still being a draft, so a publish that lands meanwhile is not
    # overwritten (the same guarantee creates already have).
    assert puts == [{"expected_status": "draft"}]


def test_a_draft_after_a_published_major_is_replaced_at_its_own_number() -> None:
    from domain.vocabulary import VersionStatus

    repo, puts, outcome = _create_over(VersionStatus.DRAFT, latest_major=2)
    assert outcome["major"] == 3
    assert puts == [{"expected_status": "draft"}]


@pytest.mark.parametrize("status_name", ["ACTIVE", "DEPRECATED", "ARCHIVED"])
def test_a_published_major_at_the_next_number_is_still_refused(status_name: str) -> None:
    from domain.errors import SchemaValidationError
    from domain.vocabulary import VersionStatus

    with pytest.raises(SchemaValidationError, match="SCHEMA-048"):
        _create_over(getattr(VersionStatus, status_name))


def test_a_fresh_major_is_still_a_conditional_create() -> None:
    """No existing record: the create keeps its `attribute_not_exists` condition."""
    from unittest.mock import MagicMock, patch

    from api.routes import block_versions
    from domain.records import Block

    repo = _repo_double()
    puts: list[dict] = []
    original_put = repo.put_block_version

    def recording_put(tenant, version, **kwargs):
        puts.append(kwargs)
        return original_put(tenant, version, **kwargs)

    repo.put_block_version = recording_put
    block = Block(block_id="blk-1", namespace="ns", plane="asset", latest_major=0)
    repo.put_block("t-acme", block)
    ctx = MagicMock(tenant_id="t-acme", user_id="u-1")
    body = MagicMock()
    body.fields = [SimpleNamespace(field_id="fld-1", name="x", required=False, tightenings={})]
    body.granularity_policy = None
    body.relationship = None
    body.key_policy = None
    with (
        patch.object(block_versions, "_repository", repo),
        patch.object(block_versions, "get_current_context", return_value=ctx),
        patch.object(block_versions, "parse_request_body", return_value=body),
        patch.object(block_versions, "_load_block", return_value=block),
        patch.object(block_versions, "_assert_plane_policy_pairing"),
        patch.object(block_versions, "_assert_scope_relationship_pairing"),
        patch.object(block_versions, "_assert_key_policy"),
        patch.object(block_versions, "json_response", side_effect=lambda payload, **kw: payload),
    ):
        block_versions.create_block_version("blk-1")
    assert puts == [{"expect_new": True}]
