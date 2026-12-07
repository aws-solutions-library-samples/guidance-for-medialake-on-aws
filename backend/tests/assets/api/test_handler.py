"""Unit tests for the core four-axis asset API routes (handler smoke)."""

import json
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401
import pytest

from tests.assets.location_helpers import wire_loc


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ASSETS_TABLE_NAME", "test-assets-table")
    monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")
    monkeypatch.setenv("ENVIRONMENT", "dev")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "assets")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "assets")


def _event(method, path, body=None, query_params=None, path_params=None):
    return {
        "httpMethod": method,
        "path": path,
        "headers": {"Content-Type": "application/json"},
        "pathParameters": path_params or {},
        "queryStringParameters": query_params or {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "tenant-1", "sub": "user-123"}},
            "requestId": "test-req-id",
        },
        "body": json.dumps(body) if body else None,
        "isBase64Encoded": False,
    }


def _ctx():
    return MagicMock(
        tenant_id="tenant-1", user_id="user-123", correlation_id="req-1", is_admin=True
    )


_REGISTER_BODY = {
    "source": "connector",
    "storageLocation": wire_loc("s3://b/video.mp4"),
    "classification": {"mediaType": "video", "format": "mp4", "grouping": "standalone"},
    "checksum": {"algorithm": "CRC64NVME", "value": "h1"},
    "connectorId": "conn-1",
    "title": "Test Video",
}


