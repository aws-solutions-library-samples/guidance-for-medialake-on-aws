"""``UsersService.list_users`` — read-model hydration + API mapping.

The repository tests cover the GSI1 query itself. This covers the service's two
jobs on top of it: converge the identity mirror BEFORE filtering (so a status
filter cannot silently miss a not-yet-mirrored user), and map rows to the
camelCase API shape the UI already consumes.
"""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest

_src = str(Path(__file__).resolve().parents[2] / "src" / "users")
if _src not in sys.path:
    sys.path.insert(0, _src)

from domain.services import UsersService  # noqa: E402

from tests.users._fakes import MembershipRepo  # noqa: E402


class _FakeCognito:
    def __init__(self, users: dict[str, dict[str, Any]] | None = None) -> None:
        self._users = users or {}
        self.lookups: list[str] = []

    def get_user(self, user_id: str) -> dict[str, Any] | None:
        self.lookups.append(user_id)
        return self._users.get(user_id)


class _FakeRepo:
    """Records the order of hydration vs query, and what was mirrored."""

    def __init__(
        self,
        rows: list[dict[str, Any]] | None = None,
        stale: list[str] | None = None,
    ) -> None:
        self.rows = rows or []
        self.stale = stale or []
        self.calls: list[str] = []
        self.mirrored: list[dict[str, Any]] = []

    def list_members_needing_mirror_refresh(self, tenant_id: str, limit: int) -> list[str]:
        self.calls.append("refresh-scan")
        return self.stale[:limit]

    def update_user_read_model(self, **kwargs: Any) -> bool:
        self.calls.append("mirror")
        self.mirrored.append(kwargs)
        return True

    def list_tenant_users(
        self,
        tenant_id: str,
        limit: int = 50,
        next_token: str | None = None,
        q: str | None = None,
        status: str | None = None,
    ) -> dict[str, Any]:
        self.calls.append("query")
        self.query_args = {"limit": limit, "next_token": next_token, "q": q, "status": status}
        return {"users": self.rows, "nextToken": "cursor-1"}


def _service(repo: _FakeRepo, cognito: _FakeCognito | None = None) -> UsersService:
    return UsersService(repository=repo, cognito_client=cognito or _FakeCognito())


