"""Route tests for asset comments.

These verify the HTTP wiring around the shared comment engine: context →
service delegation, request parsing, moderation-scope resolution on delete, and
response shape/status. The engine's rules (threading/caps/tombstone/authz) are
covered by the shared-utilities suite; here the service is a stub so the
tests stay focused on the route layer.
"""

import json
from unittest.mock import MagicMock, patch

import api.handler  # noqa: F401  (registers routes on the shared app)
import pytest

from shared_utilities.comments import Comment, Principal
from shared_utilities.refs import parse_ref


def _event(method: str, path: str, path_params: dict, body: dict | None = None) -> dict:
    return {
        "httpMethod": method,
        "path": path,
        "headers": {"Content-Type": "application/json"},
        "pathParameters": path_params,
        "queryStringParameters": {},
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": "tenant-1", "sub": "user-123"}},
            "requestId": "test-req-id",
        },
        "body": json.dumps(body) if body is not None else None,
        "isBase64Encoded": False,
    }


def _ctx(user_id="user-123", can_moderate=False) -> MagicMock:
    ctx = MagicMock(tenant_id="tenant-1", user_id=user_id)
    ctx.has_permission.side_effect = lambda scope: (
        can_moderate and scope == "assets.comments:moderate"
    )
    return ctx


def _comment(comment_id="cmt_1", body="hi", **kw) -> Comment:
    return Comment(
        comment_id=comment_id,
        subject=parse_ref({"kind": "asset", "assetId": "ast-1"}),
        subject_key="ASSET#ast-1",
        tenant_id="tenant-1",
        author=Principal(id="user-123"),
        body=body,
        created_at="2026-01-01T00:00:00Z",
        updated_at="2026-01-01T00:00:00Z",
        **kw,
    )


