"""Duplicate-review API (listing/detail)."""

import json
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401
import pytest


@pytest.fixture(autouse=True)
def _env(monkeypatch):
    monkeypatch.setenv("ASSETS_TABLE_NAME", "test-assets-table")
    monkeypatch.setenv("DUPLICATE_REVIEW_TABLE_NAME", "test-duplicate-review")
    monkeypatch.setenv("EVENT_BUS_NAME", "test-bus")
    monkeypatch.setenv("POWERTOOLS_SERVICE_NAME", "assets")
    monkeypatch.setenv("POWERTOOLS_METRICS_NAMESPACE", "assets")


def _event(method: str, path: str, params: dict | None = None, body: dict | None = None) -> dict:
    return {
        "httpMethod": method,
        "path": path,
        "headers": {"Content-Type": "application/json"},
        "pathParameters": None,
        "queryStringParameters": params or {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "tenant-1", "sub": "user-123"}},
            "requestId": "test-req-id",
        },
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
    }


_SNAPSHOT = {
    # Snapshots are the request as validated (snake_case fields); the route resolves
    # the root again before it mints or merges.
    "storage_location": {"root_id": "r-bucket", "key": "key"},
    "classification": {"media_type": "image"},
    "checksum": {"value": "deadbeef"},
    "connector_id": "conn-1",
}


def _candidate(**overrides) -> dict:
    base = {
        "candidate_id": "drc-1",
        "status": "pending",
        "scope": "same_connector",
        "connector_id": "conn-1",
        "provider": "s3",
        "candidate_uri": "s3://bucket/key",
        "content_hash": "deadbeef",
        "canonical_asset_id": "ast-canon",
        "canonical_sk": "REP#rep-1#COMP#comp-1",
        "register_request_snapshot": dict(_SNAPSHOT),
    }
    base.update(overrides)
    return base


