"""Who may see which Activity.

Per-kind permissions are query filters, so a hidden row is neither listed nor counted.
Related objects are authorized in one batched check per type, cached for the request.
"""

from __future__ import annotations

import json
from unittest.mock import MagicMock, patch

import pytest

from shared_utilities.metadata_grants import MetadataGrant

T = "tenant-1"


def _grant(actions, namespaces, scopes=None) -> MetadataGrant:
    return MetadataGrant(actions=actions, namespaces=namespaces, scopes=scopes)


def _ctx(*permissions: str):
    granted = set(permissions)
    return MagicMock(tenant_id=T, user_id="u-1", has_permission=lambda p: p in granted)


@pytest.fixture()
def route():
    import api.handler  # noqa: F401

    with (
        patch("routes.entity_activity.get_current_context") as ctx,
        patch("routes.entity_activity._repository") as repo,
        patch("routes.entity_activity.search_activity") as search,
        patch("routes.entity_activity._metadata_grants", return_value=[]) as grants,
    ):
        ctx.return_value = _ctx("entities.activity:read")
        repo.get.return_value = {"entity_id": "e1"}
        repo.batch_get.return_value = {}
        search.return_value = ([], None, {})
        yield ctx, repo, search, grants


def _get(query: dict | None = None):
    from api.handler import handler

    event = {
        "httpMethod": "GET",
        "path": "/entities/e1/activity",
        "headers": {},
        "pathParameters": None,
        "queryStringParameters": query,
        "requestContext": {
            "authorizer": {"claims": {"custom:tenant_id": T, "sub": "u-1"}},
            "requestId": "r",
        },
        "body": None,
        "isBase64Encoded": False,
    }
    response = handler(event, MagicMock())
    body = json.loads(response["body"])
    return response["statusCode"], body.get("data") or body.get("error")


def _filters(search) -> list:
    return search.call_args.kwargs["filters"]


HIDE_ALL = {
    "bool": {
        "must_not": [
            {"prefix": {"kind": "face."}},
            {"prefix": {"kind": "evidence."}},
            {"prefix": {"kind": "voice."}},
            {"prefix": {"kind": "match_exclusion."}},
            {"prefix": {"kind": "prompt."}},
        ]
    }
}
NO_METADATA = {
    "bool": {
        "should": [{"bool": {"must_not": [{"prefix": {"kind": "metadata."}}]}}],
        "minimum_should_match": 1,
    }
}


class TestKindPermissions:
    def test_a_caller_with_nothing_beyond_activity_read_sees_none_of_the_gated_kinds(self, route):
        _get()
        _ctx_mock, _repo, search, _grants = route
        assert _filters(search) == [HIDE_ALL, NO_METADATA]

    def test_match_exclusion_rows_need_the_match_exclusions_read_permission(self, route):
        ctx, _repo, search, _grants = route
        ctx.return_value = _ctx("entities.activity:read", "entities.match-exclusions:read")
        _get()
        hidden = _filters(search)[0]["bool"]["must_not"]
        assert {"prefix": {"kind": "match_exclusion."}} not in hidden
        assert {"prefix": {"kind": "face."}} in hidden

    def test_prompt_rows_need_prompts_read(self, route):
        ctx, _repo, search, _grants = route
        ctx.return_value = _ctx("entities.activity:read", "prompts:read")
        _get()
        assert {"prefix": {"kind": "prompt."}} not in _filters(search)[0]["bool"]["must_not"]

    def test_the_gates_use_the_single_routes_permission_strings(self):
        from routes.entity_activity import _GATED_KINDS

        assert _GATED_KINDS["match_exclusion."] == "entities.match-exclusions:read"
        assert _GATED_KINDS["face."] == "entities.faces:read"
        assert _GATED_KINDS["evidence."] == "entities.evidence:read"

    def test_every_gated_prefix_is_a_real_kind_prefix_or_reserved(self):
        from domain.activity import KINDS
        from routes.entity_activity import _GATED_KINDS

        for prefix in _GATED_KINDS:
            if prefix != "prompt.":  # reserved: no prompt kind exists yet
                assert any(k.startswith(prefix) for k in KINDS), prefix

    def test_the_cursor_is_invalidated_by_a_permission_change(self, route):
        ctx, _repo, search, _grants = route
        search.return_value = ([], ["2026", -1, "op"], {})
        cursor = _get()[1]["nextCursor"]
        ctx.return_value = _ctx("entities.activity:read", "entities.faces:read")
        assert _get({"cursor": cursor})[0] == 400


