"""Route-level tests for ``POST /entities/identify`` (person-evidence-bindings F3).

The route identifies and never names, so the tests are about honest answers:

* candidates come back RANKED with their similarity — policy belongs to the caller;
* a merged holder resolves to the SURVIVOR (the canonical-id promise), with the
  face's own similarity unchanged;
* "nobody is enrolled" and "no match" are kept apart (`collectionExists`);
* a probe with no face is a 422, not an empty list — "no candidates" and "no face
  in your image" must not be conflatable;
* ``voice`` is refused by name and ``celebrity`` is redirected to the exact-pointer
  lookup, because a similarity search over an exact key is a slower way to be
  less sure;
* the route never provisions a collection — a question must not have side effects.

"""

import json
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401 — triggers route registration
import pytest
from infra.rekognition import NoFaceInCropError

COLLECTION_ID = "mlake-dev-t-tenant-1-a1a1a1a1"


@pytest.fixture(autouse=True)
def _faces_persistent(monkeypatch):
    """person-faces these tests run with the tenant face switch at `persistent`.

    The switch itself and every refusal it causes are covered by
    ``test_face_routes_mode_gate.py``.
    """
    monkeypatch.setattr("routes.face_settings.effective_mode_for", lambda _tenant: "persistent")


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("RESOURCE_PREFIX", "mlake")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "entities")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "entities")
    monkeypatch.setenv("ENTITIES_DATA_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("ENTITIES_CONTROL_TABLE_NAME", "test-entities-table")
    monkeypatch.setenv("DERIVED_BUCKET", "mlake-dev-derived")
    monkeypatch.setenv("FACES_ENABLED", "true")


def _event(body: dict | None = None) -> dict:
    return {
        "httpMethod": "POST",
        "path": "/entities/identify",
        "headers": {"Content-Type": "application/json"},
        "pathParameters": None,
        "queryStringParameters": {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "tenant-1", "sub": "user-1"}},
            "requestId": "test-req-id",
        },
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
    }


def _call(event):
    from api.handler import handler

    response = handler(event, MagicMock())
    raw = json.loads(response["body"]) if response.get("body") else {}
    body = raw.get("data", raw) if isinstance(raw, dict) else raw
    return response["statusCode"], body


def _body(**overrides) -> dict:
    body = {"modality": "face", "probeKey": "tenants/tenant-1/probe.jpg"}
    body.update(overrides)
    return body


def _entity(entity_id, name="Jane Doe", **overrides) -> dict:
    item = {
        "entity_id": entity_id,
        "name": name,
        "lifecycle_state": "active",
    }
    item.update(overrides)
    return item


DEFAULT_ID = "mlake-dev-t-tenant-1-a1a1a1a1"
CUSTOM_ID = f"{DEFAULT_ID}-archive"


def _active_index(collection_id=DEFAULT_ID, **overrides) -> dict:
    row = {
        "collection_id": collection_id,
        "status": "active",
        "searchable": True,
        "is_default": collection_id == DEFAULT_ID,
        "face_model_version": "7.0",
    }
    row.update(overrides)
    return row