class TestCreateComment:
    @patch("api.routes.comments._service")
    @patch("api.routes.comments.get_current_context")
    def test_creates_and_returns_201(self, mock_ctx, mock_service, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = _ctx()
        mock_service.create_comment.return_value = _comment(body="hello")

        resp = handler(
            _event("POST", "/assets/ast-1/comments", {"asset_id": "ast-1"}, {"body": "hello"}),
            lambda_context,
        )
        assert resp["statusCode"] == 201
        data = json.loads(resp["body"])["data"]
        assert data["body"] == "hello"
        assert data["commentId"] == "cmt_1"
        # delegated with body + no parent + empty mentions
        kwargs = mock_service.create_comment.call_args.kwargs
        # Omitted subject → the whole asset.
        assert mock_service.create_comment.call_args.args[1] == {
            "kind": "asset",
            "assetId": "ast-1",
        }
        assert kwargs["body"] == "hello"
        assert kwargs["parent_comment_id"] is None
        assert kwargs["mentions"] == []

    @patch("api.routes.comments._service")
    @patch("api.routes.comments.get_current_context")
    def test_reply_forwards_parent_and_mentions(self, mock_ctx, mock_service, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = _ctx()
        mock_service.create_comment.return_value = _comment()

        body = {
            "body": "re",
            "parentCommentId": "cmt_root",
            "mentions": [{"kind": "user", "id": "u2"}],
        }
        resp = handler(
            _event("POST", "/assets/ast-1/comments", {"asset_id": "ast-1"}, body), lambda_context
        )
        assert resp["statusCode"] == 201
        kwargs = mock_service.create_comment.call_args.kwargs
        assert kwargs["parent_comment_id"] == "cmt_root"
        assert [(m.kind, m.id) for m in kwargs["mentions"]] == [("user", "u2")]


class TestCreateCommentRetryKeyAndLabel:
    @patch("api.routes.comments._service")
    @patch("api.routes.comments.get_current_context")
    def test_forwards_key_and_label_and_returns_label(self, mock_ctx, mock_service, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = _ctx()
        mock_service.create_comment.return_value = _comment(author_label="Pipeline: Proxy")
        body = {"body": "hi", "idempotencyKey": "k1", "authorLabel": "Pipeline: Proxy"}
        resp = handler(
            _event("POST", "/assets/ast-1/comments", {"asset_id": "ast-1"}, body), lambda_context
        )
        assert resp["statusCode"] == 201
        assert json.loads(resp["body"])["data"]["authorLabel"] == "Pipeline: Proxy"
        kwargs = mock_service.create_comment.call_args.kwargs
        assert kwargs["idempotency_key"] == "k1"
        assert kwargs["author_label"] == "Pipeline: Proxy"

    @patch("api.routes.comments._service")
    @patch("api.routes.comments.get_current_context")
    def test_omitted_key_and_label_are_none(self, mock_ctx, mock_service, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = _ctx()
        mock_service.create_comment.return_value = _comment()
        handler(
            _event("POST", "/assets/ast-1/comments", {"asset_id": "ast-1"}, {"body": "hi"}),
            lambda_context,
        )
        kwargs = mock_service.create_comment.call_args.kwargs
        assert kwargs["idempotency_key"] is None
        assert kwargs["author_label"] is None

    @patch("api.routes.comments._service")
    @patch("api.routes.comments.get_current_context")
    def test_overlong_key_is_a_400(self, mock_ctx, mock_service, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = _ctx()
        resp = handler(
            _event(
                "POST",
                "/assets/ast-1/comments",
                {"asset_id": "ast-1"},
                {"body": "hi", "idempotencyKey": "k" * 129},
            ),
            lambda_context,
        )
        assert resp["statusCode"] == 400
        mock_service.create_comment.assert_not_called()


class TestListComments:
    @patch("api.routes.comments._service")
    @patch("api.routes.comments.get_current_context")
    def test_lists_comments(self, mock_ctx, mock_service, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = _ctx()
        mock_service.list_owner_comments.return_value = [_comment("cmt_1"), _comment("cmt_2")]

        resp = handler(
            _event("GET", "/assets/ast-1/comments", {"asset_id": "ast-1"}), lambda_context
        )
        assert resp["statusCode"] == 200
        items = json.loads(resp["body"])["data"]["items"]
        assert [i["commentId"] for i in items] == ["cmt_1", "cmt_2"]
        # The default list is the OWNER thread — every subject on the asset.
        mock_service.list_owner_comments.assert_called_once()
        assert mock_service.list_owner_comments.call_args.args[1] == {
            "kind": "asset",
            "assetId": "ast-1",
        }
        assert items[0]["subjectKey"] == "ASSET#ast-1"
        assert items[0]["subject"] == {"kind": "asset", "assetId": "ast-1"}

    @patch("api.routes.comments._service")
    @patch("api.routes.comments.get_current_context")
    def test_lists_one_subject_thread_by_key(self, mock_ctx, mock_service, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = _ctx()
        mock_service.list_comments.return_value = []
        event = _event("GET", "/assets/ast-1/comments", {"asset_id": "ast-1"})
        event["queryStringParameters"] = {
            "subject": "ASEG#ast-1#T#0000000002000000#0000000005000000"
        }
        resp = handler(event, lambda_context)
        assert resp["statusCode"] == 200
        subject = mock_service.list_comments.call_args.args[1]
        assert subject["kind"] == "asset_segment" and subject["assetId"] == "ast-1"
        assert subject["extent"]["kind"] == "time_range"
        assert subject["extent"]["timeRange"] == {
            "start_time": {"value": 2_000_000, "rate": 1_000_000},
            "duration": {"value": 3_000_000, "rate": 1_000_000},
        }

    @patch("api.routes.comments._service")
    @patch("api.routes.comments.get_current_context")
    def test_a_subject_key_on_another_asset_is_refused(
        self, mock_ctx, mock_service, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = _ctx()
        event = _event("GET", "/assets/ast-1/comments", {"asset_id": "ast-1"})
        event["queryStringParameters"] = {"subject": "ASSET#ast-2"}
        resp = handler(event, lambda_context)
        assert resp["statusCode"] == 400
        mock_service.list_comments.assert_not_called()


class TestEditComment:
    @patch("api.routes.comments._service")
    @patch("api.routes.comments.get_current_context")
    def test_edits_own_comment(self, mock_ctx, mock_service, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = _ctx()
        mock_service.edit_comment.return_value = _comment(body="fixed", edited=True)

        resp = handler(
            _event(
                "PUT",
                "/assets/ast-1/comments/cmt_1",
                {"asset_id": "ast-1", "comment_id": "cmt_1"},
                {"body": "fixed"},
            ),
            lambda_context,
        )
        assert resp["statusCode"] == 200
        data = json.loads(resp["body"])["data"]
        assert data["body"] == "fixed"
        assert data["edited"] is True
        assert mock_service.edit_comment.call_args.kwargs["body"] == "fixed"


class TestDeleteComment:
    @patch("api.routes.comments._service")
    @patch("api.routes.comments.get_current_context")
    def test_delete_passes_moderate_false_for_plain_user(
        self, mock_ctx, mock_service, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = _ctx(can_moderate=False)

        resp = handler(
            _event(
                "DELETE",
                "/assets/ast-1/comments/cmt_1",
                {"asset_id": "ast-1", "comment_id": "cmt_1"},
            ),
            lambda_context,
        )
        assert resp["statusCode"] == 204
        assert mock_service.delete_comment.call_args.kwargs["can_moderate"] is False

    @patch("api.routes.comments._service")
    @patch("api.routes.comments.get_current_context")
    def test_delete_passes_moderate_true_for_moderator(
        self, mock_ctx, mock_service, lambda_context
    ):
        from api.handler import handler

        mock_ctx.return_value = _ctx(can_moderate=True)

        resp = handler(
            _event(
                "DELETE",
                "/assets/ast-1/comments/cmt_1",
                {"asset_id": "ast-1", "comment_id": "cmt_1"},
            ),
            lambda_context,
        )
        assert resp["statusCode"] == 204
        assert mock_service.delete_comment.call_args.kwargs["can_moderate"] is True


class TestUserDirectoryFetches:
    """A single write must not make two directory round-trips.

    Author-name resolution and mention re-validation both need the tenant user
    list; without caching a POST fetched it twice (once per consumer), adding an
    avoidable SigV4 round-trip to the write path.
    """

    @patch("api.routes.comments.list_tenant_users")
    @patch("api.routes.comments._service")
    @patch("api.routes.comments.get_current_context")
    def test_create_with_mentions_fetches_the_directory_once(
        self, mock_ctx, mock_service, mock_list, lambda_context
    ):
        import api.routes.comments as mod
        from api.handler import handler

        mod._user_index_cache.clear()
        mock_ctx.return_value = _ctx()
        mock_service.create_comment.return_value = _comment()
        mock_list.return_value = [{"userId": "u2", "email": "u2@example.com"}]

        body = {"body": "hi @QA", "mentions": [{"kind": "user", "id": "u2"}]}
        resp = handler(
            _event("POST", "/assets/ast-1/comments", {"asset_id": "ast-1"}, body), lambda_context
        )
        assert resp["statusCode"] == 201
        assert mock_list.call_count == 1, "directory should be fetched once per write"
        mod._user_index_cache.clear()

    @patch("api.routes.comments.list_tenant_users")
    @patch("api.routes.comments._service")
    @patch("api.routes.comments.get_current_context")
    def test_empty_directory_is_not_cached(self, mock_ctx, mock_service, mock_list, lambda_context):
        """An empty list usually means the directory was unreachable; caching it
        would extend a transient failure across the TTL."""
        import api.routes.comments as mod
        from api.handler import handler

        mod._user_index_cache.clear()
        mock_ctx.return_value = _ctx()
        mock_service.list_owner_comments.return_value = [_comment()]
        mock_list.return_value = []

        for _ in range(2):
            handler(_event("GET", "/assets/ast-1/comments", {"asset_id": "ast-1"}), lambda_context)
        assert mock_list.call_count == 2, "a failed/empty lookup must be retried, not cached"
        mod._user_index_cache.clear()


class TestCommentSubjects:
    """A comment can be on a segment; it must be ON this asset."""

    _SEG = {
        "kind": "asset_segment",
        "assetId": "ast-1",
        "extent": {
            "kind": "time_range",
            "timeRange": {
                "start_time": {"value": 2, "rate": 1},
                "duration": {"value": 3, "rate": 1},
            },
        },
    }

    @patch("api.routes.comments._service")
    @patch("api.routes.comments.get_current_context")
    def test_a_segment_subject_is_passed_through(self, mock_ctx, mock_service, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = _ctx()
        mock_service.create_comment.return_value = _comment()
        resp = handler(
            _event(
                "POST",
                "/assets/ast-1/comments",
                {"asset_id": "ast-1"},
                {"body": "on the segment", "subject": self._SEG},
            ),
            lambda_context,
        )
        assert resp["statusCode"] == 201
        assert mock_service.create_comment.call_args.args[1] == self._SEG

    @patch("api.routes.comments._service")
    @patch("api.routes.comments.get_current_context")
    def test_a_subject_on_another_asset_is_refused(self, mock_ctx, mock_service, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = _ctx()
        resp = handler(
            _event(
                "POST",
                "/assets/ast-1/comments",
                {"asset_id": "ast-1"},
                {"body": "x", "subject": {**self._SEG, "assetId": "ast-2"}},
            ),
            lambda_context,
        )
        assert resp["statusCode"] == 400
        mock_service.create_comment.assert_not_called()

    @patch("api.routes.comments._service")
    @patch("api.routes.comments.get_current_context")
    def test_a_malformed_subject_is_refused(self, mock_ctx, mock_service, lambda_context):
        from api.handler import handler

        mock_ctx.return_value = _ctx()
        resp = handler(
            _event(
                "POST",
                "/assets/ast-1/comments",
                {"asset_id": "ast-1"},
                {"body": "x", "subject": {"kind": "asset", "assetId": "ast-1", "uri": "s3://b"}},
            ),
            lambda_context,
        )
        assert resp["statusCode"] == 400


class TestSubjectKeysOfEveryExtentKind:
    """``?subject=<refKey>`` must name every thread a comment can be created on.

    A region comment is creatable (its subject rides the body), so its thread must be
    listable and its comments deletable by key — before this the region key was refused
    and such a comment could never be deleted through the API.
    """

    REGION = {
        "kind": "asset_segment",
        "assetId": "ast-1",
        "extent": {
            "kind": "region",
            "box": {"x": 0.125, "y": 0.25, "width": 0.5, "height": 0.333333},
            "frameTime": {"value": 41, "rate": 10},
        },
    }

    def _get(self, subject_key, lambda_context, method="GET"):
        from api.handler import handler

        path = "/assets/ast-1/comments" + ("/cmt_1" if method == "DELETE" else "")
        params = {"asset_id": "ast-1", **({"comment_id": "cmt_1"} if method == "DELETE" else {})}
        event = _event(method, path, params)
        event["queryStringParameters"] = {"subject": subject_key}
        return handler(event, lambda_context)

    @patch("api.routes.comments._service")
    @patch("api.routes.comments.get_current_context")
    def test_a_region_key_lists_its_thread(self, mock_ctx, mock_service, lambda_context):
        from shared_utilities.refs import ref_key

        mock_ctx.return_value = _ctx()
        mock_service.list_comments.return_value = []
        key = ref_key(parse_ref(self.REGION))
        resp = self._get(key, lambda_context)
        assert resp["statusCode"] == 200
        subject = mock_service.list_comments.call_args.args[1]
        assert ref_key(parse_ref(subject)) == key
        assert subject["extent"]["kind"] == "region"

    @patch("api.routes.comments._service")
    @patch("api.routes.comments.get_current_context")
    def test_a_region_comment_is_deletable_by_key(self, mock_ctx, mock_service, lambda_context):
        from shared_utilities.refs import ref_key

        mock_ctx.return_value = _ctx()
        key = ref_key(parse_ref({**self.REGION, "extent": {**self.REGION["extent"]}}))
        resp = self._get(key, lambda_context, method="DELETE")
        assert resp["statusCode"] in (200, 204)
        subject = mock_service.delete_comment.call_args.args[1]
        assert ref_key(parse_ref(subject)) == key

    @patch("api.routes.comments._service")
    @patch("api.routes.comments.get_current_context")
    def test_a_region_key_without_a_frame_round_trips(self, mock_ctx, mock_service, lambda_context):
        from shared_utilities.refs import ref_key

        mock_ctx.return_value = _ctx()
        mock_service.list_comments.return_value = []
        region = {**self.REGION, "extent": {"kind": "region", "box": self.REGION["extent"]["box"]}}
        key = ref_key(parse_ref(region))
        assert key.endswith("#-")
        assert self._get(key, lambda_context)["statusCode"] == 200
        assert "frameTime" not in mock_service.list_comments.call_args.args[1]["extent"]

    @pytest.mark.parametrize(
        "key",
        [
            "ASEG#ast-1#R#0000001#0000002#0000003",  # too few parts
            "ASEG#ast-1#R#1#2#3#4#-",  # not zero-padded: not the canonical key
            "ASEG#ast-1#T#0000000005000000#0000000002000000",  # end before start
            "ASEG#ast-1#X#1",
        ],
    )
    @patch("api.routes.comments._service")
    @patch("api.routes.comments.get_current_context")
    def test_a_malformed_key_is_a_400(self, mock_ctx, mock_service, key, lambda_context):
        mock_ctx.return_value = _ctx()
        assert self._get(key, lambda_context)["statusCode"] == 400
        mock_service.list_comments.assert_not_called()
