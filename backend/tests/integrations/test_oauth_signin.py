"""OAuth sign-in: the service, its state store, its HTTP client and the Box credential rules.

No network: the provider's HTTP is scripted, DynamoDB is moto.
"""

from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

import boto3
import pytest
from moto import mock_aws

# ``domain`` and ``infra`` are imported flat, as the Lambda layer lays them out.
_INTEGRATIONS_SRC = Path(__file__).resolve().parents[2] / "src" / "integrations"
for _name in list(sys.modules):
    if _name.split(".")[0] in ("domain", "infra"):
        _file = getattr(sys.modules[_name], "__file__", "") or ""
        if not _file.startswith(str(_INTEGRATIONS_SRC)):
            del sys.modules[_name]
if str(_INTEGRATIONS_SRC) in sys.path:
    sys.path.remove(str(_INTEGRATIONS_SRC))
sys.path.insert(0, str(_INTEGRATIONS_SRC))

os.environ.setdefault("AWS_DEFAULT_REGION", "us-east-1")

from domain.models import AuthMethod  # noqa: E402
from domain.oauth_providers import BOX, TOKEN_REFRESH_LEAD_SECONDS  # noqa: E402
from domain.oauth_signin import (  # noqa: E402
    CALLBACK_PATH,
    OAuthAccountMismatchError,
    OAuthBusyError,
    OAuthNotSupportedError,
    OAuthProviderError,
    OAuthRedirectUriError,
    OAuthSignInService,
    OAuthStateInvalidError,
    TokenGrant,
    code_challenge_s256,
)
from domain.services import IntegrationNotActiveError, IntegrationNotFoundError  # noqa: E402
from domain.validation import InvalidCredentialsSchemaError, checked_credentials  # noqa: E402
from infra.oauth_client import HttpOAuthClient  # noqa: E402
from infra.oauth_state_store import STATE_TTL_SECONDS, OAuthStateStore  # noqa: E402
from infra.refresh_lock import LOCK_TTL_SECONDS, RefreshLock  # noqa: E402

from shared_utilities.http_client import HttpResponse  # noqa: E402
from shared_utilities.http_exceptions import HttpBadRequestError, HttpNetworkError  # noqa: E402

TABLE = "test-integrations-oauth"
TENANT = "tenant-a"
USER = "user-1"
INTEGRATION = "int-1"
ORIGIN = "https://app.example.com"
REDIRECT = f"{ORIGIN}{CALLBACK_PATH}"
NOW = datetime(2026, 12, 9, 12, 0, tzinfo=UTC)

BOX_SECRET = {
    "clientId": "box-client",
    "clientSecret": "box-client-secret-value",
    **BOX.defaults(),
}


# --- credential rules ------------------------------------------------------


class TestBoxCredentials:
    def test_person_types_only_client_id_and_secret(self):
        stored = checked_credentials(
            "box",
            AuthMethod.OAUTH2_AUTHORIZATION_CODE,
            {"clientId": "id", "clientSecret": "secret"},
        )
        assert stored["authorizationUrl"] == "https://account.box.com/api/oauth2/authorize"
        assert stored["tokenUrl"] == "https://api.box.com/oauth2/token"
        assert stored["scopes"] == "root_readwrite manage_webhook"

    def test_webhook_keys_are_kept_and_empty_ones_dropped(self):
        stored = checked_credentials(
            "box",
            AuthMethod.OAUTH2_AUTHORIZATION_CODE,
            {
                "clientId": "id",
                "clientSecret": "secret",
                "webhookSigningKeyPrimary": "k1",
                "webhookSigningKeySecondary": "",
            },
        )
        assert stored["webhookSigningKeyPrimary"] == "k1"
        assert "webhookSigningKeySecondary" not in stored

    @pytest.mark.parametrize("field", ["tokenUrl", "authorizationUrl", "scopes", "accessToken"])
    def test_a_typed_fixed_or_server_owned_field_is_refused(self, field):
        with pytest.raises(InvalidCredentialsSchemaError):
            checked_credentials(
                "box",
                AuthMethod.OAUTH2_AUTHORIZATION_CODE,
                {"clientId": "id", "clientSecret": "secret", field: "https://example.com/x"},
            )

    def test_box_needs_the_authorization_code_method(self):
        with pytest.raises(InvalidCredentialsSchemaError):
            checked_credentials("box", AuthMethod.API_KEY, {"apiKey": "k"})

    def test_missing_client_secret_is_refused(self):
        with pytest.raises(InvalidCredentialsSchemaError):
            checked_credentials("box", AuthMethod.OAUTH2_AUTHORIZATION_CODE, {"clientId": "id"})


