"""``POST /entities/faces/resolve`` — keep-distinct and removed faces (person-faces D-4, D-5).

D-4: ``_live_match`` skipped every candidate that had ANY live match exclusion, so a person
with a keep-distinct decision against anyone was never reused and the run minted a
duplicate of them. A candidate is now constrained only when an exclusion pairs it with an
identity another cluster of the same run resolved to (``coResolvedEntityIds``).

D-5: ``_live_match`` never filtered the search through the face pointers, so a face a
reviewer removed (its vector still in the collection until the sweeper deletes it) could be
reused. It now applies the same ``registered_faces`` filter as ``identify``.

The harness (moto table, real repositories, in-memory Rekognition) is the one
``test_face_mint_routes.py`` builds.
"""

from __future__ import annotations

import pytest

from tests._support.activity import make_test_ctx
from tests._support.entity_tables import seed_core
from tests.entities.api.routes.test_face_mint_routes import (  # noqa: F401 — fixtures
    TENANT,
    _body,
    _call,
    _env,
    _faces_persistent,
    world,
)


def _exclude(world, a: str, b: str) -> None:  # noqa: F811 — the imported fixture
    world["identity"].put_match_exclusion(
        TENANT,
        entity_a=a,
        entity_b=b,
        scope="global",
        expires_at="2099-01-01T00:00:00+00:00",
        decided_by={"principal": "u-1"},
        ctx=make_test_ctx(),
    )


class TestKeepDistinctIsPairwise:
    def test_an_exclusion_against_someone_not_in_the_run_does_not_block_reuse(self, world):  # noqa: F811 — the imported fixture
        _, first = _call(_body("ivy", "run-a"))
        seed_core("test-entities-table", TENANT, "entity-elsewhere")
        _exclude(world, first["entityId"], "entity-elsewhere")

        _, data = _call(_body("ivy", "run-b"))

        assert data["action"] == "reused"
        assert data["entityId"] == first["entityId"]

    def test_an_exclusion_against_a_co_resolved_identity_blocks_reuse(self, world):  # noqa: F811 — the imported fixture
        _, first = _call(_body("jack", "run-a"))
        seed_core("test-entities-table", TENANT, "entity-in-run")
        _exclude(world, "entity-in-run", first["entityId"])

        _, data = _call(_body("jack", "run-b", coResolvedEntityIds=["entity-in-run"]))

        assert data["action"] == "minted"
        assert data["entityId"] != first["entityId"]

    def test_a_co_resolved_identity_with_no_exclusion_changes_nothing(self, world):  # noqa: F811 — the imported fixture
        _, first = _call(_body("kim", "run-a"))
        _, data = _call(_body("kim", "run-b", coResolvedEntityIds=["entity-unrelated"]))

        assert data["action"] == "reused"
        assert data["entityId"] == first["entityId"]

    def test_co_resolved_ids_are_validated(self, world):  # noqa: F811 — the imported fixture
        status, _ = _call(_body("lee", "run-a", coResolvedEntityIds=["bad#id"]))
        assert status == 400
        status, _ = _call(_body("lee", "run-a", coResolvedEntityIds=["e"] * 201))
        assert status == 400


class TestRemovedFacesAreNotReused:
    def test_a_deactivated_face_is_not_a_match(self, world):  # noqa: F811 — the imported fixture
        _, first = _call(_body("mia", "run-a"))
        assert first["faceAttached"] is True
        assert world["identity"].deactivate_face(
            TENANT, first["entityId"], first["faceId"], ctx=make_test_ctx()
        )

        _, data = _call(_body("mia", "run-b"))

        # The vector is still in the (fake) collection, as it is until the sweeper runs;
        # without the pointer filter it would have been reused.
        assert data["action"] == "minted"
        assert data["entityId"] != first["entityId"]


@pytest.fixture(autouse=True)
def _governed_entity_types(monkeypatch):
    """Every entity type these tests mint is governed by a block with a usable major."""
    from tests.entities.domain.metadata_fakes import BindingResolver

    monkeypatch.setattr("routes.create_entity._write_mode_resolver", BindingResolver())