class TestIdentifyAcrossIndexes:
    """Identify searches EVERY active, searchable index."""

    @patch("routes.identify._rekognition")
    @patch("routes.identify._identity")
    @patch("routes.identify._entities")
    @patch("routes.identify.get_current_context")
    def test_searches_every_searchable_index_and_merges_by_entity(
        self, mock_ctx, mock_entities, mock_identity, mock_rek
    ):
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_identity.registered_faces.side_effect = lambda _t, pairs: set(pairs)
        mock_identity.list_collections.return_value = [
            _active_index(),
            _active_index(CUSTOM_ID),
            _active_index(f"{DEFAULT_ID}-cold", searchable=False),
            _active_index(f"{DEFAULT_ID}-new", status="provisioning"),
        ]

        def search(collection_id, **_):
            if collection_id == DEFAULT_ID:
                return [
                    {
                        "entity_id": "e-1",
                        "face_id": "f-1",
                        "similarity": 88.0,
                        "collection_id": collection_id,
                    },
                ]
            return [
                {
                    "entity_id": "e-1",
                    "face_id": "f-9",
                    "similarity": 95.0,
                    "collection_id": collection_id,
                },
                {
                    "entity_id": "e-2",
                    "face_id": "f-2",
                    "similarity": 81.0,
                    "collection_id": collection_id,
                },
            ]

        mock_rek.search_face.side_effect = search
        mock_entities.get.side_effect = lambda _t, eid: _entity(eid)

        status, body = _call(_event(_body()))

        assert status == 200
        searched = {c.args[0] for c in mock_rek.search_face.call_args_list}
        assert searched == {DEFAULT_ID, CUSTOM_ID}  # not the cold one, not the provisioning one
        assert set(body["searchedCollections"]) == {DEFAULT_ID, CUSTOM_ID}
        # e-1 appears in both; the BEST similarity wins and it appears once.
        assert [
            (c["entityId"], c["similarity"], c["collectionId"]) for c in body["candidates"]
        ] == [
            ("e-1", 95.0, CUSTOM_ID),
            ("e-2", 81.0, CUSTOM_ID),
        ]

    @patch("routes.identify._rekognition")
    @patch("routes.identify._identity")
    @patch("routes.identify._entities")
    @patch("routes.identify.get_current_context")
    def test_merge_chains_are_resolved_once_per_survivor(
        self, mock_ctx, mock_entities, mock_identity, mock_rek
    ):
        """Two raw ids collapsing onto one survivor yield ONE candidate, and the
        entity table is read once per distinct id — not once per raw match."""
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_identity.registered_faces.side_effect = lambda _t, pairs: set(pairs)
        mock_identity.list_collections.return_value = [_active_index(), _active_index(CUSTOM_ID)]
        mock_rek.search_face.side_effect = lambda cid, **_: [
            {"entity_id": "e-old", "face_id": "f-1", "similarity": 90.0, "collection_id": cid},
            {"entity_id": "e-new", "face_id": "f-2", "similarity": 85.0, "collection_id": cid},
        ]
        rows = {
            "e-old": _entity("e-old", lifecycle_state="merged", merged_into="e-new"),
            "e-new": _entity("e-new", name="Survivor"),
        }
        mock_entities.get.side_effect = lambda _t, eid: rows.get(eid)

        status, body = _call(_event(_body()))

        assert status == 200
        assert [c["entityId"] for c in body["candidates"]] == ["e-new"]
        assert body["candidates"][0]["similarity"] == 90.0
        # e-old (1 get + 1 hop) + e-new (1 get) = 3, regardless of 4 raw matches.
        assert mock_entities.get.call_count == 3

    @patch("routes.identify._rekognition")
    @patch("routes.identify._identity")
    @patch("routes.identify._entities")
    @patch("routes.identify.get_current_context")
    def test_only_non_searchable_indexes_means_nobody_is_enrolled(
        self, mock_ctx, mock_entities, mock_identity, mock_rek
    ):
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_identity.registered_faces.side_effect = lambda _t, pairs: set(pairs)
        mock_identity.list_collections.return_value = [_active_index(searchable=False)]
        status, body = _call(_event(_body()))
        assert status == 200
        assert body["collectionExists"] is False
        mock_rek.search_face.assert_not_called()