# --- the state store -------------------------------------------------------


@pytest.fixture
def table():
    with mock_aws():
        ddb = boto3.resource("dynamodb", region_name="us-east-1")
        created = ddb.create_table(
            TableName=TABLE,
            KeySchema=[
                {"AttributeName": "PK", "KeyType": "HASH"},
                {"AttributeName": "SK", "KeyType": "RANGE"},
            ],
            AttributeDefinitions=[
                {"AttributeName": "PK", "AttributeType": "S"},
                {"AttributeName": "SK", "AttributeType": "S"},
            ],
            BillingMode="PAY_PER_REQUEST",
        )
        yield created


def _put(store: OAuthStateStore, state: str = "s1", **over: Any) -> int:
    args = {
        "tenant_id": TENANT,
        "state": state,
        "user_id": USER,
        "integration_id": INTEGRATION,
        "code_verifier": "v" * 64,
        "redirect_uri": REDIRECT,
        "now": NOW.timestamp(),
    }
    return store.put(**{**args, **over})


class TestStateStore:
    def test_a_state_works_once(self, table):
        store = OAuthStateStore(table=table)
        _put(store)
        first = store.consume(tenant_id=TENANT, state="s1", user_id=USER, now=NOW.timestamp())
        assert first["integration_id"] == INTEGRATION
        assert first["code_verifier"] == "v" * 64
        assert (
            store.consume(tenant_id=TENANT, state="s1", user_id=USER, now=NOW.timestamp()) is None
        )

    def test_another_user_cannot_use_it_and_does_not_burn_it(self, table):
        store = OAuthStateStore(table=table)
        _put(store)
        assert (
            store.consume(tenant_id=TENANT, state="s1", user_id="other", now=NOW.timestamp())
            is None
        )
        assert (
            store.consume(tenant_id=TENANT, state="s1", user_id=USER, now=NOW.timestamp())
            is not None
        )

    def test_another_tenant_cannot_use_it(self, table):
        store = OAuthStateStore(table=table)
        _put(store)
        assert (
            store.consume(tenant_id="tenant-b", state="s1", user_id=USER, now=NOW.timestamp())
            is None
        )

    def test_an_expired_state_is_refused(self, table):
        store = OAuthStateStore(table=table)
        _put(store)
        late = NOW.timestamp() + STATE_TTL_SECONDS + 1
        assert store.consume(tenant_id=TENANT, state="s1", user_id=USER, now=late) is None

    def test_the_raw_state_is_not_stored(self, table):
        _put(OAuthStateStore(table=table), state="secret-state-value")
        assert "secret-state-value" not in str(table.scan()["Items"])


# --- the service -----------------------------------------------------------


@dataclass
class Ctx:
    tenant_id: str = TENANT
    user_id: str = USER


class FakeRepo:
    def __init__(self, record: dict[str, Any] | None):
        self.record = record
        self.updates: list[dict[str, Any]] = []
        self.audit: list[Any] = []

    def get_by_id(self, tenant_id, integration_id):
        return self.record

    def update(self, *, tenant_id, integration_id, updates, expected_version, remove=()):
        self.updates.append({"updates": updates, "expected_version": expected_version})
        return {}

    def create_audit_record(self, audit):
        self.audit.append(audit)