class TestMirrorRefresh:
    def test_refreshes_before_querying(self):
        """Order matters: hydrating after the query would let a `status` filter
        miss users whose mirror had not been written yet."""
        repo = _FakeRepo(stale=["u-stale"])
        cognito = _FakeCognito(
            {
                "u-stale": {
                    "email": "stale@example.com",
                    "given_name": "Stale",
                    "family_name": "User",
                    "enabled": True,
                    "user_status": "CONFIRMED",
                    "created_at": "2026-01-01T00:00:00Z",
                }
            }
        )

        _service(repo, cognito).list_users("acme", status="enabled")

        assert repo.calls == ["refresh-scan", "mirror", "query"]

    def test_mirrors_cognito_attributes_onto_the_membership_row(self):
        repo = _FakeRepo(stale=["u-1"])
        cognito = _FakeCognito(
            {
                "u-1": {
                    "email": "a@example.com",
                    "given_name": "Alice",
                    "family_name": "Anderson",
                    "enabled": False,
                    "user_status": "FORCE_CHANGE_PASSWORD",
                    "created_at": "2026-03-03T00:00:00Z",
                }
            }
        )

        _service(repo, cognito).list_users("acme")

        assert repo.mirrored == [
            {
                "user_id": "u-1",
                "tenant_id": "acme",
                "email": "a@example.com",
                "given_name": "Alice",
                "family_name": "Anderson",
                "enabled": False,
                "user_status": "FORCE_CHANGE_PASSWORD",
                "created_at": "2026-03-03T00:00:00Z",
            }
        ]

    def test_pending_user_who_logged_in_is_mirrored_as_confirmed(self):
        """The reported bug: a "Pending" user who accepts the invite and signs in.

        The repository now flags the still-pending mirror row as a refresh
        candidate; this proves the service then re-reads Cognito (which by now
        reports CONFIRMED) and writes CONFIRMED through, so the next list clears
        the "Pending" chip.
        """
        repo = _FakeRepo(stale=["u-invited"])
        cognito = _FakeCognito(
            {
                "u-invited": {
                    "email": "invited@example.com",
                    "given_name": "Ivy",
                    "family_name": "Invited",
                    "enabled": True,
                    # Cognito flipped FORCE_CHANGE_PASSWORD -> CONFIRMED on first login.
                    "user_status": "CONFIRMED",
                    "created_at": "2026-04-04T00:00:00Z",
                }
            }
        )

        _service(repo, cognito).list_users("acme")

        assert [m["user_status"] for m in repo.mirrored] == ["CONFIRMED"]

    def test_orphaned_membership_is_left_unmirrored(self):
        """No Cognito identity means the user does not exist to log in.

        Leaving the row unmirrored keeps it out of the list (the query requires
        ``email``), which matches the old Cognito-sourced behaviour rather than
        rendering a blank row.
        """
        repo = _FakeRepo(stale=["u-ghost"])
        cognito = _FakeCognito({})  # lookup returns None

        _service(repo, cognito).list_users("acme")

        assert cognito.lookups == ["u-ghost"]
        assert repo.mirrored == []
        assert repo.calls == ["refresh-scan", "query"]

    def test_skips_the_refresh_pass_once_converged(self):
        repo = _FakeRepo(stale=[])
        cognito = _FakeCognito()

        _service(repo, cognito).list_users("acme")

        assert repo.calls == ["refresh-scan", "query"]
        assert cognito.lookups == []

    def test_refresh_is_capped_per_request(self):
        """A large un-migrated tenant converges over several requests rather
        than timing out the first one."""
        repo = _FakeRepo(stale=[f"u-{i}" for i in range(500)])
        cognito = _FakeCognito(
            {
                f"u-{i}": {
                    "email": f"u{i}@example.com",
                    "given_name": None,
                    "family_name": None,
                    "enabled": True,
                    "user_status": "CONFIRMED",
                    "created_at": "2026-01-01T00:00:00Z",
                }
                for i in range(500)
            }
        )

        _service(repo, cognito).list_users("acme")

        assert len(repo.mirrored) == UsersService._MAX_MIRROR_REFRESH_PER_CALL


class TestApiMapping:
    def test_maps_rows_to_the_camel_case_response_shape(self):
        repo = _FakeRepo(
            rows=[
                {
                    "user_id": "u-1",
                    "email": "a@example.com",
                    "given_name": "Alice",
                    "family_name": "Anderson",
                    "enabled": True,
                    "user_status": "CONFIRMED",
                    "created_at": "2026-01-01T00:00:00Z",
                }
            ]
        )

        result = _service(repo).list_users("acme")

        assert result["users"] == [
            {
                "userId": "u-1",
                "email": "a@example.com",
                "givenName": "Alice",
                "familyName": "Anderson",
                "userStatus": "CONFIRMED",
                "enabled": True,
                "createdAt": "2026-01-01T00:00:00Z",
            }
        ]
        assert result["nextToken"] == "cursor-1"

    def test_created_at_falls_back_to_join_date(self):
        """Memberships mirrored before ``created_at`` was captured still need a
        date in the Created column."""
        repo = _FakeRepo(
            rows=[
                {
                    "user_id": "u-1",
                    "email": "a@example.com",
                    "enabled": True,
                    "user_status": "CONFIRMED",
                    "joined_at": "2025-12-25T00:00:00Z",
                }
            ]
        )

        assert _service(repo).list_users("acme")["users"][0]["createdAt"] == (
            "2025-12-25T00:00:00Z"
        )

    def test_forwards_paging_and_filter_arguments_to_the_repository(self):
        repo = _FakeRepo()

        _service(repo).list_users("acme", limit=25, next_token="tok", q="alice", status="disabled")

        assert repo.query_args == {
            "limit": 25,
            "next_token": "tok",
            "q": "alice",
            "status": "disabled",
        }

    def test_default_page_size_is_50(self):
        repo = _FakeRepo()

        _service(repo).list_users("acme")

        assert repo.query_args["limit"] == 50