class TestIdentifyFace:
    @patch("routes.identify._rekognition")
    @patch("routes.identify._identity")
    @patch("routes.identify._entities")
    @patch("routes.identify.get_current_context")
    def test_ranks_candidates_with_their_similarity(
        self, mock_ctx, mock_entities, mock_identity, mock_rek
    ):
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_identity.registered_faces.side_effect = lambda _t, pairs: set(pairs)
        mock_identity.list_collections.return_value = [_active_index()]
        mock_rek.search_face.return_value = [
            {"entity_id": "e-1", "face_id": "f-1", "similarity": 99.1},
            {"entity_id": "e-2", "face_id": "f-2", "similarity": 84.0},
        ]
        mock_entities.get.side_effect = lambda _t, eid: _entity(eid, name=f"Person {eid}")

        status, body = _call(_event(_body()))

        assert status == 200
        assert body["collectionExists"] is True
        assert [(c["entityId"], c["similarity"]) for c in body["candidates"]] == [
            ("e-1", 99.1),
            ("e-2", 84.0),
        ]
        # The search was scoped by the caller's request, not route-invented values.
        kwargs = mock_rek.search_face.call_args.kwargs
        assert kwargs["bucket"] == "mlake-dev-derived"
        assert kwargs["key"] == "tenants/tenant-1/probe.jpg"

    @patch("routes.identify._rekognition")
    @patch("routes.identify._identity")
    @patch("routes.identify._entities")
    @patch("routes.identify.get_current_context")
    def test_a_merged_holder_resolves_to_the_survivor(
        self, mock_ctx, mock_entities, mock_identity, mock_rek
    ):
        """A face indexed under an identity later merged away still matches; the
        canonical-id promise says the answer is the survivor, not an identity
        default browse excludes."""
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_identity.registered_faces.side_effect = lambda _t, pairs: set(pairs)
        mock_identity.list_collections.return_value = [_active_index()]
        mock_rek.search_face.return_value = [
            {"entity_id": "e-old", "face_id": "f-1", "similarity": 97.0}
        ]
        rows = {
            "e-old": _entity("e-old", lifecycle_state="merged", merged_into="e-new"),
            "e-new": _entity("e-new", name="Jane Doe (canonical)"),
        }
        mock_entities.get.side_effect = lambda _t, eid: rows.get(eid)

        status, body = _call(_event(_body()))

        assert status == 200
        candidate = body["candidates"][0]
        assert candidate["entityId"] == "e-new"
        assert candidate["name"] == "Jane Doe (canonical)"
        # The similarity is the FACE's; the merge does not change how alike it is.
        assert candidate["similarity"] == 97.0

    @patch("routes.identify._rekognition")
    @patch("routes.identify._identity")
    @patch("routes.identify._entities")
    @patch("routes.identify.get_current_context")
    def test_nobody_enrolled_is_distinguishable_from_no_match(
        self, mock_ctx, mock_entities, mock_identity, mock_rek
    ):
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_identity.registered_faces.side_effect = lambda _t, pairs: set(pairs)
        mock_identity.list_collections.return_value = []

        status, body = _call(_event(_body()))

        assert status == 200
        assert body["candidates"] == []
        assert body["collectionExists"] is False
        # And no search, and above all NO provisioning happened for a question.
        mock_rek.search_face.assert_not_called()
        mock_rek.create_collection.assert_not_called()

    @patch("routes.identify._rekognition")
    @patch("routes.identify._identity")
    @patch("routes.identify._entities")
    @patch("routes.identify.get_current_context")
    def test_a_probe_with_no_face_is_a_422_not_an_empty_list(
        self, mock_ctx, mock_entities, mock_identity, mock_rek
    ):
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_identity.registered_faces.side_effect = lambda _t, pairs: set(pairs)
        mock_identity.list_collections.return_value = [_active_index()]
        mock_rek.search_face.side_effect = NoFaceInCropError("no face in the probe")

        status, body = _call(_event(_body()))

        assert status == 422
        assert "no face" in json.dumps(body)