class Conflict(Exception):
    """Stands in for the repository's version-conflict error."""


class FakeLock:
    def __init__(self, held: bool = False):
        self.held = held
        self.events: list[str] = []

    def acquire(self, tenant_id, integration_id, *, wait_seconds=0):
        self.events.append("acquire")
        return None if self.held else "owner-1"

    def release(self, tenant_id, integration_id, owner):
        self.events.append("release")


class FakeSecrets:
    def __init__(self, secret: dict[str, Any]):
        self.secret = secret
        self.written: list[dict[str, Any]] = []

    def get_secret_value(self, secret_arn, version_stage="AWSCURRENT"):
        return dict(self.secret)

    on_write = None

    def rotate_secret(self, secret_arn, new_credentials):
        if self.on_write:
            self.on_write()
        self.written.append(new_credentials)
        return "ver-2", "AWSCURRENT"


class FakeTokenClient:
    def __init__(self, grant=None, account=None, error: Exception | None = None):
        self.grant = grant or TokenGrant("new-access", "new-refresh", 3600)
        self.account = account if account is not None else {"id": 123, "login": "user@example.com"}
        self.error = error
        self.exchanged: list[dict[str, Any]] = []

    def exchange_code(self, **kwargs):
        if self.error:
            raise self.error
        self.exchanged.append(kwargs)
        return self.grant

    def fetch_account(self, *, url, access_token):
        assert url == BOX.account_url
        return self.account


def _record(**over: Any) -> dict[str, Any]:
    return {
        "integration_id": INTEGRATION,
        "tenant_id": TENANT,
        "provider": "box",
        "auth_method": "oauth2_authorization_code",
        "status": "active",
        "secret_arn": "arn:secret",
        "secret_version": "ver-1",
        "version": 4,
        **over,
    }


def _service(table, record=None, secret=None, client=None, lock=None, repo=None):
    published: list[Any] = []
    repo = repo or FakeRepo(_record() if record is None else record)
    secrets = FakeSecrets(dict(BOX_SECRET) if secret is None else secret)
    token_client = client or FakeTokenClient()
    service = OAuthSignInService(
        repository=repo,
        secrets_gateway=secrets,
        state_store=OAuthStateStore(table=table),
        token_client=token_client,
        event_publisher=published.append,
        id_generator=lambda: "audit-1",
        refresh_lock=lock or FakeLock(),
        redirect_origins=lambda: [ORIGIN],
        conflict_error=Conflict,
    )
    return service, repo, secrets, token_client, published


def _start(service, now=NOW) -> tuple[str, dict[str, list[str]]]:
    started = service.start(Ctx(), INTEGRATION, REDIRECT, now=now)
    query = parse_qs(urlsplit(started.authorize_url).query)
    return started.authorize_url, query