class TestRoutePageSize:
    """``GET /users`` page-size parsing.

    The old route did ``int(pageSize or "20")``, which both defaulted to a page
    the UI never wanted and raised ValueError (a 500) on any non-numeric value.
    """

    @staticmethod
    def _page_size(raw: str | None) -> int:
        _api_root = str(Path(__file__).resolve().parents[2] / "src" / "users" / "api")
        if _api_root not in sys.path:
            sys.path.insert(0, _api_root)
        from routes.admin_users import _page_size

        return _page_size(raw)

    def test_defaults_to_50(self):
        assert self._page_size(None) == 50
        assert self._page_size("") == 50

    def test_honours_an_explicit_size(self):
        assert self._page_size("10") == 10

    def test_caps_the_upper_bound(self):
        assert self._page_size("5000") == 100

    def test_floors_at_one(self):
        assert self._page_size("0") == 1
        assert self._page_size("-5") == 1

    def test_garbage_falls_back_to_the_default_rather_than_500ing(self):
        assert self._page_size("abc") == 50


class TestEnabledWriteThrough:
    """Enable/disable must update Cognito AND the list read model.

    A bulk disable must update the grid's Status column and the ``status``
    filter, not only Cognito. ``batch_enable``/``batch_disable`` reach Cognito
    through ``_bulk_operation``; the write-through sits in one place
    (``_apply_enabled``) and these tests pin both entry points to it.
    """

    class _Cognito:
        def __init__(self) -> None:
            self.enabled: list[str] = []
            self.disabled: list[str] = []

        def get_user(self, user_id: str):
            return {"sub": user_id, "email": f"{user_id}@x.com"}

        def enable_user(self, user_id: str) -> None:
            self.enabled.append(user_id)

        def disable_user(self, user_id: str) -> None:
            self.disabled.append(user_id)

    def _svc(self, memberships=None):
        repo = MembershipRepo(
            memberships if memberships is not None else {"u-1": ["acme"], "u-2": ["acme"]}
        )
        cognito = self._Cognito()
        return UsersService(repository=repo, cognito_client=cognito), repo, cognito

    def test_single_disable_mirrors(self):
        svc, repo, cognito = self._svc()
        svc.disable_user("u-1", "acme")
        assert cognito.disabled == ["u-1"]
        assert repo.enabled_writes == [("u-1", "acme", False)]

    def test_single_enable_mirrors(self):
        svc, repo, cognito = self._svc()
        svc.enable_user("u-1", "acme")
        assert cognito.enabled == ["u-1"]
        assert repo.enabled_writes == [("u-1", "acme", True)]

    def test_batch_disable_mirrors_every_user(self):
        svc, repo, cognito = self._svc()
        result = svc.batch_disable(["u-1", "u-2"], "acme")
        assert result["successful"] == 2
        assert cognito.disabled == ["u-1", "u-2"]
        # The regression: this list was empty, so the grid stayed on "Enabled".
        assert repo.enabled_writes == [("u-1", "acme", False), ("u-2", "acme", False)]

    def test_batch_enable_mirrors_every_user(self):
        svc, repo, cognito = self._svc()
        result = svc.batch_enable(["u-1", "u-2"], "acme")
        assert result["successful"] == 2
        assert cognito.enabled == ["u-1", "u-2"]
        assert repo.enabled_writes == [("u-1", "acme", True), ("u-2", "acme", True)]

    def test_bulk_skips_users_from_another_tenant(self):
        """Tenant isolation gates the bulk path by MEMBERSHIP — no Cognito or mirror write.

        The reason is the same as for an unknown id: distinguishing "exists in
        another tenant" from "unknown" would let a tenant admin probe which
        identities exist platform-wide.
        """
        svc, repo, cognito = self._svc({"u-outsider": ["globex"]})

        result = svc.batch_disable(["u-outsider", "u-unknown"], "acme")

        assert result["successful"] == 0
        reasons = [r["error"]["reason"] for r in result["results"]]
        assert reasons == ["USER_NOT_FOUND", "USER_NOT_FOUND"]
        assert cognito.disabled == []
        assert repo.enabled_writes == []

    def test_bulk_refuses_a_multi_tenant_identity(self):
        """Disabling the shared identity would lock the user out of other tenants."""
        svc, repo, cognito = self._svc({"u-1": ["acme", "globex"]})

        result = svc.batch_disable(["u-1"], "acme")

        assert result["results"][0]["error"]["reason"] == "MULTI_TENANT_IDENTITY"
        assert cognito.disabled == []

    def test_bulk_reports_codes_not_exception_text(self):
        """AWS error messages carry account ids and ARNs; reasons are codes only."""
        from botocore.exceptions import ClientError

        svc, _, cognito = self._svc()

        def boom(_user_id):
            raise ClientError(
                {"Error": {"Code": "TooManyRequestsException", "Message": "arn:aws:...:123"}},
                "AdminDisableUser",
            )

        cognito.disable_user = boom
        result = svc.batch_disable(["u-1"], "acme")
        assert result["results"][0]["error"] == {"reason": "TooManyRequestsException"}

    def test_batch_publishes_one_event_per_user(self, monkeypatch):
        """Bulk paths go through _apply_enabled, which publishes like the single routes."""
        import domain.services as services_module

        published = []
        monkeypatch.setattr(services_module, "publish_event", published.append)
        svc, _, _ = self._svc()

        svc.batch_disable(["u-1", "u-2"], "acme", actor="admin-1")

        assert [type(e).__name__ for e in published] == ["UserDisabled", "UserDisabled"]
        assert {e.user_id for e in published} == {"u-1", "u-2"}
        assert all(e.disabled_by == "admin-1" for e in published)