class TestMetadataNamespaceFilter:
    def _with(self, route, *grants):
        _ctx_mock, _repo, search, patched = route
        patched.return_value = list(grants)
        _get()
        return _filters(search)[-1]

    def test_no_grants_hides_every_metadata_row(self, route):
        assert self._with(route) == NO_METADATA

    def test_a_wildcard_grant_lifts_the_restriction(self, route):
        _ctx_mock, _repo, search, patched = route
        patched.return_value = [_grant(["write"], ["*"])]
        _get()
        assert all("metadata." not in json.dumps(f) for f in _filters(search))

    def test_named_namespaces_are_allowed_by_exact_match(self, route):
        result = self._with(route, _grant(["write"], ["editorial", "legal"]))
        assert result["bool"]["should"][1] == {"terms": {"namespace": ["editorial", "legal"]}}
        assert len(result["bool"]["should"]) == 2

    def test_a_prefix_entry_covers_the_root_and_its_dot_children_only(self, route):
        result = self._with(route, _grant(["promote"], ["acme.editorial.*"]))
        should = result["bool"]["should"]
        assert {"terms": {"namespace": ["acme.editorial"]}} in should
        assert {"prefix": {"namespace": "acme.editorial."}} in should
        assert {
            "prefix": {"namespace": "acme.editorial"}
        } not in should  # not acme.editorialarchive

    def test_grants_combine(self, route):
        result = self._with(
            route, _grant(["write"], ["a"]), _grant(["rollback"], ["b", "c.*"], ["entity", "asset"])
        )
        assert {"terms": {"namespace": ["a", "b", "c"]}} in result["bool"]["should"]

    def test_a_grant_that_does_not_cover_the_entity_scope_does_not_count(self, route):
        assert self._with(route, _grant(["write"], ["*"], ["asset"])) == NO_METADATA

    def test_non_metadata_rows_are_always_allowed(self, route):
        result = self._with(route, _grant(["write"], ["editorial"]))
        assert result["bool"]["should"][0] == {
            "bool": {"must_not": [{"prefix": {"kind": "metadata."}}]}
        }
        assert result["bool"]["minimum_should_match"] == 1


class TestTimeBounds:
    @pytest.mark.parametrize(
        "bad",
        [
            {"from": "yesterday"},
            {"to": "now-1d"},
            {"from": "2026-13-45"},
            {"from": "2026-11-17", "to": "2026-11-16"},
            {"from": "2026-11-17T00:00:00Z", "to": "2026-11-16T23:59:59Z"},
        ],
    )
    def test_unusable_bounds_are_400(self, route, bad):
        _ctx_mock, _repo, search, _grants = route
        assert _get(bad)[0] == 400
        search.assert_not_called()

    def test_bounds_are_normalised_to_the_stored_utc_form(self, route):
        _ctx_mock, _repo, search, _grants = route
        _get({"from": "2026-11-16T10:00:00+02:00", "to": "2026-11-17T00:00:00Z"})
        assert {
            "range": {
                "occurredAt": {
                    "gte": "2026-11-16T08:00:00.000000Z",
                    "lte": "2026-11-17T00:00:00.000000Z",
                }
            }
        } in _filters(search)

    def test_equal_bounds_are_allowed(self, route):
        _ctx_mock, _repo, search, _grants = route
        assert _get({"from": "2026-11-16", "to": "2026-11-16"})[0] == 200

    def test_one_open_ended_bound(self, route):
        _ctx_mock, _repo, search, _grants = route
        _get({"to": "2026-11-16"})
        assert {"range": {"occurredAt": {"lte": "2026-11-16T00:00:00.000000Z"}}} in _filters(search)