class TestStart:
    def test_returns_the_authorize_url_with_state_and_s256_pkce(self, table):
        service, *_ = _service(table)
        url, q = _start(service)
        assert url.startswith("https://account.box.com/api/oauth2/authorize?")
        assert q["response_type"] == ["code"]
        assert q["client_id"] == ["box-client"]
        assert q["redirect_uri"] == [REDIRECT]
        assert q["scope"] == ["root_readwrite manage_webhook"]
        assert q["code_challenge_method"] == ["S256"]
        assert len(q["state"][0]) >= 40
        # The stored verifier is the one the challenge was made from.
        pending = OAuthStateStore(table=table).consume(
            tenant_id=TENANT, state=q["state"][0], user_id=USER, now=NOW.timestamp()
        )
        assert code_challenge_s256(pending["code_verifier"]) == q["code_challenge"][0]
        assert 43 <= len(pending["code_verifier"]) <= 128

    def test_s256_matches_the_rfc_7636_example(self):
        verifier = "dBjftJeZ4CVP-mB92K27uhbUJU1p1r_wW1gFWFOEjXk"
        assert code_challenge_s256(verifier) == "E9Melhoa2OwvFrEMTJguCHaoeK1t8URWbuGJSstw-cM"

    def test_two_starts_give_two_states(self, table):
        service, *_ = _service(table)
        assert _start(service)[1]["state"] != _start(service)[1]["state"]

    @pytest.mark.parametrize(
        "uri",
        [
            "http://app.example.com" + CALLBACK_PATH,
            "https://app.example.com/other",
            f"https://app.example.com{CALLBACK_PATH}?x=1",
            f"https://user:pw@app.example.com{CALLBACK_PATH}",
            "javascript:alert(1)",
        ],
    )
    def test_a_redirect_that_is_not_the_callback_page_is_refused(self, table, uri):
        service, *_ = _service(table)
        with pytest.raises(OAuthRedirectUriError):
            service.start(Ctx(), INTEGRATION, uri)

    def test_localhost_is_refused_without_the_development_flag(self, table):
        service, *_ = _service(table)
        with pytest.raises(OAuthRedirectUriError):
            service.start(Ctx(), INTEGRATION, "http://localhost:5173" + CALLBACK_PATH, now=NOW)

    def test_localhost_may_use_http_when_the_development_flag_is_set(self, table):
        service, *_ = _service(table)
        service._allow_localhost = True
        service.start(Ctx(), INTEGRATION, "http://localhost:5173" + CALLBACK_PATH, now=NOW)

    @pytest.mark.parametrize(
        "uri",
        [
            f"https://evil.example.net{CALLBACK_PATH}",
            f"https://app.example.com.evil.example.net{CALLBACK_PATH}",
            f"https://app.example.com:8443{CALLBACK_PATH}",
        ],
    )
    def test_the_host_is_pinned_to_the_web_app_origin(self, table, uri):
        service, *_ = _service(table)
        with pytest.raises(OAuthRedirectUriError, match="web app"):
            service.start(Ctx(), INTEGRATION, uri, now=NOW)

    def test_the_origin_match_ignores_case(self, table):
        service, *_ = _service(table)
        service.start(Ctx(), INTEGRATION, f"https://APP.Example.com{CALLBACK_PATH}", now=NOW)

    def test_no_known_origin_refuses_every_redirect(self, table):
        service, *_ = _service(table)
        service._redirect_origins = lambda: frozenset()
        with pytest.raises(OAuthRedirectUriError):
            service.start(Ctx(), INTEGRATION, REDIRECT, now=NOW)

    def test_other_auth_methods_missing_and_inactive_are_refused(self, table):
        with pytest.raises(OAuthNotSupportedError):
            _service(table, record=_record(auth_method="api_key"))[0].start(
                Ctx(), INTEGRATION, REDIRECT
            )
        with pytest.raises(IntegrationNotFoundError):
            _service(table, record={"status": "deleted"})[0].start(Ctx(), INTEGRATION, REDIRECT)
        with pytest.raises(IntegrationNotActiveError):
            _service(table, record=_record(status="revoked"))[0].start(Ctx(), INTEGRATION, REDIRECT)