class TestTimestampFormat:
    """``createdAt`` must be ISO-8601 on the wire.

    Cognito hands boto3 a ``datetime``; ``str()`` on it yields
    ``'2026-08-22 20:33:09.252000+00:00'``, which uses a space where ISO-8601
    requires ``T``. Chrome parses it so the Created column looked correct, but it
    is implementation-defined — a stricter engine returns ``Invalid Date`` and the
    column renders empty.
    """

    def test_cognito_client_emits_iso_for_datetimes(self):
        from datetime import UTC, datetime

        from infra.cognito_client import _iso

        assert _iso(datetime(2026, 8, 22, 20, 33, 9, tzinfo=UTC)) == "2026-08-22T20:33:09+00:00"

    def test_cognito_client_passes_strings_and_blanks_through(self):
        from infra.cognito_client import _iso

        assert _iso("already-a-string") == "already-a-string"
        assert _iso(None) == ""
        assert _iso("") == ""

    def test_created_at_is_served_as_stored_without_per_read_repair(self):
        """The read path no longer normalises anything.

        Correcting a value already on disk is the versioned refresh's job
        (``MIRROR_VERSION``), not a normaliser that runs on every row of every
        request forever.
        """
        repo = _FakeRepo(
            rows=[
                {
                    "user_id": "u-1",
                    "email": "a@example.com",
                    "enabled": True,
                    "user_status": "CONFIRMED",
                    "created_at": "2026-08-22T20:33:09.252000+00:00",
                }
            ]
        )

        assert (
            _service(repo).list_users("acme")["users"][0]["createdAt"]
            == "2026-08-22T20:33:09.252000+00:00"
        )


