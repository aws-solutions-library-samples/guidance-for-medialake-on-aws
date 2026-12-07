"""Route-level tests for the appearance rollup reads.

Two views of one ledger, and the tests are mostly about the difference between them:

* ``GET /entities/{id}/rollups`` — the identity's own totals. 404s on an unknown id,
  because "this person has no appearances" and "this person is not yours" are different
  answers and conflating them lets a caller probe for ids.
* ``GET /entities/assets/{assetId}/rollups`` — who is in this asset, ranked. Deliberately
  does NOT 404 on an empty result: the caller already holds the asset id, tenant scoping
  is on the partition key, and "no faces were found in this video" is the common and
  correct answer for most of a library.

The ranking is the other thing pinned here. A "where does this person appear most" panel
and a "who is in this asset" panel are both orderings, and an unstable order makes a
list that reshuffles between reads for no reason a user can see.

"""

import json
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401 — triggers route registration
import pytest


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("RESOURCE_PREFIX", "mlake")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "entities")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "entities")
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("FACES_ENABLED", "true")


def _event(method: str, path: str, *, query: dict | None = None) -> dict:
    return {
        "httpMethod": method,
        "path": path,
        "headers": {"Content-Type": "application/json"},
        "pathParameters": None,
        "queryStringParameters": query or {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "tenant-1", "sub": "user-1"}},
            "requestId": "test-req-id",
        },
        "body": None,
        "isBase64Encoded": False,
    }


def _call(event):
    from api.handler import handler

    response = handler(event, MagicMock())
    raw = json.loads(response["body"]) if response.get("body") else {}
    body = raw.get("data", raw) if isinstance(raw, dict) else raw
    return response["statusCode"], body


def _entity(entity_id="e-1", **overrides) -> dict:
    item = {
        "PK": f"TENANT#tenant-1#ENTITY#{entity_id}",
        "SK": "CORE",
        "tenant_id": "tenant-1",
        "entity_id": entity_id,
        "entity_type_id": "person",
        "name": "Jane Doe",
        "status": "active",
        "identity_kind": "human_person",
        "lifecycle_state": "active",
        "verification_state": "human_confirmed",
    }
    item.update(overrides)
    return item


def _aggregate(dimension_type="asset", dimension_id="asset-1", **overrides) -> dict:
    row = {
        "entity_id": "e-1",
        "dimension_type": dimension_type,
        "dimension_id": dimension_id,
        "appearance_count": 4,
        "total_screen_time_ms": 42_000,
        "asset_count": 1,
        "first_seen_at": "2026-01-01T00:00:00+00:00",
        "last_seen_at": "2026-01-02T00:00:00+00:00",
        "contributions_hash": "abc123",
        "updated_at": "2026-01-02T00:00:01+00:00",
    }
    row.update(overrides)
    return row


def _asset_rollup(entity_id="e-1", **overrides) -> dict:
    row = {
        "asset_id": "asset-1",
        "entity_id": entity_id,
        "appearance_count": 4,
        "screen_time_ms": 42_000,
        "first_seen_at": "2026-01-01T00:00:00+00:00",
        "last_seen_at": "2026-01-02T00:00:00+00:00",
    }
    row.update(overrides)
    return row