class TestComplete:
    def _signed_in(self, table, **kwargs):
        service, repo, secrets, client, published = _service(table, **kwargs)
        _, q = _start(service)
        return service, repo, secrets, client, published, q["state"][0]

    def test_exchanges_the_code_and_stores_tokens_with_the_real_expiry(self, table):
        service, repo, secrets, client, published, state = self._signed_in(table)
        done = service.complete(Ctx(), "the-code", state, now=NOW)

        assert client.exchanged[0]["code"] == "the-code"
        assert client.exchanged[0]["redirect_uri"] == REDIRECT
        assert client.exchanged[0]["client_secret"] == "box-client-secret-value"
        assert len(client.exchanged[0]["code_verifier"]) >= 43

        expiry = NOW + timedelta(seconds=3600)
        stored = secrets.written[0]
        assert stored["accessToken"] == "new-access"
        assert stored["refreshToken"] == "new-refresh"
        assert stored["tokenExpiresAt"] == expiry.isoformat()
        assert stored["clientSecret"] == "box-client-secret-value"  # kept

        update = repo.updates[0]
        assert update["expected_version"] == 4
        assert update["updates"]["secret_version"] == "ver-2"
        oauth_state = update["updates"]["oauth_state"]
        assert oauth_state["authorizationStatus"] == "authorized"
        assert oauth_state["tokenExpiresAt"] == expiry.isoformat()
        assert oauth_state["account"] == {"id": "123", "login": "user@example.com"}
        # Queued for the refresher at the token's real expiry.
        assert update["updates"]["GSI4PK"] == "OAUTH_REFRESH"
        assert update["updates"]["GSI4SK"] == "2026-12-09T13:00:00Z"
        assert done.account.login == "user@example.com"
        assert published and repo.audit[0].metadata["reason"] == "oauth_sign_in"
        # No token anywhere in the audit row or the event.
        assert "new-access" not in repr(repo.audit) + repr(published)

    def test_a_state_cannot_be_used_twice(self, table):
        service, *_, state = self._signed_in(table)
        service.complete(Ctx(), "c", state, now=NOW)
        with pytest.raises(OAuthStateInvalidError):
            service.complete(Ctx(), "c", state, now=NOW)

    def test_another_users_state_is_refused_without_calling_the_provider(self, table):
        service, _, secrets, client, _, state = self._signed_in(table)
        with pytest.raises(OAuthStateInvalidError):
            service.complete(Ctx(user_id="intruder"), "c", state, now=NOW)
        assert client.exchanged == [] and secrets.written == []

    def test_an_expired_state_is_refused(self, table):
        service, *_, state = self._signed_in(table)
        with pytest.raises(OAuthStateInvalidError):
            service.complete(Ctx(), "c", state, now=NOW + timedelta(seconds=STATE_TTL_SECONDS + 5))

    def test_an_unknown_state_is_refused(self, table):
        service, *_ = _service(table)
        with pytest.raises(OAuthStateInvalidError):
            service.complete(Ctx(), "c", "never-issued", now=NOW)

    def test_a_reconnect_by_the_same_account_is_accepted(self, table):
        record = _record(oauth_state={"account": {"id": "123", "login": "user@example.com"}})
        service, repo, *_, state = self._signed_in(table, record=record)
        service.complete(Ctx(), "c", state, now=NOW)
        assert repo.updates

    def test_a_reconnect_by_another_account_is_refused_and_stores_nothing(self, table):
        record = _record(oauth_state={"account": {"id": "999", "login": "someone@example.com"}})
        service, repo, secrets, *_, state = self._signed_in(table, record=record)
        with pytest.raises(OAuthAccountMismatchError):
            service.complete(Ctx(), "c", state, now=NOW)
        assert secrets.written == [] and repo.updates == []

    def test_a_refused_code_stores_nothing(self, table):
        error = OAuthProviderError("refused", refused=True)
        service, repo, secrets, *_, state = self._signed_in(
            table, client=FakeTokenClient(error=error)
        )
        with pytest.raises(OAuthProviderError):
            service.complete(Ctx(), "c", state, now=NOW)
        assert secrets.written == [] and repo.updates == []

    def test_no_refresh_token_means_not_scheduled(self, table):
        client = FakeTokenClient(grant=TokenGrant("a", None, 600))
        service, repo, *_, state = self._signed_in(table, client=client)
        service.complete(Ctx(), "c", state, now=NOW)
        assert "GSI4PK" not in repo.updates[0]["updates"]

    def test_an_account_reply_without_an_id_is_refused(self, table):
        client = FakeTokenClient(account={"login": "x"})
        service, _, secrets, *_, state = self._signed_in(table, client=client)
        with pytest.raises(OAuthProviderError):
            service.complete(Ctx(), "c", state, now=NOW)
        assert secrets.written == []