class TestOrphanedMembershipCleanup:
    """A membership whose Cognito identity is gone must still be deletable.

    Consequence of serving the list from the DynamoDB mirror: a user deleted out
    of band (AWS console, CLI, another tool) leaves a row that still renders in
    the grid. ``delete_user`` used to raise ``NotFoundError`` before reaching the
    cascade, so that row was visible and impossible to remove.

    The app's own delete path is unaffected: it removes the Cognito user first and
    then cascades, which is already covered elsewhere.
    """

    class _EmptyCognito:
        def get_user(self, user_id: str):
            return None  # identity already gone

    def test_removes_only_this_tenants_rows_when_cognito_identity_is_missing(self):
        """The orphan branch cleans the caller tenant only — never the user's other tenants."""
        repo = MembershipRepo({"u-ghost": ["acme", "globex"]})
        svc = UsersService(repository=repo, cognito_client=self._EmptyCognito())

        assert svc.delete_user("u-ghost", "acme") == 2
        assert repo.tenant_local_deletes == [("acme", "u-ghost")]
        assert repo.cascaded == []
        assert repo.memberships["u-ghost"] == ["globex"]

    def test_still_reports_not_found_when_there_is_nothing_at_all(self):
        from shared_utilities.exceptions import NotFoundError

        repo = MembershipRepo({})
        svc = UsersService(repository=repo, cognito_client=self._EmptyCognito())

        with pytest.raises(NotFoundError):
            svc.delete_user("u-nobody", "acme")
        assert repo.tenant_local_deletes == []

    def test_cognito_fault_deletes_nothing(self):
        """A throttle/access error is not "user gone": nothing may be deleted on it."""
        from shared_utilities.exceptions import DependencyUnavailableError

        class _FailingCognito:
            def get_user(self, user_id: str):
                raise DependencyUnavailableError("cognito")

        repo = MembershipRepo({"u-1": ["acme"]})
        svc = UsersService(repository=repo, cognito_client=_FailingCognito())

        with pytest.raises(DependencyUnavailableError):
            svc.delete_user("u-1", "acme")
        assert repo.tenant_local_deletes == []
        assert repo.cascaded == []

    def test_multi_tenant_identity_is_not_deleted(self):
        from shared_utilities.exceptions import ConflictError

        class _Cognito:
            deleted: list[str] = []

            def get_user(self, user_id: str):
                return {"sub": user_id, "username": user_id, "email": "a@x.com"}

            def delete_user(self, username: str) -> None:
                self.deleted.append(username)

        cognito = _Cognito()
        repo = MembershipRepo({"u-1": ["acme", "globex"]})
        svc = UsersService(repository=repo, cognito_client=cognito)

        with pytest.raises(ConflictError):
            svc.delete_user("u-1", "acme")
        assert cognito.deleted == []
        assert repo.cascaded == []


class TestRoutePaginationCursor:
    """``GET /users`` reads the cursor under the name the rest of the API uses.

    ``cursor`` is what the shared ``createResourceHooks`` factory sends, and what
    the executions, agents, api-key, DLQ and teams routes read. Reading only
    ``nextToken`` meant a grid on the standard infinite hook paged nowhere — the
    token arrived under a name nothing looked at, and page two re-served page one.
    """

    @staticmethod
    def _cursor(params: dict[str, str]) -> str | None:
        _api_root = str(Path(__file__).resolve().parents[2] / "src" / "users" / "api")
        if _api_root not in sys.path:
            sys.path.insert(0, _api_root)
        from unittest.mock import MagicMock, patch

        import routes.admin_users as m

        event = MagicMock()
        event.get_query_string_value.side_effect = lambda name, default=None: params.get(
            name, default
        )
        with patch.object(m.app, "current_event", event, create=True):
            return m._pagination_cursor()

    def test_reads_cursor(self):
        assert self._cursor({"cursor": "tok-abc"}) == "tok-abc"

    def test_ignores_next_token(self):
        # The old name is gone, not aliased.
        assert self._cursor({"nextToken": "tok-legacy"}) is None

    def test_none_when_neither_is_present(self):
        assert self._cursor({}) is None