class TestASingleFaceProbe:
    """``singleFaceProbe`` is what an unattended caller sends. Without it the search acts
    on the LARGEST face, which in an ambiguous crop may be the bystander — and an accepted
    match then resolves the cluster to the wrong identity."""

    @patch("routes.identify._rekognition")
    @patch("routes.identify._identity")
    @patch("routes.identify._entities")
    @patch("routes.identify.get_current_context")
    def test_an_ambiguous_probe_is_refused_before_any_search(
        self, mock_ctx, mock_entities, mock_identity, mock_rek
    ):
        from infra.rekognition import TooManyFacesInCropError

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_identity.registered_faces.side_effect = lambda _t, pairs: set(pairs)
        mock_identity.list_collections.return_value = [_active_index()]
        mock_rek.check_crop.side_effect = TooManyFacesInCropError("a second face")

        status, body = _call(_event(_body(singleFaceProbe=True)))

        assert status == 422
        assert "FACE_CROP_UNUSABLE" in json.dumps(body)
        mock_rek.search_face.assert_not_called()

    @patch("routes.identify._rekognition")
    @patch("routes.identify._identity")
    @patch("routes.identify._entities")
    @patch("routes.identify.get_current_context")
    def test_a_clean_probe_is_searched_as_before(
        self, mock_ctx, mock_entities, mock_identity, mock_rek
    ):
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_identity.registered_faces.side_effect = lambda _t, pairs: set(pairs)
        mock_identity.list_collections.return_value = [_active_index()]
        mock_rek.search_face.return_value = []

        status, _body_ = _call(_event(_body(singleFaceProbe=True)))

        assert status == 200
        mock_rek.check_crop.assert_called_once_with(
            bucket="mlake-dev-derived", key="tenants/tenant-1/probe.jpg"
        )
        mock_rek.search_face.assert_called_once()

    @patch("routes.identify._rekognition")
    @patch("routes.identify._identity")
    @patch("routes.identify._entities")
    @patch("routes.identify.get_current_context")
    def test_without_the_flag_a_person_may_still_ask_about_a_group_photo(
        self, mock_ctx, mock_entities, mock_identity, mock_rek
    ):
        """Opt-in: "who is the main person here" stays a fair question for a person."""
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        mock_identity.registered_faces.side_effect = lambda _t, pairs: set(pairs)
        mock_identity.list_collections.return_value = [_active_index()]
        mock_rek.search_face.return_value = []

        status, _body_ = _call(_event(_body()))

        assert status == 200
        mock_rek.check_crop.assert_not_called()


class TestIdentifyRefusals:
    @patch("routes.identify.get_current_context")
    def test_faces_disabled_is_a_404(self, mock_ctx, monkeypatch):
        monkeypatch.delenv("FACES_ENABLED", raising=False)
        status, _ = _call(_event(_body()))
        assert status == 404

    @patch("routes.identify._identity")
    @patch("routes.identify.get_current_context")
    def test_voice_is_gated_by_name(self, mock_ctx, mock_identity):
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        status, body = _call(_event(_body(modality="voice")))
        assert status == 400
        assert "IDENTIFY_VOICE_GATED" in json.dumps(body)

    @patch("routes.identify._identity")
    @patch("routes.identify.get_current_context")
    def test_celebrity_is_redirected_to_the_exact_lookup(self, mock_ctx, mock_identity):
        """An exact key answered by similarity search is a slower way to be less
        sure — the refusal names the route that answers it properly."""
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        status, body = _call(_event(_body(modality="celebrity")))
        assert status == 400
        assert "by-evidence" in json.dumps(body)

    @patch("routes.identify._identity")
    @patch("routes.identify.get_current_context")
    def test_an_unknown_modality_is_refused(self, mock_ctx, mock_identity):
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        status, _ = _call(_event(_body(modality="gait")))
        assert status == 400

    @patch("routes.identify._identity")
    @patch("routes.identify.get_current_context")
    def test_a_missing_probe_key_is_refused(self, mock_ctx, mock_identity):
        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
        status, body = _call(_event({"modality": "face"}))
        assert status == 400
        assert "probeKey" in json.dumps(body)


class TestDeactivatedFacesDoNotMatch:
    @patch("routes.identify._rekognition")
    @patch("routes.identify._identity")
    @patch("routes.identify._entities")
    @patch("routes.identify.get_current_context")
    def test_a_vector_without_a_live_pointer_is_dropped(
        self, mock_ctx, mock_entities, mock_identity, mock_rek
    ):
        """Its face was deactivated; the vector waits for the sweeper but never matches."""
        from routes import identify

        mock_identity.registered_faces.return_value = {(DEFAULT_ID, "f-live")}
        matches = [
            {
                "entity_id": "e-gone",
                "face_id": "f-gone",
                "collection_id": DEFAULT_ID,
                "similarity": 99.0,
            },
            {
                "entity_id": "e-live",
                "face_id": "f-live",
                "collection_id": DEFAULT_ID,
                "similarity": 90.0,
            },
        ]
        with patch.object(identify, "_rank_and_resolve", return_value=[]) as rank:
            mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-1")
            mock_identity.list_collections.return_value = [_active_index()]
            with patch.object(identify, "_search_all", return_value=matches):
                status, _ = _call(_event(_body()))
        assert status == 200
        kept = rank.call_args.args[1]
        assert [m["face_id"] for m in kept] == ["f-live"]