class TestCompleteIsSerialisedWithTheRefresh:
    def _signed_in(self, table, **kwargs):
        service, repo, secrets, client, published = _service(table, **kwargs)
        _, q = _start(service)
        return service, repo, secrets, q["state"][0]

    def test_the_secret_is_written_under_the_refresh_lock(self, table):
        lock = FakeLock()
        service, repo, secrets, state = self._signed_in(table, lock=lock)
        secrets.on_write = lambda: lock.events.append("write")
        service.complete(Ctx(), "c", state, now=NOW)
        assert lock.events == ["acquire", "write", "release"]

    def test_a_refresh_in_flight_means_nothing_is_stored(self, table):
        lock = FakeLock(held=True)
        service, repo, secrets, state = self._signed_in(table, lock=lock)
        with pytest.raises(OAuthBusyError):
            service.complete(Ctx(), "c", state, now=NOW)
        assert secrets.written == [] and repo.updates == []
        assert lock.events == ["acquire"]  # nothing to release

    def test_the_lock_is_released_when_the_write_fails(self, table):
        lock = FakeLock()
        service, repo, secrets, state = self._signed_in(table, lock=lock)
        secrets.on_write = lambda: (_ for _ in ()).throw(RuntimeError("boom"))
        with pytest.raises(RuntimeError):
            service.complete(Ctx(), "c", state, now=NOW)
        assert lock.events[-1] == "release"

    def test_the_record_and_secret_are_read_again_under_the_lock(self, table):
        # A refresh that finished while this sign-in waited rotated the secret; the
        # sign-in builds its secret on that, and writes against the record's new version.
        lock = FakeLock()
        service, repo, secrets, state = self._signed_in(table, lock=lock)
        reads = []
        original = repo.get_by_id

        def get_by_id(tenant_id, integration_id):
            reads.append(lock.events[:])
            return original(tenant_id, integration_id)

        repo.get_by_id = get_by_id
        service.complete(Ctx(), "c", state, now=NOW)
        assert ["acquire"] in reads

    def test_the_real_lock_is_exclusive_with_a_refresh_holder(self, table):
        lock = RefreshLock(table)
        table.put_item(Item={"PK": f"TENANT#{TENANT}#INTEGRATION#{INTEGRATION}", "SK": "METADATA"})
        refresh_owner = lock.acquire(TENANT, INTEGRATION)
        service, repo, secrets, state = self._signed_in(table, lock=lock)
        service._lock_wait = 0
        with pytest.raises(OAuthBusyError):
            service.complete(Ctx(), "c", state, now=NOW)
        assert secrets.written == []
        lock.release(TENANT, INTEGRATION, refresh_owner)
        # The state was spent by the refused attempt; a new sign-in goes through.
        _, q = _start(service)
        service.complete(Ctx(), "c", q["state"][0], now=NOW)
        assert secrets.written