class TestRegisterAsset:
    """POST /assets runs the registration decision rule."""

    @patch("api.routes.create_asset.publish_event")
    @patch("api.routes.create_asset._repository")
    @patch("api.routes.create_asset.get_current_context")
    def test_new_asset_returns_201(self, mock_ctx, mock_repo, mock_publish, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = _ctx()
        mock_repo.find_by_location.return_value = None  # unknown URI
        mock_repo.find_components_by_hash.return_value = []  # no dedup match

        response = handler(_event("POST", "/assets", body=_REGISTER_BODY), lambda_context)

        assert response["statusCode"] == 201
        data = json.loads(response["body"])["data"]
        assert data["decision"] == "new_asset"
        assert data["assetId"]
        assert data["representationId"]
        assert (
            mock_publish.call_count >= 2
        )  # AssetCreated + RepresentationRegistered (+ ComponentLocationAdded)

    @patch("api.routes.create_asset.publish_event")
    @patch("api.routes.create_asset._repository")
    @patch("api.routes.create_asset.get_current_context")
    def test_concurrent_mint_race_resolves_to_no_op(
        self, mock_ctx, mock_repo, mock_publish, lambda_context
    ):
        """A LOCPTR conflict during the mint re-reads the now-committed pointer and
        resolves the idempotent outcome (bounded single retry) — here an unchanged no_op."""
        from api.handler import handler
        from infra.repositories import LocptrConflict

        mock_ctx.return_value = _ctx()
        # 1st read (identity) misses -> NEW_ASSET; the mint loses the race; the re-read
        # after the conflict finds the row a concurrent writer just committed (same bytes).
        mock_repo.find_by_location.side_effect = [
            None,
            {
                "PK": "TENANT#tenant-1#ASSET#a1",
                "representation_id": "rep-1",
                "component_id": "comp-1",
                "location_id": "loc-1",
                "content_hash": "h1",
                "storage_class": "STANDARD",
            },
        ]
        mock_repo.find_components_by_hash.return_value = []
        mock_repo.mint_asset_atomic.side_effect = LocptrConflict("s3", "s3://b/video.mp4")

        response = handler(_event("POST", "/assets", body=_REGISTER_BODY), lambda_context)
        assert response["statusCode"] == 200
        assert json.loads(response["body"])["data"]["decision"] == "no_op"

    @patch("api.routes.create_asset._review_repository")
    @patch("api.routes.create_asset.publish_event")
    @patch("api.routes.create_asset._repository")
    @patch("api.routes.create_asset.get_current_context")
    def test_concurrent_content_race_resolves_to_dedup_not_second_asset(
        self, mock_ctx, mock_repo, mock_publish, mock_review, lambda_context
    ):
        """Two same-content, different-key mints racing in one connector — the loser
        gets a HASHCLAIM conflict, re-reads by-checksum, and resolves to a dedup outcome
        (default link_and_review). It must NEVER become a 2nd accidental independent asset."""
        from api.handler import handler
        from infra.repositories import HashclaimConflict

        mock_ctx.return_value = _ctx()
        mock_repo.find_by_location.return_value = None  # unknown uri -> NEW_ASSET at decision
        # GSI lag: no hash hit at decision (plain first-seen mint), committed hit on re-read.
        mock_repo.find_components_by_hash.side_effect = [
            [],
            [
                {
                    "PK": "TENANT#tenant-1#ASSET#a1",
                    "SK": "REP#rep-1#COMP#comp-1",
                    "content_hash": "h1",
                }
            ],
        ]
        # First mint loses the content claim; the dedup re-mint (claim_content=False) succeeds.
        mock_repo.mint_asset_atomic.side_effect = [HashclaimConflict("conn-1", "h1"), None]

        response = handler(_event("POST", "/assets", body=_REGISTER_BODY), lambda_context)
        assert response["statusCode"] in (200, 201)
        decision = json.loads(response["body"])["data"]["decision"]
        assert decision != "new_asset"  # no 2nd accidental independent asset
        assert decision == "duplicate_review"  # absent strategy -> link_and_review

    @patch("api.routes.create_asset.publish_event")
    @patch("api.routes.create_asset._repository")
    @patch("api.routes.create_asset.get_current_context")
    def test_link_auto_accept_intentional_duplicate_is_not_guard_blocked(
        self, mock_ctx, mock_repo, mock_publish, lambda_context
    ):
        """An intentional duplicate (hash hit + link_auto_accept) mints with
        claim_content=False so the within-connector content guard never blocks it."""
        from api.handler import handler

        mock_ctx.return_value = _ctx()
        mock_repo.find_by_location.return_value = None
        mock_repo.find_components_by_hash.return_value = [
            {"PK": "TENANT#tenant-1#ASSET#a1", "SK": "REP#rep-1#COMP#comp-1", "content_hash": "h1"}
        ]
        body = {**_REGISTER_BODY, "dedupStrategy": "link_auto_accept"}
        response = handler(_event("POST", "/assets", body=body), lambda_context)

        assert response["statusCode"] in (200, 201)
        assert json.loads(response["body"])["data"]["decision"] == "duplicate_linked"
        # the intentional-duplicate mint must be committed WITHOUT re-asserting the claim
        assert mock_repo.mint_asset_atomic.call_args.kwargs.get("claim_content") is False

    @patch("api.routes.create_asset.publish_event")
    @patch("api.routes.create_asset._repository")
    @patch("api.routes.create_asset.get_current_context")
    def test_dedup_links_to_deterministic_canonical_not_gsi_order(
        self, mock_ctx, mock_repo, mock_publish, lambda_context
    ):
        """With multiple cross-connector hits returned out of order, the link
        targets the lowest/oldest assetId (deterministic), never the first GSI row."""
        from api.handler import handler

        mock_ctx.return_value = _ctx()
        mock_repo.find_by_location.return_value = None
        # GSI returns newest first; canonical must still be the lowest assetId (a1).
        mock_repo.find_components_by_hash.return_value = [
            {
                "PK": "TENANT#tenant-1#ASSET#a9",
                "SK": "REP#r9#COMP#c9",
                "connector_id": "conn-X",
                "content_hash": "h1",
            },
            {
                "PK": "TENANT#tenant-1#ASSET#a1",
                "SK": "REP#r1#COMP#c1",
                "connector_id": "conn-Y",
                "content_hash": "h1",
            },
        ]
        body = {**_REGISTER_BODY, "connectorId": "conn-NEW", "dedupStrategy": "link_auto_accept"}
        response = handler(_event("POST", "/assets", body=body), lambda_context)

        data = json.loads(response["body"])["data"]
        assert data["decision"] == "duplicate_linked"
        assert data["linkedTo"] == "a1"  # deterministic canonical, not the first GSI hit (a9)
        assert data["scope"] == "cross_connector"

    # ---- Two-scope dedupConfig + cross-connector merge guardrail ----

    def _dedup_setup(self, mock_repo, hit_connector_id):
        """Common wiring: unknown uri (NEW_ASSET) + one by-checksum hit in `hit_connector_id`."""
        mock_repo.find_by_location.return_value = None
        mock_repo.find_components_by_hash.return_value = [
            {
                "PK": "TENANT#tenant-1#ASSET#a1",
                "SK": "REP#rep-1#COMP#comp-1",
                "connector_id": hit_connector_id,
                "content_hash": "h1",
            }
        ]

    @patch("api.routes.create_asset.publish_event")
    @patch("api.routes.create_asset._repository")
    @patch("api.routes.create_asset.get_current_context")
    def test_same_connector_merge(self, mock_ctx, mock_repo, mock_publish, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = _ctx()
        self._dedup_setup(mock_repo, "conn-1")  # _REGISTER_BODY connectorId is conn-1
        body = {**_REGISTER_BODY, "dedupConfig": {"sameConnector": "merge"}}
        data = json.loads(handler(_event("POST", "/assets", body=body), lambda_context)["body"])[
            "data"
        ]
        assert data["decision"] == "duplicate_merged"
        assert data["scope"] == "same_connector"
        mock_repo.put_location.assert_called_once()

    @patch("api.routes.create_asset.publish_event")
    @patch("api.routes.create_asset._repository")
    @patch("api.routes.create_asset.get_current_context")
    def test_same_connector_independent_copy(
        self, mock_ctx, mock_repo, mock_publish, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = _ctx()
        self._dedup_setup(mock_repo, "conn-1")
        body = {**_REGISTER_BODY, "dedupConfig": {"sameConnector": "independent_copy"}}
        data = json.loads(handler(_event("POST", "/assets", body=body), lambda_context)["body"])[
            "data"
        ]
        assert data["decision"] == "independent"
        # standalone: no DUPLICATE_OF relationship written, and content not re-claimed
        mock_repo.put_relationship.assert_not_called()
        assert mock_repo.mint_asset_atomic.call_args.kwargs.get("claim_content") is False

    @patch("api.routes.create_asset.publish_event")
    @patch("api.routes.create_asset._repository")
    @patch("api.routes.create_asset.get_current_context")
    def test_same_connector_prevent(self, mock_ctx, mock_repo, mock_publish, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = _ctx()
        self._dedup_setup(mock_repo, "conn-1")
        body = {**_REGISTER_BODY, "dedupConfig": {"sameConnector": "prevent"}}
        data = json.loads(handler(_event("POST", "/assets", body=body), lambda_context)["body"])[
            "data"
        ]
        assert data["decision"] == "duplicate_prevented"
        mock_repo.mint_asset_atomic.assert_not_called()  # skipped ingest

    @patch("api.routes.create_asset._review_repository")
    @patch("api.routes.create_asset.publish_event")
    @patch("api.routes.create_asset._repository")
    @patch("api.routes.create_asset.get_current_context")
    def test_cross_connector_merge_is_downgraded_to_review(
        self, mock_ctx, mock_repo, mock_publish, mock_review, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = _ctx()
        self._dedup_setup(mock_repo, "conn-OTHER")  # cross-connector hit
        body = {**_REGISTER_BODY, "dedupConfig": {"crossConnector": "merge"}}
        data = json.loads(handler(_event("POST", "/assets", body=body), lambda_context)["body"])[
            "data"
        ]
        # cross-connector merge is NEVER honored — downgraded to link_and_review
        assert data["decision"] == "duplicate_review"
        assert data["scope"] == "cross_connector"
        mock_repo.put_location.assert_not_called()  # not merged

    @patch("api.routes.create_asset.publish_event")
    @patch("api.routes.create_asset._repository")
    @patch("api.routes.create_asset.get_current_context")
    def test_two_scope_config_selects_per_scope(
        self, mock_ctx, mock_repo, mock_publish, lambda_context
    ):
        """sameConnector=prevent vs crossConnector=link_auto_accept — a same-connector hit
        uses the sameConnector value (prevent)."""
        from api.handler import handler

        mock_ctx.return_value = _ctx()
        self._dedup_setup(mock_repo, "conn-1")  # same-connector hit
        body = {
            **_REGISTER_BODY,
            "dedupConfig": {"sameConnector": "prevent", "crossConnector": "link_auto_accept"},
        }
        data = json.loads(handler(_event("POST", "/assets", body=body), lambda_context)["body"])[
            "data"
        ]
        assert data["decision"] == "duplicate_prevented"  # sameConnector value applied

    # ---- Quarantine link_and_review candidates ----

    @patch("api.routes.create_asset._review_repository")
    @patch("api.routes.create_asset.publish_event")
    @patch("api.routes.create_asset._repository")
    @patch("api.routes.create_asset.get_current_context")
    def test_link_and_review_quarantines_without_minting(
        self, mock_ctx, mock_repo, mock_publish, mock_review, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = _ctx()
        self._dedup_setup(mock_repo, "conn-1")
        body = {**_REGISTER_BODY, "dedupConfig": {"sameConnector": "link_and_review"}}
        data = json.loads(handler(_event("POST", "/assets", body=body), lambda_context)["body"])[
            "data"
        ]
        assert data["decision"] == "duplicate_review"
        assert data["reviewCandidateId"]
        # NO Asset minted, NO DUPLICATE_OF; guard held + candidate written + event emitted
        mock_repo.mint_asset_atomic.assert_not_called()
        mock_repo.put_relationship.assert_not_called()
        mock_repo.quarantine_hold.assert_called_once()
        mock_review.put_candidate.assert_called_once()
        assert mock_publish.call_count >= 1  # DuplicateReviewRequired
        # AC #3: the candidate snapshots the effective dedup context
        candidate = mock_review.put_candidate.call_args.args[1]
        assert candidate["dedup_config_snapshot"]["same_connector"] == "link_and_review"
        assert candidate["status"] == "pending"

    @patch("api.routes.create_asset.publish_event")
    @patch("api.routes.create_asset._repository")
    @patch("api.routes.create_asset.get_current_context")
    def test_same_uri_reingest_during_pending_review_is_no_op(
        self, mock_ctx, mock_repo, mock_publish, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = _ctx()
        # find_by_location surfaces the pending-review pointer for this uri (AC #4).
        mock_repo.find_by_location.return_value = {"pending_review": True, "candidate_id": "drc-1"}
        data = json.loads(
            handler(_event("POST", "/assets", body=_REGISTER_BODY), lambda_context)["body"]
        )["data"]
        assert data["decision"] == "no_op"
        assert data["pendingReview"] is True
        mock_repo.mint_asset_atomic.assert_not_called()

    @patch("api.routes.create_asset._review_repository")
    @patch("api.routes.create_asset.publish_event")
    @patch("api.routes.create_asset._repository")
    @patch("api.routes.create_asset.get_current_context")
    def test_link_and_review_guard_conflict_is_no_op_no_second_candidate(
        self, mock_ctx, mock_repo, mock_publish, mock_review, lambda_context
    ):
        from api.handler import handler
        from infra.repositories import HashclaimConflict

        mock_ctx.return_value = _ctx()
        self._dedup_setup(mock_repo, "conn-1")
        # A candidate/asset already holds this content — the hold loses the race (AC #4).
        mock_repo.quarantine_hold.side_effect = HashclaimConflict("conn-1", "h1")
        body = {**_REGISTER_BODY, "dedupConfig": {"sameConnector": "link_and_review"}}
        data = json.loads(handler(_event("POST", "/assets", body=body), lambda_context)["body"])[
            "data"
        ]
        assert data["decision"] == "no_op"
        assert data["pendingReview"] is True
        mock_review.put_candidate.assert_not_called()  # no second candidate

    @patch("api.routes.create_asset.publish_event")
    @patch("api.routes.create_asset._repository")
    @patch("api.routes.create_asset.get_current_context")
    def test_known_uri_unchanged_hash_is_no_op(
        self, mock_ctx, mock_repo, mock_publish, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = _ctx()
        # Same URI already present with the same content hash -> TOUCHED (no new version).
        mock_repo.find_by_location.return_value = {
            "PK": "TENANT#tenant-1#ASSET#a1",
            "representation_id": "rep-1",
            "component_id": "comp-1",
            "content_hash": "h1",
        }
        mock_repo.find_components_by_hash.return_value = [
            {"PK": "TENANT#tenant-1#ASSET#a1", "SK": "REP#rep-1#COMP#comp-1", "content_hash": "h1"}
        ]

        response = handler(_event("POST", "/assets", body=_REGISTER_BODY), lambda_context)
        assert response["statusCode"] == 200
        assert json.loads(response["body"])["data"]["decision"] == "touched"

    @patch("api.routes.create_asset.publish_event")
    @patch("api.routes.create_asset._repository")
    @patch("api.routes.create_asset.get_current_context")
    def test_copy_object_class_change_reconciles_storage_class(
        self, mock_ctx, mock_repo, mock_publish, lambda_context
    ):
        """Known URI + unchanged bytes but a drifted storage class (e.g. copy-object
        --storage-class, which emits Object Created) reconciles the Location class and
        rolls up effective_storage_class — not a silent no-op."""
        from api.handler import handler

        mock_ctx.return_value = _ctx()
        # Same URI + same hash -> NO_OP branch; Location currently STANDARD.
        mock_repo.find_by_location.return_value = {
            "PK": "TENANT#tenant-1#ASSET#a1",
            "representation_id": "rep-1",
            "component_id": "comp-1",
            "location_id": "loc-1",
            "storage_class": "STANDARD",
            "content_hash": "h1",
        }
        mock_repo.find_components_by_hash.return_value = [
            {"PK": "TENANT#tenant-1#ASSET#a1", "SK": "REP#rep-1#COMP#comp-1", "content_hash": "h1"}
        ]
        # recompute_effective_storage rolls up from the (now GLACIER_IR) Location rows.
        mock_repo.list_locations.return_value = [
            {
                "representation_id": "rep-1",
                "storage_class": "GLACIER_IR",
                "storage_status": "available",
            }
        ]

        body = {
            **_REGISTER_BODY,
            "storageLocation": wire_loc("s3://b/video.mp4", storageClass="GLACIER_IR"),
        }
        response = handler(_event("POST", "/assets", body=body), lambda_context)

        assert response["statusCode"] == 200
        data = json.loads(response["body"])["data"]
        assert data["decision"] == "storage_class_reconciled"
        assert data["priorStorageClass"] == "STANDARD"
        assert data["storageClass"] == "GLACIER_IR"
        assert data["assetEffectiveStorageClass"] == "GLACIER_IR"
        # Location patched to the real class, and effective rollup persisted.
        mock_repo.update_location.assert_called_once()
        assert mock_repo.update_location.call_args.args[5]["storage_class"] == "GLACIER_IR"
        mock_repo.update_meta_core.assert_called_once()
        mock_publish.assert_called_once()  # EffectiveStorageClassChanged

    @patch("api.routes.create_asset.publish_event")
    @patch("api.routes.create_asset._repository")
    @patch("api.routes.create_asset.get_current_context")
    def test_known_uri_same_class_stays_no_op(
        self, mock_ctx, mock_repo, mock_publish, lambda_context
    ):
        """A re-ingest with the SAME storage class is still a plain no-op (no patch, no event)."""
        from api.handler import handler

        mock_ctx.return_value = _ctx()
        mock_repo.find_by_location.return_value = {
            "PK": "TENANT#tenant-1#ASSET#a1",
            "representation_id": "rep-1",
            "component_id": "comp-1",
            "location_id": "loc-1",
            "storage_class": "STANDARD",
            "content_hash": "h1",
        }
        mock_repo.find_components_by_hash.return_value = [
            {"PK": "TENANT#tenant-1#ASSET#a1", "SK": "REP#rep-1#COMP#comp-1", "content_hash": "h1"}
        ]
        # _REGISTER_BODY has no storageClass -> defaults STANDARD == prior -> no drift.
        response = handler(_event("POST", "/assets", body=_REGISTER_BODY), lambda_context)
        assert response["statusCode"] == 200
        assert json.loads(response["body"])["data"]["decision"] == "touched"
        mock_repo.update_location.assert_not_called()
        mock_publish.assert_not_called()

    @patch("api.routes.create_asset._repository")
    @patch("api.routes.create_asset.get_current_context")
    def test_missing_required_fields_returns_422(self, mock_ctx, mock_repo, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = _ctx()
        # No storageLocation / classification -> Pydantic validation error.
        response = handler(_event("POST", "/assets", body={"source": "connector"}), lambda_context)
        assert response["statusCode"] in (400, 422)


class TestGetAsset:
    """GET /assets/<asset_id> returns the assembled tree."""

    @patch("api.routes.get_asset._repository")
    @patch("api.routes.get_asset.get_current_context")
    def test_returns_tree_200(self, mock_ctx, mock_repo, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = _ctx()
        mock_repo.get_asset_tree.return_value = [
            {
                "entity_type": "asset_core",
                "asset_id": "ast-001",
                "title": "My Video",
                "asset_type": "video",
                "status": "active",
                "metadata": {"descriptive.base": {"tags": ["sunset"], "description": "Reel"}},
                "PK": "TENANT#tenant-1#ASSET#ast-001",
                "SK": "META#CORE",
            },
            {
                "entity_type": "representation",
                "representation_id": "rep-1",
                "purposes": ["source"],
                "structure": "single_file",
                "version": 1,
            },
            {
                "entity_type": "component",
                "representation_id": "rep-1",
                "component_id": "comp-1",
                "kind": "video",
            },
            {
                "entity_type": "location",
                "representation_id": "rep-1",
                "component_id": "comp-1",
                "location_id": "loc-1",
                "uri": "s3://b/video.mp4",
            },
        ]

        mock_repo.get_meta_alias.return_value = {"production": 3, "latest": 3}

        response = handler(
            _event("GET", "/assets/ast-001", path_params={"asset_id": "ast-001"}), lambda_context
        )

        assert response["statusCode"] == 200
        data = json.loads(response["body"])["data"]
        assert data["assetId"] == "ast-001"
        assert len(data["representations"]) == 1
        assert data["representations"][0]["components"][0]["locations"][0]["locationId"] == "loc-1"
        assert "PK" not in data
        # Plain GET shape unchanged — include blocks are absent, not null.
        assert "metadataSummary" not in data
        assert "versionCount" not in data["representations"][0]
        # descriptive.base and the version a base edit sends back.
        assert data["base"] == {"description": "Reel", "tags": ["sunset"], "version": 3}
        assert "tags" not in data and "description" not in data

    @patch("api.routes.get_asset._repository")
    @patch("api.routes.get_asset.get_current_context")
    def test_original_source_marker_on_exactly_the_connector_rep(
        self, mock_ctx, mock_repo, lambda_context
    ):
        """Connector-intake rep carries originalSource; siblings read null."""
        from api.handler import handler

        mock_ctx.return_value = _ctx()
        mock_repo.get_asset_tree.return_value = [
            {
                "entity_type": "asset_core",
                "asset_id": "ast-001",
                "title": "My Video",
                "connector_id": "conn-42",
                "PK": "TENANT#tenant-1#ASSET#ast-001",
                "SK": "META#CORE",
            },
            {
                "entity_type": "representation",
                "representation_id": "rep-src",
                "purposes": ["source/original", "proxy/viewing"],
                "structure": "single_file",
                "version": 1,
                "produced_by": {"kind": "connector_run"},
            },
            {
                "entity_type": "component",
                "representation_id": "rep-src",
                "component_id": "comp-1",
                "kind": "video",
            },
            {
                "entity_type": "location",
                "representation_id": "rep-src",
                "component_id": "comp-1",
                "location_id": "loc-1",
                "uri": "s3://customer/video.mxf",
                "provider": "s3",
                "connector_id": "conn-42",
            },
            {
                "entity_type": "representation",
                "representation_id": "rep-proxy",
                "purposes": ["proxy/viewing"],
                "structure": "single_file",
                "version": 1,
                "produced_by": {"kind": "node_run", "run_id": "run-1"},
            },
        ]

        response = handler(
            _event("GET", "/assets/ast-001", path_params={"asset_id": "ast-001"}), lambda_context
        )

        assert response["statusCode"] == 200
        reps = {
            r["representationId"]: r
            for r in json.loads(response["body"])["data"]["representations"]
        }
        assert reps["rep-src"]["originalSource"] == {
            "provider": "s3",
            "connectorId": "conn-42",
            "classifiedAs": "proxy/viewing",
        }
        assert reps["rep-proxy"]["originalSource"] is None

    @staticmethod
    def _two_rep_tree_rows() -> list[dict]:
        return [
            {
                "entity_type": "asset_core",
                "asset_id": "ast-001",
                "title": "My Video",
                "PK": "TENANT#tenant-1#ASSET#ast-001",
                "SK": "META#CORE",
            },
            {
                "entity_type": "representation",
                "representation_id": "rep-src",
                "purposes": ["source/original"],
                "structure": "single_file",
                "current_version_id": "ver-3",
            },
            {
                "entity_type": "representation",
                "representation_id": "rep-proxy",
                "purposes": ["proxy/viewing"],
                "structure": "single_file",
                "current_version_id": "ver-1",
            },
        ]

    @patch("api.routes.get_asset._repository")
    @patch("api.routes.get_asset.get_current_context")
    def test_include_versions_adds_version_counts(self, mock_ctx, mock_repo, lambda_context):
        """``include=versions`` adds versionCount per rep, nothing else."""
        from api.handler import handler

        mock_ctx.return_value = _ctx()
        mock_repo.get_asset_tree.return_value = self._two_rep_tree_rows()
        mock_repo.list_representation_versions.side_effect = lambda _t, _a, rep_id: (
            [{"version_id": "ver-1"}, {"version_id": "ver-2"}] if rep_id == "rep-src" else []
        )

        response = handler(
            _event(
                "GET",
                "/assets/ast-001",
                path_params={"asset_id": "ast-001"},
                query_params={"include": "versions"},
            ),
            lambda_context,
        )

        assert response["statusCode"] == 200
        data = json.loads(response["body"])["data"]
        reps = {r["representationId"]: r for r in data["representations"]}
        assert reps["rep-src"]["versionCount"] == 2
        assert reps["rep-src"]["currentVersionId"] == "ver-3"  # the rep row itself
        assert "version" not in reps["rep-src"]  # no integer version counter
        assert reps["rep-proxy"]["versionCount"] == 0
        assert "metadataSummary" not in data  # omitted includes are absent

    # --- versionSummary: the collapsed file card's label and count --------------

    @staticmethod
    def _summary_rows(**rep_extra) -> list[dict]:
        return [
            {
                "entity_type": "asset_core",
                "asset_id": "ast-001",
                "title": "My Video",
                "PK": "TENANT#tenant-1#ASSET#ast-001",
                "SK": "META#CORE",
            },
            {
                "entity_type": "representation",
                "representation_id": "rep-src",
                "purposes": ["source/original"],
                "structure": "single_file",
                "current_version_id": "ver-3",
                **rep_extra,
            },
        ]

    @staticmethod
    def _stored(rev=3, current="ver-3", label="v3", count=3) -> dict:
        return {
            "rev": rev,
            "current_version_id": current,
            "current_label": label,
            "version_count": count,
        }

    @staticmethod
    def _three_versions(_t, _a, _rep):
        return [
            {"version_id": "ver-2", "order_key": "2#"},
            {"version_id": "ver-3", "order_key": "3#"},
            {"version_id": "ver-1", "order_key": "1#"},
        ]

    def _get(self, lambda_context, query_params=None) -> dict:
        from api.handler import handler

        response = handler(
            _event(
                "GET",
                "/assets/ast-001",
                path_params={"asset_id": "ast-001"},
                query_params=query_params,
            ),
            lambda_context,
        )
        assert response["statusCode"] == 200
        return json.loads(response["body"])["data"]["representations"][0]

    @patch("api.routes.get_asset._repository")
    @patch("api.routes.get_asset.get_current_context")
    def test_a_valid_stored_summary_is_served_without_reading_versions(
        self, mock_ctx, mock_repo, lambda_context
    ):
        mock_ctx.return_value = _ctx()
        mock_repo.get_asset_tree.return_value = self._summary_rows(
            versions_rev=3, version_summary=self._stored()
        )

        rep = self._get(lambda_context)

        assert rep["versionSummary"] == {"currentLabel": "v3", "versionCount": 3}
        assert "versionCount" not in rep  # the include=versions block stays opt-in
        mock_repo.list_representation_versions.assert_not_called()
        mock_repo.set_version_summary.assert_not_called()

    @patch("api.routes.get_asset._repository")
    @patch("api.routes.get_asset.get_current_context")
    def test_a_representation_without_a_summary_is_repaired_on_read(
        self, mock_ctx, mock_repo, lambda_context
    ):
        mock_ctx.return_value = _ctx()
        mock_repo.get_asset_tree.return_value = self._summary_rows()
        mock_repo.list_representation_versions.side_effect = self._three_versions

        rep = self._get(lambda_context)

        assert rep["versionSummary"] == {"currentLabel": "v3", "versionCount": 3}
        mock_repo.set_version_summary.assert_called_once_with(
            "tenant-1",
            "ast-001",
            "rep-src",
            self._stored(rev=0),
            expected_rev=0,
            expected_current_version_id="ver-3",
        )

    @patch("api.routes.get_asset._repository")
    @patch("api.routes.get_asset.get_current_context")
    def test_a_failed_repair_write_still_answers_with_the_summary(
        self, mock_ctx, mock_repo, lambda_context
    ):
        mock_ctx.return_value = _ctx()
        mock_repo.get_asset_tree.return_value = self._summary_rows()
        mock_repo.list_representation_versions.side_effect = self._three_versions
        mock_repo.set_version_summary.side_effect = RuntimeError("throttled")

        rep = self._get(lambda_context)

        assert rep["versionSummary"] == {"currentLabel": "v3", "versionCount": 3}

    @patch("api.routes.get_asset._repository")
    @patch("api.routes.get_asset.get_current_context")
    def test_a_summary_from_another_revision_is_recomputed(
        self, mock_ctx, mock_repo, lambda_context
    ):
        """A late older row arrived after the summary was stored: v2 of 2 is now v3 of 3."""
        mock_ctx.return_value = _ctx()
        mock_repo.get_asset_tree.return_value = self._summary_rows(
            versions_rev=4, version_summary=self._stored(label="v2", count=2)
        )
        mock_repo.list_representation_versions.side_effect = self._three_versions

        rep = self._get(lambda_context)

        assert rep["versionSummary"] == {"currentLabel": "v3", "versionCount": 3}
        assert mock_repo.set_version_summary.call_args.kwargs["expected_rev"] == 4

    @patch("api.routes.get_asset._repository")
    @patch("api.routes.get_asset.get_current_context")
    def test_no_summary_for_a_representation_without_a_current_version(
        self, mock_ctx, mock_repo, lambda_context
    ):
        mock_ctx.return_value = _ctx()
        rows = self._summary_rows()
        rows[1].pop("current_version_id")
        mock_repo.get_asset_tree.return_value = rows

        rep = self._get(lambda_context)

        assert rep["versionSummary"] is None
        mock_repo.list_representation_versions.assert_not_called()

    @patch("api.routes.get_asset._repository")
    @patch("api.routes.get_asset.get_current_context")
    def test_an_edition_pinning_another_version_has_no_summary(
        self, mock_ctx, mock_repo, lambda_context
    ):
        mock_ctx.return_value = _ctx()
        mock_repo.get_asset_tree.return_value = self._summary_rows(
            versions_rev=3, version_summary=self._stored()
        )
        mock_repo.get_edition.return_value = {
            "edition_number": 1,
            "representation_versions": {"rep-src": "ver-1"},
        }

        rep = self._get(lambda_context, {"asAtEdition": "1"})

        assert rep["currentVersionId"] == "ver-1"
        assert rep["versionSummary"] is None

    @patch("api.routes.get_asset._repository")
    @patch("api.routes.get_asset.get_current_context")
    def test_an_edition_pinning_the_current_version_keeps_the_summary(
        self, mock_ctx, mock_repo, lambda_context
    ):
        mock_ctx.return_value = _ctx()
        mock_repo.get_asset_tree.return_value = self._summary_rows(
            versions_rev=3, version_summary=self._stored()
        )
        mock_repo.get_edition.return_value = {
            "edition_number": 1,
            "representation_versions": {"rep-src": "ver-3"},
        }

        rep = self._get(lambda_context, {"asAtEdition": "1"})

        assert rep["versionSummary"] == {"currentLabel": "v3", "versionCount": 3}

    @patch("api.routes.get_asset._repository")
    @patch("api.routes.get_asset.get_current_context")
    def test_include_metadata_summary_embeds_summary_block(
        self, mock_ctx, mock_repo, lambda_context
    ):
        """``metadata-summary`` = active values + counts + status-chip fields only."""
        from api.handler import handler

        mock_ctx.return_value = _ctx()
        mock_repo.get_asset_tree.return_value = self._two_rep_tree_rows()
        mock_repo.find_meta_core.return_value = {
            "asset_id": "ast-001",
            "metadata": {"descriptive": {"shoot_day": "day-1"}},
            "schemas": [{"schema_id": "descriptive"}],
            "compliance_status": "compliant",
            "validation_errors": [{"field": "x", "message": "y"}],
        }
        mock_repo.list_meta_aliases.return_value = [
            {"namespace": "descriptive", "production": None, "latest": 3, "updated_at": "t1"}
        ]

        response = handler(
            _event(
                "GET",
                "/assets/ast-001",
                path_params={"asset_id": "ast-001"},
                query_params={"include": "metadata-summary"},
            ),
            lambda_context,
        )

        assert response["statusCode"] == 200
        summary = json.loads(response["body"])["data"]["metadataSummary"]
        # Active values ride behind preserve_keys — user key stays snake_case verbatim.
        assert summary["metadata"] == {"descriptive": {"shoot_day": "day-1"}}
        assert summary["complianceStatus"] == "compliant"
        assert summary["validationErrorCount"] == 1
        ns = summary["namespaces"][0]
        assert ns["namespace"] == "descriptive"
        assert ns["versionCount"] == 3
        # Summary excludes the full read's schemas + validation error detail.
        assert "schemas" not in summary
        assert "validationErrors" not in summary

    @patch("api.routes.get_asset._repository")
    @patch("api.routes.get_asset.get_current_context")
    def test_include_noop_and_unknown_values(self, mock_ctx, mock_repo, lambda_context):
        """representations/relationships are accepted no-ops; unknown values 400."""
        from api.handler import handler

        mock_ctx.return_value = _ctx()
        mock_repo.get_asset_tree.return_value = self._two_rep_tree_rows()

        ok = handler(
            _event(
                "GET",
                "/assets/ast-001",
                path_params={"asset_id": "ast-001"},
                query_params={"include": "representations,relationships"},
            ),
            lambda_context,
        )
        assert ok["statusCode"] == 200
        data = json.loads(ok["body"])["data"]
        assert "metadataSummary" not in data
        assert "versionCount" not in data["representations"][0]

        bad = handler(
            _event(
                "GET",
                "/assets/ast-001",
                path_params={"asset_id": "ast-001"},
                query_params={"include": "versions,bogus"},
            ),
            lambda_context,
        )
        assert bad["statusCode"] == 400

    @patch("api.routes.get_asset._repository")
    @patch("api.routes.get_asset.get_current_context")
    def test_returns_404(self, mock_ctx, mock_repo, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = _ctx()
        mock_repo.get_asset_tree.return_value = []

        response = handler(
            _event("GET", "/assets/ast-999", path_params={"asset_id": "ast-999"}), lambda_context
        )
        assert response["statusCode"] == 404


class TestListAssetsRemoved:
    """GET /assets scanned the shared table and leaked other tenants' keys in its cursor
    (ML-AST-003). It is gone; assets are listed through POST /search."""

    def test_get_assets_is_not_a_route(self, lambda_context):
        from api.handler import handler

        response = handler(_event("GET", "/assets"), lambda_context)
        assert response["statusCode"] in (404, 405)

    def test_the_repository_has_no_table_scan_listing(self):
        from infra.repositories import AssetRepository

        assert not hasattr(AssetRepository, "scan_core_rows")


class TestUpdateAsset:
    """PATCH /assets/<asset_id>: rename with expectedRev; lifecycle is not editable here."""

    def _core(self, **kw):
        return {"asset_id": "ast-001", "status": "active", "rev": 4, "title": "Old", **kw}

    def _patch(self, body, lambda_context):
        from api.handler import handler

        return handler(
            _event("PATCH", "/assets/ast-001", body=body, path_params={"asset_id": "ast-001"}),
            lambda_context,
        )

    def _wire(self, mock_repo, core):
        mock_repo.find_meta_core.return_value = core
        mock_repo.apply_lifecycle.side_effect = lambda _t, _a, **kw: {
            **core,
            **kw["updates"],
            "rev": kw["expected_rev"] + 1,
        }

    @patch("api.routes.update_asset.publish_committed")
    @patch("api.routes.update_asset._repository")
    @patch("api.routes.update_asset.get_current_context")
    def test_rename_bumps_rev_and_announces_the_title(
        self, mock_ctx, mock_repo, mock_publish, lambda_context
    ):
        mock_ctx.return_value = _ctx()
        self._wire(mock_repo, self._core())

        response = self._patch({"title": "New", "expectedRev": 4}, lambda_context)

        assert response["statusCode"] == 200
        data = json.loads(response["body"])["data"]
        assert data["title"] == "New"
        assert data["rev"] == 5
        assert mock_repo.apply_lifecycle.call_args.kwargs["expected_rev"] == 4
        # The title is core identity, not a metadata namespace.
        (result,) = (call.args[0] for call in mock_publish.call_args_list)
        assert [e.detail_type for e in result.events] == ["AssetUpdated"]
        assert result.events[0].updated_fields == ["title"]
        # The event is recorded in the rename's own write (the transactional outbox).
        assert mock_repo.apply_lifecycle.call_args.kwargs["outbox"] is not None

    @patch("api.routes.update_asset._repository")
    @patch("api.routes.update_asset.get_current_context")
    def test_expected_rev_is_required_for_an_edit(self, mock_ctx, mock_repo, lambda_context):
        mock_ctx.return_value = _ctx()
        self._wire(mock_repo, self._core())
        assert self._patch({"title": "New"}, lambda_context)["statusCode"] == 400
        mock_repo.apply_lifecycle.assert_not_called()

    @patch("api.routes.update_asset._repository")
    @patch("api.routes.update_asset.get_current_context")
    def test_a_stale_rev_is_409_revision_conflict(self, mock_ctx, mock_repo, lambda_context):
        mock_ctx.return_value = _ctx()
        self._wire(mock_repo, self._core())
        response = self._patch({"title": "New", "expectedRev": 3}, lambda_context)
        assert response["statusCode"] == 409
        assert json.loads(response["body"])["error"]["code"] == "REVISION_CONFLICT"
        mock_repo.apply_lifecycle.assert_not_called()

    @pytest.mark.parametrize("state", ["archived", "trashed", "purging"])
    @patch("api.routes.update_asset._repository")
    @patch("api.routes.update_asset.get_current_context")
    def test_only_an_active_asset_can_be_renamed(self, mock_ctx, mock_repo, state, lambda_context):
        mock_ctx.return_value = _ctx()
        self._wire(mock_repo, self._core(status=state))
        response = self._patch({"title": "New", "expectedRev": 4}, lambda_context)
        assert response["statusCode"] == 409
        assert json.loads(response["body"])["error"]["code"] == "INVALID_STATE"

    @pytest.mark.parametrize(
        "body",
        [
            {"status": "archived", "expectedRev": 4},
            {"legalHold": True, "expectedRev": 4},
            {"sensitivity": "restricted", "expectedRev": 4},
        ],
    )
    @patch("api.routes.update_asset._repository")
    @patch("api.routes.update_asset.get_current_context")
    def test_lifecycle_hold_and_sensitivity_fields_are_refused(
        self, mock_ctx, mock_repo, body, lambda_context
    ):
        """ML-AST-004/005: PATCH used to set status and legal hold without touching purge."""
        mock_ctx.return_value = _ctx()
        self._wire(mock_repo, self._core())
        assert self._patch(body, lambda_context)["statusCode"] in (400, 422)
        mock_repo.apply_lifecycle.assert_not_called()

    @patch("api.routes.update_asset.publish_committed")
    @patch("api.routes.update_asset._repository")
    @patch("api.routes.update_asset.get_current_context")
    def test_description_is_base_metadata_not_a_rename(
        self, mock_ctx, mock_repo, mock_publish, lambda_context
    ):
        """Description moved to descriptive.base (PATCH /assets/{id}/base)."""
        mock_ctx.return_value = _ctx()
        self._wire(mock_repo, self._core())
        response = self._patch(
            {"description": "A sunset master reel", "expectedRev": 4}, lambda_context
        )
        assert response["statusCode"] in (400, 422)
        mock_repo.apply_lifecycle.assert_not_called()
        mock_publish.assert_not_called()

    @patch("api.routes.update_asset.publish_committed")
    @patch("api.routes.update_asset._repository")
    @patch("api.routes.update_asset.get_current_context")
    def test_a_service_verify_stamp_needs_no_rev_and_emits_nothing(
        self, mock_ctx, mock_repo, mock_publish, lambda_context
    ):
        ctx = _ctx()
        ctx.principal_type = "service"
        mock_ctx.return_value = ctx
        mock_repo.find_meta_core.return_value = self._core()
        mock_repo.update_meta_core.return_value = {"last_verified_at": "2026-08-15T00:00:00Z"}
        response = self._patch({"lastVerifiedAt": "2026-08-15T00:00:00Z"}, lambda_context)
        assert response["statusCode"] == 200
        mock_publish.assert_not_called()
        mock_repo.apply_lifecycle.assert_not_called()

    @patch("api.routes.update_asset._repository")
    @patch("api.routes.update_asset.get_current_context")
    def test_a_user_can_not_stamp_verification(self, mock_ctx, mock_repo, lambda_context):
        ctx = _ctx()
        ctx.principal_type = "user"
        mock_ctx.return_value = ctx
        mock_repo.find_meta_core.return_value = self._core()
        response = self._patch({"lastVerifiedAt": "2026-08-15T00:00:00Z"}, lambda_context)
        assert response["statusCode"] == 403
        mock_repo.update_meta_core.assert_not_called()

    @patch("api.routes.update_asset._repository")
    @patch("api.routes.update_asset.get_current_context")
    def test_returns_404(self, mock_ctx, mock_repo, lambda_context):
        mock_ctx.return_value = _ctx()
        mock_repo.find_meta_core.return_value = None
        response = self._patch({"title": "X", "expectedRev": 0}, lambda_context)
        assert response["statusCode"] == 404