class TestEntityRollups:
    def test_the_tenant_total_and_the_per_asset_rows_come_back_together(self):
        """One call, because both are folds of the same ledger and cannot disagree.
        Two calls would ask the client to reconcile numbers that are already consistent."""
        with (
            patch("routes.rollups._entities.get", return_value=_entity()),
            patch(
                "routes.rollups._identity.list_aggregates",
                return_value=[
                    _aggregate("asset", "asset-1"),
                    _aggregate("tenant", "tenant-1", total_screen_time_ms=90_000, asset_count=2),
                    _aggregate("asset", "asset-2", total_screen_time_ms=48_000),
                ],
            ),
        ):
            status, body = _call(_event("GET", "/entities/e-1/rollups"))

        assert status == 200
        assert body["entityId"] == "e-1"
        assert body["tenant"]["totalScreenTimeMs"] == 90_000
        assert body["tenant"]["assetCount"] == 2
        assert [row["dimensionId"] for row in body["assets"]] == ["asset-2", "asset-1"]

    def test_assets_are_ranked_by_screen_time_descending(self):
        with (
            patch("routes.rollups._entities.get", return_value=_entity()),
            patch(
                "routes.rollups._identity.list_aggregates",
                return_value=[
                    _aggregate("asset", "a-low", total_screen_time_ms=1_000),
                    _aggregate("asset", "a-high", total_screen_time_ms=99_000),
                    _aggregate("asset", "a-mid", total_screen_time_ms=50_000),
                ],
            ),
        ):
            _, body = _call(_event("GET", "/entities/e-1/rollups"))

        assert [row["dimensionId"] for row in body["assets"]] == ["a-high", "a-mid", "a-low"]

    def test_ties_break_on_the_dimension_id_so_the_order_is_stable(self):
        """DynamoDB's own order is not a contract. A panel that reshuffled between reads
        for no visible reason reads as a bug in the numbers."""
        with (
            patch("routes.rollups._entities.get", return_value=_entity()),
            patch(
                "routes.rollups._identity.list_aggregates",
                return_value=[
                    _aggregate("asset", "z-asset", total_screen_time_ms=5_000),
                    _aggregate("asset", "a-asset", total_screen_time_ms=5_000),
                ],
            ),
        ):
            _, body = _call(_event("GET", "/entities/e-1/rollups"))

        assert [row["dimensionId"] for row in body["assets"]] == ["a-asset", "z-asset"]

    def test_an_identity_that_has_never_appeared_returns_an_empty_set_not_a_404(self):
        """Anyone created by hand rather than by a face run is in this state, and it is
        not an error — it is "nobody has seen this person on screen yet".

        ``tenant`` is ABSENT rather than explicitly null: the response envelope drops
        nulls, which every other model in this service relies on too. A client reads it
        as ``undefined``, which is falsy the same way, so the panel renders the same
        empty state either way."""
        with (
            patch("routes.rollups._entities.get", return_value=_entity()),
            patch("routes.rollups._identity.list_aggregates", return_value=[]),
        ):
            status, body = _call(_event("GET", "/entities/e-1/rollups"))

        assert status == 200
        assert body.get("tenant") is None
        assert body["assets"] == []

    def test_an_unknown_entity_is_a_404(self):
        """Not an empty rollup set: "no appearances" and "not yours" are different
        answers, and returning 200 for both would let a caller enumerate ids by
        observing which ones come back."""
        with patch("routes.rollups._entities.get", return_value=None):
            status, _ = _call(_event("GET", "/entities/missing/rollups"))

        assert status == 404

    def test_the_entity_read_is_tenant_scoped(self):
        with (
            patch("routes.rollups._entities.get", return_value=_entity()) as get_entity,
            patch("routes.rollups._identity.list_aggregates", return_value=[]) as aggregates,
        ):
            _call(_event("GET", "/entities/e-1/rollups"))

        assert get_entity.call_args[0][0] == "tenant-1"
        assert aggregates.call_args[0][0] == "tenant-1"

    def test_the_contributions_hash_is_surfaced(self):
        """The honest answer to "is this number current": it fingerprints the ledger rows
        the aggregate was folded from, so a client comparing two reads can tell a re-fold
        from a no-op."""
        with (
            patch("routes.rollups._entities.get", return_value=_entity()),
            patch(
                "routes.rollups._identity.list_aggregates",
                return_value=[_aggregate("tenant", "tenant-1", contributions_hash="deadbeef")],
            ),
        ):
            _, body = _call(_event("GET", "/entities/e-1/rollups"))

        assert body["tenant"]["contributionsHash"] == "deadbeef"

    def test_an_unknown_dimension_type_is_neither_the_total_nor_an_asset(self):
        """A dimension the API does not know about is not silently promoted into the
        tenant total — a future dimension must be added deliberately, not inherited."""
        with (
            patch("routes.rollups._entities.get", return_value=_entity()),
            patch(
                "routes.rollups._identity.list_aggregates",
                return_value=[_aggregate("galaxy", "everything")],
            ),
        ):
            _, body = _call(_event("GET", "/entities/e-1/rollups"))

        assert body.get("tenant") is None
        assert body["assets"] == []