class TestListDuplicateReview:
    @patch("api.routes.duplicate_review._review_repository")
    @patch("api.routes.duplicate_review.get_current_context")
    def test_lists_pending_candidates_tenant_isolated(self, mock_ctx, mock_repo, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        mock_repo.list_candidates.return_value = (
            [
                {
                    "candidate_id": "drc-1",
                    "status": "pending",
                    "scope": "same_connector",
                    "candidate_uri": "s3://b/k",
                    "canonical_asset_id": "ast-c",
                    "PK": "TENANT#tenant-1#REVIEW#drc-1",  # structural key must be stripped
                }
            ],
            None,
        )

        resp = handler(_event("GET", "/assets/duplicate-review"), lambda_context)
        assert resp["statusCode"] == 200
        body = json.loads(resp["body"])
        items = body["data"]["items"]
        # Response JSON is camelCase (candidate_id -> candidateId).
        assert items[0]["candidateId"] == "drc-1"
        assert "PK" not in items[0]  # structural keys never leak
        # Default status filter is "pending", tenant taken from context.
        _, kwargs = mock_repo.list_candidates.call_args
        assert kwargs["status"] == "pending"
        assert mock_repo.list_candidates.call_args.args[0] == "tenant-1"

    @patch("api.routes.duplicate_review._review_repository")
    @patch("api.routes.duplicate_review.get_current_context")
    def test_status_all_clears_filter(self, mock_ctx, mock_repo, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        mock_repo.list_candidates.return_value = ([], None)

        resp = handler(_event("GET", "/assets/duplicate-review", {"status": "all"}), lambda_context)
        assert resp["statusCode"] == 200
        _, kwargs = mock_repo.list_candidates.call_args
        assert kwargs["status"] is None


class TestGetDuplicateReview:
    @patch("api.routes.duplicate_review._review_repository")
    @patch("api.routes.duplicate_review.get_current_context")
    def test_detail_returns_candidate(self, mock_ctx, mock_repo, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        mock_repo.get_candidate.return_value = {
            "candidate_id": "drc-1",
            "status": "pending",
            "scope": "cross_connector",
            "SK": "CANDIDATE",
        }

        resp = handler(_event("GET", "/assets/duplicate-review/drc-1"), lambda_context)
        assert resp["statusCode"] == 200
        data = json.loads(resp["body"])["data"]
        assert data["candidateId"] == "drc-1"
        assert data["scope"] == "cross_connector"
        assert "SK" not in data

    @patch("api.routes.duplicate_review._review_repository")
    @patch("api.routes.duplicate_review.get_current_context")
    def test_missing_candidate_is_404(self, mock_ctx, mock_repo, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        mock_repo.get_candidate.return_value = None

        resp = handler(_event("GET", "/assets/duplicate-review/missing"), lambda_context)
        assert resp["statusCode"] == 404


def _emitted(mock_publish) -> set[str]:
    return {type(c.args[0]).__name__ for c in mock_publish.call_args_list}


class TestResolveConfirmLink:
    @patch("api.routes.duplicate_review.publish_event")
    @patch("api.routes.duplicate_review._mint_and_emit")
    @patch("api.routes.duplicate_review._repository")
    @patch("api.routes.duplicate_review._review_repository")
    @patch("api.routes.duplicate_review.get_current_context")
    def test_confirm_link_mints_and_links(
        self, mock_ctx, mock_review, mock_repo, mock_mint, mock_publish, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        mock_review.get_candidate.return_value = _candidate()
        mock_mint.return_value = {"asset_id": "ast-new", "representation_id": "rep-new"}

        resp = handler(
            _event(
                "POST", "/assets/duplicate-review/drc-1/resolve", body={"action": "confirm_link"}
            ),
            lambda_context,
        )
        assert resp["statusCode"] == 200
        data = json.loads(resp["body"])["data"]
        assert data["resolution"] == "confirm_link"
        assert data["resultingAssetId"] == "ast-new"
        # Released the pending guards, minted, and created the DUPLICATE_OF edge.
        mock_repo.release_quarantine_hold.assert_called_once()
        mock_mint.assert_called_once()
        rel = mock_repo.put_relationship.call_args.args[1]
        assert rel["edge_type"] == "DUPLICATE_OF"
        assert rel["source_asset_id"] == "ast-new"
        assert rel["target_asset_id"] == "ast-canon"
        # Audited + optimistic transition guarded on pending.
        assert "DuplicateReviewResolved" in _emitted(mock_publish)
        assert mock_review.update_candidate.call_args.kwargs["expected_status"] == "pending"
        # Promotion releases the DEFERRED connector-ingest announcement so the
        # default pipelines finally run for the promoted object (the connector
        # suppressed ObjectIngested at quarantine time).
        assert "ObjectIngested" in _emitted(mock_publish)
        ingested = next(
            c.args[0]
            for c in mock_publish.call_args_list
            if type(c.args[0]).__name__ == "ObjectIngested"
        )
        assert ingested.asset_id == "ast-new"
        assert ingested.asset_type == "image"
        assert ingested.connector_id == "conn-1"
        assert ingested.storage_location["uri"] == "s3://bucket/key"
        assert ingested.storage_location["root_id"] == "r-bucket"
        assert ingested.storage_location["key"] == "key"
        assert ingested.source == "media-lake.connectors"


class TestResolveKeepIndependent:
    @patch("api.routes.duplicate_review.publish_event")
    @patch("api.routes.duplicate_review._mint_and_emit")
    @patch("api.routes.duplicate_review._repository")
    @patch("api.routes.duplicate_review._review_repository")
    @patch("api.routes.duplicate_review.get_current_context")
    def test_keep_independent_mints_without_link(
        self, mock_ctx, mock_review, mock_repo, mock_mint, mock_publish, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        mock_review.get_candidate.return_value = _candidate()
        mock_mint.return_value = {"asset_id": "ast-new", "representation_id": "rep-new"}

        resp = handler(
            _event(
                "POST",
                "/assets/duplicate-review/drc-1/resolve",
                body={"action": "keep_independent"},
            ),
            lambda_context,
        )
        assert resp["statusCode"] == 200
        mock_mint.assert_called_once()
        mock_repo.put_relationship.assert_not_called()  # standalone — no DUPLICATE_OF
        # keep_independent is a promotion too — the deferred ingest announcement fires.
        assert "ObjectIngested" in _emitted(mock_publish)


class TestResolveWithinConnectorMerge:
    @patch("api.routes.duplicate_review.publish_event")
    @patch("api.routes.duplicate_review._mint_and_emit")
    @patch("api.routes.duplicate_review._repository")
    @patch("api.routes.duplicate_review._review_repository")
    @patch("api.routes.duplicate_review.get_current_context")
    def test_same_connector_merge_adds_location(
        self, mock_ctx, mock_review, mock_repo, mock_mint, mock_publish, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        mock_review.get_candidate.return_value = _candidate(scope="same_connector")

        resp = handler(
            _event(
                "POST",
                "/assets/duplicate-review/drc-1/resolve",
                body={"action": "within_connector_merge"},
            ),
            lambda_context,
        )
        assert resp["statusCode"] == 200
        data = json.loads(resp["body"])["data"]
        assert data["resultingAssetId"] == "ast-canon"
        # Added a Location to the canonical Component + repointed the LOCPTR; no new mint.
        loc = mock_repo.put_location.call_args.args
        assert loc[1] == "ast-canon" and loc[2] == "rep-1" and loc[3] == "comp-1"
        mock_repo.put_locptr.assert_called_once()
        mock_mint.assert_not_called()
        assert "ComponentLocationAdded" in _emitted(mock_publish)
        # A merge promotes nothing new — the canonical's content was already
        # processed, so no deferred ingest announcement fires.
        assert "ObjectIngested" not in _emitted(mock_publish)

    @patch("api.routes.duplicate_review.publish_event")
    @patch("api.routes.duplicate_review._mint_and_emit")
    @patch("api.routes.duplicate_review._repository")
    @patch("api.routes.duplicate_review._review_repository")
    @patch("api.routes.duplicate_review.get_current_context")
    def test_cross_connector_merge_is_rejected(
        self, mock_ctx, mock_review, mock_repo, mock_mint, mock_publish, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        mock_review.get_candidate.return_value = _candidate(scope="cross_connector")

        resp = handler(
            _event(
                "POST",
                "/assets/duplicate-review/drc-1/resolve",
                body={"action": "within_connector_merge"},
            ),
            lambda_context,
        )
        assert resp["statusCode"] == 400  # guardrail — never available cross-connector
        mock_repo.put_location.assert_not_called()
        mock_review.update_candidate.assert_not_called()


class TestResolveDiscard:
    @patch("api.routes.duplicate_review.publish_event")
    @patch("api.routes.duplicate_review._mint_and_emit")
    @patch("api.routes.duplicate_review._repository")
    @patch("api.routes.duplicate_review._review_repository")
    @patch("api.routes.duplicate_review.get_current_context")
    def test_discard_releases_guards_and_mints_nothing(
        self, mock_ctx, mock_review, mock_repo, mock_mint, mock_publish, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        mock_review.get_candidate.return_value = _candidate()

        resp = handler(
            _event(
                "POST",
                "/assets/duplicate-review/drc-1/resolve",
                body={"action": "discard", "reason": "false positive"},
            ),
            lambda_context,
        )
        assert resp["statusCode"] == 200
        data = json.loads(resp["body"])["data"]
        assert data["status"] == "discarded"
        assert data["resultingAssetId"] is None
        mock_repo.release_quarantine_hold.assert_called_once()
        mock_mint.assert_not_called()
        # Discard reason is carried into the audited transition.
        assert (
            mock_review.update_candidate.call_args.args[2]["resolution_reason"] == "false positive"
        )
        # Nothing was promoted — no deferred ingest announcement.
        assert "ObjectIngested" not in _emitted(mock_publish)


class TestResolveErrors:
    @patch("api.routes.duplicate_review.publish_event")
    @patch("api.routes.duplicate_review._repository")
    @patch("api.routes.duplicate_review._review_repository")
    @patch("api.routes.duplicate_review.get_current_context")
    def test_unknown_action_is_400(
        self, mock_ctx, mock_review, mock_repo, mock_publish, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        mock_review.get_candidate.return_value = _candidate()

        resp = handler(
            _event("POST", "/assets/duplicate-review/drc-1/resolve", body={"action": "nope"}),
            lambda_context,
        )
        assert resp["statusCode"] == 400

    @patch("api.routes.duplicate_review.publish_event")
    @patch("api.routes.duplicate_review._repository")
    @patch("api.routes.duplicate_review._review_repository")
    @patch("api.routes.duplicate_review.get_current_context")
    def test_missing_candidate_is_404(
        self, mock_ctx, mock_review, mock_repo, mock_publish, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = MagicMock(tenant_id="tenant-1", user_id="user-123")
        mock_review.get_candidate.return_value = None

        resp = handler(
            _event("POST", "/assets/duplicate-review/missing/resolve", body={"action": "discard"}),
            lambda_context,
        )
        assert resp["statusCode"] == 404