@pytest.fixture()
def make_access(monkeypatch):
    """``make_access(*permissions, cores=...)`` → ``(RelatedAccess, repository mock)``."""
    from routes import entity_activity

    def make(*permissions: str, cores: dict | None = None):
        repo = MagicMock()
        repo.batch_get.side_effect = lambda _t, ids: {
            i: (cores or {})[i] for i in ids if i in (cores or {})
        }
        monkeypatch.setattr(entity_activity, "_repository", repo)
        return entity_activity.RelatedAccess(_ctx(*permissions)), repo

    return make


class TestRelatedAccess:
    def test_one_batched_read_serves_every_id_on_the_page(self, make_access):
        access, repo = make_access(
            "entities:read", cores={"a": {"name": "A"}, "b": {"name": "B"}, "c": {"name": "C"}}
        )
        names = access.entity_names({"a", "b", "c"})
        assert names == {"a": "A", "b": "B", "c": "C"}
        assert repo.batch_get.call_count == 1

    def test_the_answer_is_remembered_for_the_request(self, make_access):
        access, repo = make_access("entities:read", cores={"a": {"name": "A"}})
        access.entity_names({"a"})
        access.entity_names({"a"})
        assert repo.batch_get.call_count == 1

    def test_only_unseen_ids_are_read_on_a_later_call(self, make_access):
        access, repo = make_access("entities:read", cores={"a": {"name": "A"}, "b": {"name": "B"}})
        access.entity_names({"a"})
        access.entity_names({"a", "b"})
        assert [c.args[1] for c in repo.batch_get.call_args_list] == [["a"], ["b"]]

    def test_a_missing_entity_is_unnamed_and_remembered_as_missing(self, make_access):
        access, repo = make_access("entities:read", cores={})
        assert access.entity_names({"gone"}) == {"gone": None}
        access.entity_names({"gone"})
        assert repo.batch_get.call_count == 1

    def test_without_entities_read_nothing_is_named_and_nothing_is_read(self, make_access):
        access, repo = make_access(cores={"a": {"name": "A"}})
        assert access.entity_names({"a"}) == {"a": None}
        repo.batch_get.assert_not_called()

    def test_a_trashed_entity_is_named_only_for_a_caller_who_can_see_trash(self, make_access):
        cores = {"t": {"name": "Trashed", "status": "deleted"}}
        assert make_access("entities:read", cores=cores)[0].entity_names({"t"}) == {"t": None}
        assert make_access("entities:read", "entities:restore", cores=cores)[0].entity_names(
            {"t"}
        ) == {"t": "Trashed"}

    def test_a_purging_entity_is_never_named(self, make_access):
        cores = {"p": {"name": "Purging", "status": "purging"}}
        access, _repo = make_access("entities:read", "entities:restore", cores=cores)
        assert access.entity_names({"p"}) == {"p": None}

    def test_asset_visibility_is_checked_once(self, make_access):
        calls = []
        ctx = MagicMock(has_permission=lambda p: calls.append(p) or True, tenant_id=T)
        from routes.entity_activity import RelatedAccess

        access = RelatedAccess(ctx)
        assert access.may_read_assets() and access.may_read_assets()
        assert calls == ["assets:read"]

    def test_a_page_is_resolved_with_one_read_and_unreadable_objects_become_placeholders(
        self, make_access
    ):
        from routes.entity_activity import _resolve_related

        access, repo = make_access("entities:read", cores={"e2": {"name": "Finance Minister"}})
        rows = [
            {
                "related": [
                    {"kind": "entity", "id": "e2", "role": "target"},
                    {"kind": "asset", "id": "a"},
                ]
            },
            {"related": [{"kind": "entity", "id": "e2"}, {"kind": "entity", "id": "e3"}]},
        ]
        _resolve_related(access, rows)
        assert repo.batch_get.call_count == 1
        assert rows[0]["related"] == [
            {"kind": "entity", "id": "e2", "role": "target", "name": "Finance Minister"},
            {"kind": "asset", "placeholder": True},
        ]
        assert rows[1]["related"] == [
            {"kind": "entity", "id": "e2", "name": "Finance Minister"},
            {"kind": "entity", "placeholder": True},
        ]