class TestAssetPeople:
    def test_people_come_back_with_their_names_resolved(self):
        """The rollup row carries an id; a panel has to render a person. Storing the name
        on the rollup would go stale on every rename, which is the denormalisation a
        canonical identity id exists to avoid."""
        with (
            patch(
                "routes.rollups._identity.list_asset_rollups",
                return_value=[_asset_rollup("e-1")],
            ),
            patch("routes.rollups._entities.get", return_value=_entity("e-1", name="Jane Doe")),
        ):
            status, body = _call(_event("GET", "/entities/assets/asset-1/rollups"))

        assert status == 200
        assert body["assetId"] == "asset-1"
        assert body["items"][0]["name"] == "Jane Doe"
        assert body["items"][0]["identityKind"] == "human_person"
        assert body["items"][0]["verificationState"] == "human_confirmed"
        assert body["items"][0]["screenTimeMs"] == 42_000

    def test_an_asset_with_nobody_in_it_is_an_empty_list_not_a_404(self):
        """Most of a library is in this state. A 404 would make the common case look like
        a failure, and a panel would have to treat an error as data."""
        with patch("routes.rollups._identity.list_asset_rollups", return_value=[]):
            status, body = _call(_event("GET", "/entities/assets/asset-1/rollups"))

        assert status == 200
        assert body["items"] == []

    def test_a_person_whose_entity_is_gone_is_kept_without_a_name(self):
        """A missing person in a total is worse than a nameless one — the screen time was
        really spent, and dropping the row would make the numbers not add up."""
        with (
            patch(
                "routes.rollups._identity.list_asset_rollups",
                return_value=[_asset_rollup("e-gone")],
            ),
            patch("routes.rollups._entities.get", return_value=None),
        ):
            status, body = _call(_event("GET", "/entities/assets/asset-1/rollups"))

        assert status == 200
        assert len(body["items"]) == 1
        assert body["items"][0]["entityId"] == "e-gone"
        assert body["items"][0]["name"] == ""

    def test_the_repository_ranking_is_preserved(self):
        """``list_asset_rollups`` already sorts by screen time descending; the route must
        not reorder it, or the two rankings would disagree."""
        with (
            patch(
                "routes.rollups._identity.list_asset_rollups",
                return_value=[
                    _asset_rollup("e-top", screen_time_ms=90_000),
                    _asset_rollup("e-mid", screen_time_ms=50_000),
                    _asset_rollup("e-low", screen_time_ms=1_000),
                ],
            ),
            patch("routes.rollups._entities.get", side_effect=lambda _t, eid: _entity(eid)),
        ):
            _, body = _call(_event("GET", "/entities/assets/asset-1/rollups"))

        assert [row["entityId"] for row in body["items"]] == ["e-top", "e-mid", "e-low"]

    def test_the_result_is_capped(self):
        """A pathological asset must not make one request unbounded. A feature film's cast
        is nowhere near the cap, so this never truncates a real answer."""
        from routes.rollups import MAX_PEOPLE_PER_ASSET

        rows = [
            _asset_rollup(f"e-{index}", screen_time_ms=index)
            for index in range(MAX_PEOPLE_PER_ASSET + 25)
        ]
        with (
            patch("routes.rollups._identity.list_asset_rollups", return_value=rows),
            patch("routes.rollups._entities.get", side_effect=lambda _t, eid: _entity(eid)),
        ):
            _, body = _call(_event("GET", "/entities/assets/asset-1/rollups"))

        assert len(body["items"]) == MAX_PEOPLE_PER_ASSET

    def test_the_lookup_is_tenant_scoped(self):
        with patch("routes.rollups._identity.list_asset_rollups", return_value=[]) as list_rollups:
            _call(_event("GET", "/entities/assets/asset-1/rollups"))

        assert list_rollups.call_args[0][0] == "tenant-1"

    def test_the_four_segment_route_does_not_collide_with_the_relationship_read(self):
        """``/entities/assets/<id>`` is the three-segment relationship read and is
        registered first. A four-segment sibling is safe, but only if Powertools actually
        matches it — so this asserts the rollup handler ran rather than the other one."""
        with (
            patch(
                "routes.rollups._identity.list_asset_rollups",
                return_value=[_asset_rollup("e-1")],
            ),
            patch("routes.rollups._entities.get", return_value=_entity()),
        ):
            status, body = _call(_event("GET", "/entities/assets/asset-1/rollups"))

        assert status == 200
        # The relationship read returns a different envelope entirely.
        assert "assetId" in body and "items" in body


class TestTheDimensionNamesMatchTheWorkerThatWritesThem:
    def test_the_api_and_the_rollup_worker_agree(self):
        """The names are mirrored because the API cannot import from ``workers/`` — a
        separate deployment unit. A rename on either side would make every rollup read
        return an empty set with no error, so the parity is a test rather than a hope."""
        from routes.rollups import DIMENSION_ASSET, DIMENSION_TENANT
        from workers.rollup.logic import DIMENSION_ASSET as WORKER_ASSET
        from workers.rollup.logic import DIMENSION_TENANT as WORKER_TENANT

        assert DIMENSION_ASSET == WORKER_ASSET
        assert DIMENSION_TENANT == WORKER_TENANT
