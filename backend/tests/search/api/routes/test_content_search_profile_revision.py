"""Request/profile revision consistency, and the materialized-ordering key's inputs.

The client shapes a request from capabilities for ONE revision of a
profile. If the profile is republished between the capabilities read and the search, the
route must not apply revision N's controls to revision N+1 — it answers 409 with the current
revision so the client refreshes and retries once.

`result_set_key` hashes `rerank`, but the route never passed it, so the
key's coverage of the rerank settings depended on a profile edit always bumping the revision.
"""

from __future__ import annotations

from unittest.mock import patch

from domain.profile import RerankSettings

from tests.search.api.routes.test_content_search_route import (
    _body,
    _post,
    _profile,
    wired,  # noqa: F401 — pytest fixture
)


class TestProfileRevision:
    def test_a_matching_revision_runs(self, wired):  # noqa: F811
        assert _post({"q": "concert", "profileRevision": 3})["statusCode"] == 200

    def test_an_absent_revision_is_not_checked(self, wired):  # noqa: F811
        # An agent or a script does not shape requests from capabilities.
        assert _post({"q": "concert"})["statusCode"] == 200

    def test_a_stale_revision_is_a_conflict_naming_the_current_one(self, wired):  # noqa: F811
        resp = _post({"q": "concert", "profileRevision": 2})
        assert resp["statusCode"] == 409
        body = _body(resp)
        error = body.get("error") or body
        assert error["code"] == "PROFILE_REVISION_CHANGED"
        assert any(d.get("message") == "3" for d in error.get("details") or [])

    def test_the_conflict_is_decided_before_any_search_runs(self, wired):  # noqa: F811
        _store, gateway = wired
        _post({"q": "concert", "profileRevision": 99})
        gateway.execute_channels.assert_not_called()

    def test_a_non_integer_revision_is_a_client_error(self, wired):  # noqa: F811
        for bad in ("3", True, 3.0, [3]):
            assert _post({"q": "concert", "profileRevision": bad})["statusCode"] == 400, bad


class TestTheResultSetKeyReceivesRerank:
    def test_the_route_passes_the_profiles_rerank_settings(self, wired):  # noqa: F811
        store, _gateway = wired
        rerank = RerankSettings(enabled=True, model_ref="m-rerank", depth=50)
        store.list_profiles.return_value = [_profile(rerank=rerank)]
        with patch("routes.content_search.result_set_key", return_value="k") as key:
            _post({"q": "concert"})
        assert key.call_args.kwargs["rerank"] == rerank.as_dict()