class TestRefreshLock:
    @pytest.fixture
    def lock_table(self, table):
        table.put_item(Item={"PK": f"TENANT#{TENANT}#INTEGRATION#{INTEGRATION}", "SK": "METADATA"})
        return table

    def test_one_holder_at_a_time(self, lock_table):
        lock = RefreshLock(lock_table)
        first = lock.acquire(TENANT, INTEGRATION)
        assert first
        assert lock.acquire(TENANT, INTEGRATION) is None
        lock.release(TENANT, INTEGRATION, first)
        assert lock.acquire(TENANT, INTEGRATION)

    def test_an_expired_lock_is_taken_over_and_the_old_owner_cannot_release_it(self, lock_table):
        clock = [1000.0]
        lock = RefreshLock(lock_table, clock=lambda: clock[0], sleep=lambda s: None)
        old = lock.acquire(TENANT, INTEGRATION)
        clock[0] += LOCK_TTL_SECONDS + 1
        new = lock.acquire(TENANT, INTEGRATION)
        assert new and new != old
        lock.release(TENANT, INTEGRATION, old)  # not theirs any more
        assert lock.acquire(TENANT, INTEGRATION) is None

    def test_waiting_gets_the_lock_when_it_frees(self, lock_table):
        clock = [1000.0]
        lock = RefreshLock(lock_table, clock=lambda: clock[0])
        held = lock.acquire(TENANT, INTEGRATION)

        def sleep(seconds):
            clock[0] += seconds
            lock.release(TENANT, INTEGRATION, held)

        waiting = RefreshLock(lock_table, clock=lambda: clock[0], sleep=sleep)
        assert waiting.acquire(TENANT, INTEGRATION, wait_seconds=5)

    def test_the_lock_never_creates_a_record(self, lock_table):
        assert RefreshLock(lock_table).acquire(TENANT, "no-such-integration") is None
        assert "Item" not in lock_table.get_item(
            Key={"PK": f"TENANT#{TENANT}#INTEGRATION#no-such-integration", "SK": "METADATA"}
        )


class TestRecordConflict:
    def _flaky_repo(self, record, fresh=None, conflicts=1):
        repo = FakeRepo(record)
        calls = {"n": 0}
        original = repo.update

        def update(**kwargs):
            calls["n"] += 1
            if calls["n"] <= conflicts:
                if fresh is not None:
                    repo.record = fresh
                raise Conflict()
            return original(**kwargs)

        repo.update = update
        return repo

    def _complete(self, table, repo):
        service, _, secrets, client, published = _service(table, repo=repo)
        _, q = _start(service)
        return service, secrets, service.complete(Ctx(), "c", q["state"][0], now=NOW)

    def test_one_version_conflict_is_retried_on_the_fresh_record(self, table):
        fresh = _record(version=5)  # someone edited the record meanwhile
        repo = self._flaky_repo(_record(), fresh=fresh)
        _, secrets, done = self._complete(table, repo)
        assert [u["expected_version"] for u in repo.updates] == [5]
        assert repo.updates[0]["updates"]["oauth_state"]["authorizationStatus"] == "authorized"
        assert repo.updates[0]["updates"]["secret_version"] == "ver-2"
        assert done.integration_id == INTEGRATION

    def test_a_second_conflict_is_raised(self, table):
        repo = self._flaky_repo(_record(), fresh=_record(version=5), conflicts=2)
        with pytest.raises(Conflict):
            self._complete(table, repo)

    def test_credentials_replaced_meanwhile_are_not_overwritten_with_stale_tokens(self, table):
        repo = self._flaky_repo(_record(), fresh=_record(version=5, secret_version="ver-9"))
        with pytest.raises(Conflict):
            self._complete(table, repo)
        assert repo.updates == []


# --- the HTTP client -------------------------------------------------------


class ScriptedHttp:
    def __init__(self, outcome):
        self.outcome = outcome
        self.calls: list[tuple[str, str, dict[str, Any]]] = []

    def __call__(self, url):
        self.url = url
        return self

    def _answer(self, method, path, **kw):
        self.calls.append((method, self.url, kw))
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return HttpResponse(200, {}, self.outcome, 1.0, 1)

    def post(self, path, **kw):
        return self._answer("POST", path, **kw)

    def get(self, path, **kw):
        return self._answer("GET", path, **kw)


def _client(outcome, url_check=lambda url: None):
    http = ScriptedHttp(outcome)
    return HttpOAuthClient(http_factory=http, url_check=url_check), http


EXCHANGE = {
    "token_url": BOX.token_url,
    "client_id": "id",
    "client_secret": "s3cret",
    "code": "c",
    "redirect_uri": REDIRECT,
    "code_verifier": "v" * 64,
}


