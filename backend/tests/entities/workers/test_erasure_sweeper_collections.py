"""Transient face-collection reaping.

This path DELETES Rekognition collections, so its two failure modes both destroy data
that a running pipeline is using:

* An age computed from a timezone-mangled timestamp reaps a collection whose run is
  still going.
* An unknown age treated as "old enough" reaps a collection we know nothing about.

Neither raises. The sweep logs a cheerful `reaped` count and the run it broke fails
somewhere else entirely, which is why the behaviour is pinned rather than reasoned about.

"""

from __future__ import annotations

import os
import sys
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import MagicMock

_entities_src = str(Path(__file__).resolve().parents[2].parent / "src" / "entities")
if _entities_src not in sys.path:
    sys.path.insert(0, _entities_src)

os.environ.setdefault("ENTITIES_DATA_TABLE_NAME", "test-entities-table")

os.environ.setdefault("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")

import pytest  # noqa: E402
from workers.erasure import sweeper  # noqa: E402

NOW = datetime(2026, 8, 17, 20, 0, tzinfo=UTC)


class _FakeRekognition:
    """Only the three calls the sweep makes."""

    class exceptions:  # noqa: N801 - mirrors the boto3 client attribute
        class ResourceNotFoundException(Exception):  # noqa: N818 - the boto3 name
            pass

    def __init__(self, collections: dict[str, object]):
        self._collections = collections
        self.deleted: list[str] = []

    def get_paginator(self, name: str):
        assert name == "list_collections"
        pages = [{"CollectionIds": list(self._collections)}]
        paginator = MagicMock()
        paginator.paginate.return_value = pages
        return paginator

    def describe_collection(self, *, CollectionId: str) -> dict:  # noqa: N803
        created = self._collections[CollectionId]
        return {} if created is None else {"CreationTimestamp": created}

    def delete_collection(self, *, CollectionId: str) -> dict:  # noqa: N803
        self.deleted.append(CollectionId)
        return {}


@pytest.fixture
def reap(monkeypatch):
    """Run the sweep against a fake Rekognition, returning (result, deleted_ids)."""

    def _run(collections: dict[str, object]):
        from infra import transient_collections

        fake = _FakeRekognition(collections)
        monkeypatch.setattr(sweeper.boto3, "client", lambda service: fake)
        # These collections carry the released face-cluster `transient-` prefix, which
        # has no TRANSIENTFACE# row: the age rule alone decides them (person-faces).
        monkeypatch.setattr(transient_collections, "list_rows", lambda: {})
        result = sweeper.reap_transient_collections(now=NOW)
        return result, fake.deleted

    return _run


def _transient(name: str) -> str:
    return f"{sweeper._transient_prefix()}{name}"


class TestAnAwareTimestampIsCONVERTEDNotRelabelled:
    """`.replace(tzinfo=UTC)` overwrites the offset instead of converting, which MOVES
    the instant. boto3 returns an aware datetime, so a collection created an hour ago in
    a UTC-5 zone read as six hours old and was deleted mid-run."""

    def test_a_recent_collection_in_a_negative_offset_zone_survives(self, reap):
        # 14:00-05:00 is 19:00Z — one hour before NOW, far inside the 24h window.
        # Relabelled as 14:00Z it appears six hours old, which is still inside 24h, so
        # push it to the edge: 24h - 1h of real age, mangled by +5h, crosses the cutoff.
        real_age = timedelta(hours=sweeper.TRANSIENT_COLLECTION_MAX_AGE_HOURS - 2)
        created = (NOW - real_age).astimezone(timezone(timedelta(hours=-5)))
        _result, deleted = reap({_transient("live"): created})
        assert deleted == [], (
            "a collection two hours inside the retention window was reaped — the offset "
            "was relabelled rather than converted, ageing it by five hours"
        )

    def test_a_genuinely_old_collection_is_still_reaped(self, reap):
        created = NOW - timedelta(hours=sweeper.TRANSIENT_COLLECTION_MAX_AGE_HOURS + 1)
        _result, deleted = reap({_transient("stale"): created})
        assert deleted == [_transient("stale")]

    def test_the_same_instant_expressed_in_two_zones_decides_identically(self, reap):
        """The property, not just the one case: an instant is an instant."""
        instant = NOW - timedelta(hours=1)
        for offset in (0, -5, +9, -11):
            created = instant.astimezone(timezone(timedelta(hours=offset)))
            _result, deleted = reap({_transient(f"z{offset}"): created})
            assert deleted == [], f"offset {offset:+d} changed the verdict"


class TestAnUnknownAgeIsNotAnOldAge:
    """`if created and ...` short-circuited past the `continue` when the timestamp was
    missing, dropping straight into the delete — so a collection whose age could not be
    established was reaped unconditionally."""

    def test_a_collection_with_no_timestamp_is_skipped_not_deleted(self, reap):
        _result, deleted = reap({_transient("unknown"): None})
        assert deleted == [], "a collection of unknown age was reaped"

    def test_it_is_still_counted_as_examined(self, reap):
        result, _deleted = reap({_transient("unknown"): None})
        assert result["examined"] == 1
        assert result["reaped"] == 0

    def test_a_missing_timestamp_does_not_stop_the_sweep(self, reap):
        """One undescribable collection must not shield the genuinely stale ones behind
        it, or a single bad row parks the sweep forever."""
        old = NOW - timedelta(hours=sweeper.TRANSIENT_COLLECTION_MAX_AGE_HOURS + 1)
        _result, deleted = reap({_transient("unknown"): None, _transient("stale"): old})
        assert deleted == [_transient("stale")]


class TestOnlyTransientCollectionsAreEverConsidered:
    """The blast radius. A tenant's real face collection must never be in scope."""

    def test_a_non_transient_collection_is_not_examined_or_deleted(self, reap):
        old = NOW - timedelta(days=400)
        result, deleted = reap({"ml2-test-t-default-00000000": old})
        assert deleted == []
        assert result["examined"] == 0