class TestHttpClient:
    def test_reads_the_grant_and_posts_a_form_with_the_verifier(self):
        client, http = _client(
            '{"access_token":"a","refresh_token":"r","expires_in":3599,"token_type":"bearer"}'
        )
        grant = client.exchange_code(**EXCHANGE)
        assert (grant.access_token, grant.refresh_token, grant.expires_in) == ("a", "r", 3599)
        method, url, kw = http.calls[0]
        assert (method, url) == ("POST", BOX.token_url)
        assert "code_verifier=" + "v" * 64 in kw["data"]
        assert "grant_type=authorization_code" in kw["data"]

    @pytest.mark.parametrize(
        "body", ['{"refresh_token":"r","expires_in":60}', '{"access_token":"a"}', "[]", "not json"]
    )
    def test_an_unusable_answer_is_an_error_not_a_guessed_expiry(self, body):
        client, _ = _client(body)
        with pytest.raises(OAuthProviderError) as caught:
            client.exchange_code(**EXCHANGE)
        assert caught.value.refused is False

    def test_the_provider_saying_no_is_a_refusal(self):
        error = HttpBadRequestError(
            "bad", response_body='{"error":"invalid_grant","error_description":"x"}'
        )
        client, _ = _client(error)
        with pytest.raises(OAuthProviderError) as caught:
            client.exchange_code(**EXCHANGE)
        assert caught.value.refused is True
        assert "invalid_grant" not in str(caught.value)

    def test_an_unreachable_provider_is_not_a_refusal(self):
        client, _ = _client(HttpNetworkError("down"))
        with pytest.raises(OAuthProviderError) as caught:
            client.exchange_code(**EXCHANGE)
        assert caught.value.refused is False

    def test_a_non_public_token_url_is_never_called(self):
        from domain.validation import InvalidTokenUrlError

        def deny(url):
            raise InvalidTokenUrlError("non-public")

        client, http = _client("{}", url_check=deny)
        with pytest.raises(OAuthProviderError):
            client.exchange_code(**{**EXCHANGE, "token_url": "https://169.254.169.254/token"})
        assert http.calls == []

    def test_the_http_client_does_not_follow_redirects(self):
        from infra.oauth_client import _http_client

        assert _http_client("https://example.com")._config.follow_redirects is False

    def test_fetch_account_sends_the_bearer_token(self):
        client, http = _client('{"id":"1","login":"u@example.com"}')
        assert (
            client.fetch_account(url=BOX.account_url, access_token="tok")["login"]
            == "u@example.com"
        )
        assert http.calls[0][2]["headers"]["Authorization"] == "Bearer tok"


def test_scheduler_lead_is_longer_than_the_schedule_period():
    # The scheduler runs every 5 minutes; a lead at or under that could miss a token.
    assert TOKEN_REFRESH_LEAD_SECONDS > 5 * 60


class TestAnOlderIntegrationGetsTheCurrentScopes:
    """An integration made when Box sign-in asked for ``root_readonly`` (which cannot
    download) gets the provider's current scopes by reconnecting."""

    OLD = {**BOX_SECRET, "scopes": "root_readonly manage_webhook"}

    def test_the_sign_in_asks_for_the_providers_scopes_not_the_stored_ones(self, table):
        service, *_ = _service(table, secret=dict(self.OLD))
        _, q = _start(service)
        assert q["scope"] == ["root_readwrite manage_webhook"]

    def test_a_finished_sign_in_stores_the_scopes_it_asked_for(self, table):
        service, _repo, secrets, _client, _published = _service(table, secret=dict(self.OLD))
        _, q = _start(service)
        service.complete(Ctx(), "the-code", q["state"][0], now=NOW)
        assert secrets.written[0]["scopes"] == "root_readwrite manage_webhook"

    def test_an_unknown_provider_keeps_the_scopes_it_stored(self, table):
        secret = {**BOX_SECRET, "scopes": "files.read"}
        service, *_ = _service(table, record=_record(provider="other"), secret=secret)
        _, q = _start(service)
        assert q["scope"] == ["files.read"]
