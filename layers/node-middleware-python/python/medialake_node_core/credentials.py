"""A node's API keys: bound at deploy, read on first use, never written anywhere.

## The contract with the deploy step

For every ``integration_reference`` field a node declares and a user bound, the
pipelines deploy step resolves the chosen integration through the Integration Service,
grants the node's function ``secretsmanager:GetSecretValue`` on exactly that secret, and
sets ONE environment variable on the node's Lambda::

    ML_NODE_INTEGRATIONS = {
      "<field>": {
        "integrationId": "...",
        "secretArn": "arn:aws:secretsmanager:...",
        "authMethod": "api_key",
        "provider": "api-data-gov",
        "hosts": ["api.si.edu"]
      }
    }

ARNs only — the environment never holds a value. An unbound optional field is absent.

## What a node does

    cred = ctx.credentials.optional("smithsonianIntegration")   # None when unbound
    if cred is not None:
        resp = ctx.external_http.get(url, auth=cred.as_header("X-Api-Key"))

    cred = ctx.credentials.require("integration")   # NodeCredentialError when unbound

An OAuth 2.0 client-credentials integration is used the same way, with
``auth=cred.as_oauth2()``: :mod:`~medialake_node_core.oauth2` exchanges the client id
and secret for an access token at the integration's ``tokenUrl`` on first use, caches
it until shortly before it expires, and sends it as ``Authorization: Bearer``.

Nothing else: no Secrets Manager client, no env-var names, no JSON shapes. A value is
fetched lazily, on first use, so an optional provider the run never reaches costs
nothing, and cached per warm container for ``NODE_SECRET_CACHE_TTL_SECONDS`` (15 min).
Every value is registered with the invocation's :mod:`~medialake_node_core.redaction`
redactor the moment it is read — on a cache hit too — so it is scrubbed from every sink.

## Rotation

The Integration Service rotates a key by writing a new ``AWSCURRENT`` version of the
SAME secret, so the grant keeps working and no redeploy is needed. Only ``AWSCURRENT`` is
ever read. A warm container may still hold the previous value for up to the cache TTL;
:meth:`CredentialStore.refresh` re-reads the secret and reports whether its
``VersionId`` changed, which :mod:`~medialake_node_core.external_http` uses to retry a
request once when a provider rejects a key that has just been rotated.

"""

from __future__ import annotations

import base64
import json
import os
import threading
import time
import urllib.parse
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import Any

from medialake_node_core import redaction
from medialake_node_core.errors import NodeCredentialError

__all__ = [
    "ENV_VAR",
    "Auth",
    "Binding",
    "Credential",
    "CredentialStore",
    "OAuthClient",
    "clear_credential_cache",
]

#: The environment variable the deploy step sets. See the module doc.
ENV_VAR = "ML_NODE_INTEGRATIONS"

#: Auth methods a node credential may use, and the JSON key holding the secret.
_SECRET_KEY_BY_METHOD = {
    "api_key": "apiKey",
    "opaque": "value",
    "basic_auth": "password",
    "oauth2_client_credentials": "clientSecret",
}
_OAUTH2_CLIENT_CREDENTIALS = "oauth2_client_credentials"

_DEFAULT_TTL_SECONDS = 15 * 60

#: IAM is eventually consistent: a grant written by a deploy can take seconds to be
#: honoured, and the first run after a deploy is exactly when that happens.
_ACCESS_DENIED_BACKOFF = (1.0, 2.0, 3.0)


def _ttl_seconds() -> float:
    raw = os.environ.get("NODE_SECRET_CACHE_TTL_SECONDS")
    try:
        return max(float(raw), 0.0) if raw not in (None, "") else float(_DEFAULT_TTL_SECONDS)
    except ValueError:
        return float(_DEFAULT_TTL_SECONDS)


@dataclass(frozen=True)
class Binding:
    """One bound field, as the deploy step described it. ARNs and ids only."""

    field: str
    integration_id: str
    secret_arn: str
    auth_method: str
    provider: str
    hosts: tuple[str, ...]
    #: The deploy step bound it to no host (a node-type-scoped field whose
    #: integration names none): it may go to any host ``external_http`` allows.
    any_host: bool = False

    @classmethod
    def from_env(cls, field_name: str, raw: Any) -> Binding:
        if not isinstance(raw, dict):
            raise ValueError(f"binding for {field_name!r} is not an object")
        arn = str(raw.get("secretArn") or "").strip()
        if not arn.startswith("arn:aws:secretsmanager:"):
            raise ValueError(f"binding for {field_name!r} has no secret ARN")
        hosts = raw.get("hosts") or []
        if not isinstance(hosts, list):
            raise ValueError(f"binding for {field_name!r} has malformed hosts")
        return cls(
            field=field_name,
            integration_id=str(raw.get("integrationId") or ""),
            secret_arn=arn,
            auth_method=str(raw.get("authMethod") or "api_key"),
            provider=str(raw.get("provider") or ""),
            hosts=tuple(str(h).strip().casefold() for h in hosts if str(h).strip()),
            any_host=raw.get("anyHost") is True and not hosts,
        )


@dataclass(frozen=True)
class OAuthClient:
    """Where and how an OAuth 2.0 client-credentials secret is exchanged. Not secret."""

    token_url: str
    scopes: tuple[str, ...] = ()
    audience: str = ""

    @property
    def token_host(self) -> str:
        return (urllib.parse.urlsplit(self.token_url).hostname or "").casefold()


class Credential:
    """A usable secret. Opaque: it prints, serialises and pickles as nothing.

    The value is reachable through :attr:`secret` for the rare node that must sign
    something with it, and is already registered for redaction when it is. Everything
    ordinary goes through :meth:`as_header`, :meth:`as_bearer` or :meth:`as_query`,
    which bind the key to the field's declared hosts.
    """

    __slots__ = ("_binding", "_oauth", "_secret", "_username", "_version_id")

    def __init__(
        self,
        binding: Binding,
        secret: str,
        *,
        version_id: str,
        username: str | None = None,
        oauth: OAuthClient | None = None,
    ) -> None:
        self._binding = binding
        self._secret = secret
        self._username = username
        self._version_id = version_id
        self._oauth = oauth

    @property
    def field(self) -> str:
        return self._binding.field

    @property
    def provider(self) -> str:
        return self._binding.provider

    @property
    def integration_id(self) -> str:
        return self._binding.integration_id

    @property
    def auth_method(self) -> str:
        return self._binding.auth_method

    @property
    def hosts(self) -> tuple[str, ...]:
        return self._binding.hosts

    @property
    def any_host(self) -> bool:
        return self._binding.any_host

    @property
    def version_id(self) -> str:
        """The Secrets Manager version this value came from. Metadata, not a secret."""
        return self._version_id

    @property
    def username(self) -> str | None:
        return self._username

    @property
    def secret(self) -> str:
        return self._secret

    @property
    def secret_arn(self) -> str:
        return self._binding.secret_arn

    @property
    def oauth(self) -> OAuthClient | None:
        """The token endpoint, for an ``oauth2_client_credentials`` integration."""
        return self._oauth

    def as_header(self, name: str, prefix: str = "") -> Auth:
        return Auth(self, placement="header", name=name, prefix=prefix)

    def as_bearer(self) -> Auth:
        return Auth(self, placement="header", name="Authorization", prefix="Bearer ")

    def as_basic(self) -> Auth:
        if self._username is None:
            raise NodeCredentialError(f"integration {self.field!r} holds no username")
        return Auth(self, placement="basic", name="Authorization", prefix="Basic ")

    def as_query(self, param: str) -> Auth:
        return Auth(self, placement="query", name=param)

    def as_oauth2(self, name: str = "Authorization", prefix: str = "Bearer ") -> Auth:
        """An access token from the integration's token endpoint, in ``name``."""
        if self._oauth is None:
            raise NodeCredentialError(
                f"integration {self.field!r} is not an OAuth 2.0 client-credentials integration"
            )
        return Auth(self, placement="oauth2", name=name, prefix=prefix)

    def __repr__(self) -> str:
        return (
            f"Credential(field={self.field!r}, provider={self.provider!r}, "
            f"version={self._version_id[:8]!r}, value=<redacted>)"
        )

    __str__ = __repr__

    def __reduce__(self) -> Any:
        raise TypeError("a Credential cannot be serialised")

    def __getstate__(self) -> Any:
        raise TypeError("a Credential cannot be serialised")


class Auth:
    """Where a credential goes on a request, and which hosts it may go to."""

    __slots__ = ("credential", "name", "placement", "prefix", "token")

    def __init__(
        self,
        credential: Credential,
        *,
        placement: str,
        name: str,
        prefix: str = "",
        token: str | None = None,
    ) -> None:
        self.credential = credential
        self.placement = placement
        self.name = name
        self.prefix = prefix
        #: ``oauth2`` only: the access token ``external_http`` obtained for this request.
        self.token = token

    def allows(self, host: str | None) -> bool:
        """Whether this credential may be sent to ``host``.

        A host listed exactly, or under a ``*.domain`` entry (not the apex itself), or
        any host for a binding the deploy step marked ``anyHost``.
        """
        if not host:
            return False
        if self.credential.any_host:
            return True
        name = str(host).casefold()
        for pattern in self.credential.hosts:
            if pattern.startswith("*."):
                if name.endswith(pattern[1:]) and name != pattern[2:]:
                    return True
            elif name == pattern:
                return True
        return False

    def header(self) -> tuple[str, str] | None:
        if self.placement == "header":
            return self.name, f"{self.prefix}{self.credential.secret}"
        if self.placement == "basic":
            raw = f"{self.credential.username}:{self.credential.secret}".encode()
            return self.name, f"{self.prefix}{base64.b64encode(raw).decode('ascii')}"
        if self.placement == "oauth2":
            if not self.token:
                # external_http fills it in; sending the client secret instead would leak it.
                raise NodeCredentialError(
                    f"integration {self.credential.field!r}: no access token was obtained"
                )
            return self.name, f"{self.prefix}{self.token}"
        return None

    def query(self) -> tuple[str, str] | None:
        if self.placement == "query":
            return self.name, self.credential.secret
        return None

    def form(self) -> list[tuple[str, str]] | None:
        """``post`` only: the client id and secret, appended to a form-encoded body.

        Added at the send, after the check that nothing else carries a secret, like
        a header or query credential (OAuth 2.0 ``client_secret_post``).
        """
        if self.placement == "post":
            return [
                ("client_id", self.credential.username or ""),
                ("client_secret", self.credential.secret),
            ]
        return None

    def with_credential(self, credential: Credential) -> Auth:
        """The same placement for another value of the credential. A token is dropped:
        it was issued for the old value."""
        return Auth(credential, placement=self.placement, name=self.name, prefix=self.prefix)

    def with_token(self, token: str) -> Auth:
        return Auth(
            self.credential,
            placement=self.placement,
            name=self.name,
            prefix=self.prefix,
            token=token,
        )

    def __repr__(self) -> str:
        return f"Auth({self.placement}:{self.name}, field={self.credential.field!r})"


# ---------------------------------------------------------------------------
# Warm-container cache
# ---------------------------------------------------------------------------

#: ``{secret_arn: (credential, expires_at)}`` — process-local, so it never crosses
#: tenants any more than the container does (a node Lambda belongs to one pipeline).
_CACHE: dict[str, tuple[Credential, float]] = {}
_CACHE_LOCK = threading.Lock()


def clear_credential_cache() -> None:
    with _CACHE_LOCK:
        _CACHE.clear()


class CredentialStore:
    """``ctx.credentials`` — the node's bound credentials."""

    def __init__(
        self,
        *,
        env: Mapping[str, str] | None = None,
        secrets_client: Any = None,
        sleep: Callable[[float], None] | None = None,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self._env = os.environ if env is None else env
        self._client = secrets_client
        self._sleep = sleep or time.sleep
        self._clock = clock or time.monotonic
        self._bindings: dict[str, Binding] | None = None
        self._binding_error: str | None = None
        self._used: dict[str, dict[str, str]] = {}

    # -- bindings ---------------------------------------------------------

    def _load_bindings(self) -> dict[str, Binding]:
        if self._bindings is not None:
            return self._bindings
        raw = self._env.get(ENV_VAR, "")
        bindings: dict[str, Binding] = {}
        if raw:
            try:
                parsed = json.loads(raw)
                if not isinstance(parsed, dict):
                    raise ValueError("not an object")
                for field_name, value in parsed.items():
                    bindings[str(field_name)] = Binding.from_env(str(field_name), value)
            except ValueError as exc:
                self._binding_error = f"this node's integration bindings are malformed ({exc})"
                bindings = {}
        self._bindings = bindings
        return bindings

    def bound(self, field_name: str) -> bool:
        return field_name in self._load_bindings()

    @property
    def fields(self) -> tuple[str, ...]:
        return tuple(self._load_bindings())

    @property
    def used(self) -> list[dict[str, str]]:
        """``[{field, integration_id, version_id}]`` for every credential this run read.

        Reported on ``NodeRunCompleted.integrations_used``. Identifiers only.
        """
        return list(self._used.values())

    # -- access -----------------------------------------------------------

    def optional(self, field_name: str) -> Credential | None:
        """The credential, or ``None`` when the field is unbound.

        Raises :class:`NodeCredentialError` when a binding EXISTS but cannot be read —
        a broken binding is not the same as no binding, and a caller that treats the
        two alike reports a revoked key as "not configured".
        """
        binding = self._binding(field_name, required=False)
        return None if binding is None else self._get(binding)

    def require(self, field_name: str) -> Credential:
        binding = self._binding(field_name, required=True)
        assert binding is not None  # _binding raises when required
        return self._get(binding)

    def refresh(self, credential: Credential) -> Credential | None:
        """Re-read ``credential``'s secret. The new credential if its version changed."""
        binding = self._load_bindings().get(credential.field)
        if binding is None:
            return None
        fresh = self._get(binding, force=True)
        return fresh if fresh.version_id != credential.version_id else None

    def latest(self, credential: Credential) -> Credential:
        """The newest value already known for ``credential``'s field — never a fetch.

        After one request has found a key rotated (:meth:`refresh`), a node still
        holding the old :class:`Auth` gets the new value on its next request instead
        of being rejected and retried all over again.
        """
        binding = self._load_bindings().get(credential.field)
        if binding is None:
            return credential
        with _CACHE_LOCK:
            entry = _CACHE.get(binding.secret_arn)
        if entry is None or entry[0].field != credential.field:
            return credential
        cached = entry[0]
        if cached.version_id == credential.version_id:
            return credential
        self._register(cached)
        return cached

    # -- internals --------------------------------------------------------

    def _binding(self, field_name: str, *, required: bool) -> Binding | None:
        bindings = self._load_bindings()
        if self._binding_error:
            raise NodeCredentialError(self._binding_error)
        binding = bindings.get(field_name)
        if binding is None and required:
            raise NodeCredentialError(
                f"integration {field_name!r} is not configured for this node — choose one "
                "in the node's settings and redeploy the pipeline"
            )
        return binding

    def _client_or_default(self) -> Any:
        if self._client is None:
            import boto3  # only when a credential is actually used

            self._client = boto3.client("secretsmanager")
        return self._client

    def _get(self, binding: Binding, *, force: bool = False) -> Credential:
        now = self._clock()
        if not force:
            with _CACHE_LOCK:
                entry = _CACHE.get(binding.secret_arn)
            if entry is not None and entry[1] > now and entry[0].field == binding.field:
                credential = entry[0]
                self._register(credential)
                return credential
        credential = self._fetch(binding)
        ttl = _ttl_seconds()
        if ttl > 0:
            with _CACHE_LOCK:
                _CACHE[binding.secret_arn] = (credential, now + ttl)
        self._register(credential)
        return credential

    def _register(self, credential: Credential) -> None:
        red = redaction.current()
        if red is not None:
            red.register(credential.secret, label=credential.field)
            if credential.username is not None:
                raw = f"{credential.username}:{credential.secret}".encode()
                red.register(base64.b64encode(raw).decode("ascii"), label=credential.field)
        self._used[credential.field] = {
            "field": credential.field,
            "integration_id": credential.integration_id,
            "version_id": credential.version_id,
        }

    def _fetch(self, binding: Binding) -> Credential:
        label = f"integration {binding.field!r} ({binding.integration_id or 'unknown id'})"
        response: dict[str, Any] | None = None
        for attempt in range(len(_ACCESS_DENIED_BACKOFF) + 1):
            try:
                response = self._client_or_default().get_secret_value(
                    SecretId=binding.secret_arn, VersionStage="AWSCURRENT"
                )
                break
            except Exception as exc:  # mapped below; the value is never in it
                code = _error_code(exc)
                if code == "AccessDeniedException" and attempt < len(_ACCESS_DENIED_BACKOFF):
                    self._sleep(_ACCESS_DENIED_BACKOFF[attempt])
                    continue
                raise NodeCredentialError(_fetch_failure(label, code)) from None
        assert response is not None  # the loop breaks or raises
        secret_string = response.get("SecretString")
        if not isinstance(secret_string, str) or not secret_string.strip():
            raise NodeCredentialError(f"{label} holds no value")
        secret, username, oauth = _parse(binding.auth_method, secret_string, label)
        if len(secret) < redaction.MIN_SECRET_LENGTH:
            raise NodeCredentialError(
                f"{label} holds a value shorter than {redaction.MIN_SECRET_LENGTH} characters, "
                "which cannot be handled safely"
            )
        return Credential(
            binding,
            secret,
            version_id=str(response.get("VersionId") or ""),
            username=username,
            oauth=oauth,
        )


def _error_code(exc: BaseException) -> str:
    response = getattr(exc, "response", None)
    if isinstance(response, dict):
        code = (response.get("Error") or {}).get("Code")
        if isinstance(code, str):
            return code
    return type(exc).__name__


def _fetch_failure(label: str, code: str) -> str:
    if code == "AccessDeniedException":
        return (
            f"{label} could not be read: access denied. The pipeline may need redeploying "
            "after its integrations changed"
        )
    if code == "ResourceNotFoundException":
        return f"{label} no longer exists"
    if code == "InvalidRequestException":
        return f"{label} has been deleted"
    if code == "DecryptionFailure":
        return f"{label} could not be decrypted"
    return f"{label} could not be read ({code})"


def _parse(
    auth_method: str, secret_string: str, label: str
) -> tuple[str, str | None, OAuthClient | None]:
    """``(secret, username, oauth)`` from a stored secret, per the Integration Service's
    shapes. For OAuth 2.0 client credentials the username is the client id."""
    key = _SECRET_KEY_BY_METHOD.get(auth_method)
    if key is None:
        raise NodeCredentialError(
            f"{label} uses auth method {auth_method!r}, which pipeline nodes do not support yet"
        )
    text = secret_string.strip()
    parsed: Any = None
    if text.startswith("{"):
        try:
            parsed = json.loads(text)
        except ValueError:
            parsed = None
    if isinstance(parsed, dict):
        value = parsed.get(key)
        if not isinstance(value, str) or not value.strip():
            raise NodeCredentialError(f"{label} is missing its {key!r} value")
        username = None
        if auth_method == "basic_auth":
            username = str(parsed.get("username") or "")
            if not username:
                raise NodeCredentialError(f"{label} is missing its 'username' value")
        if auth_method == _OAUTH2_CLIENT_CREDENTIALS:
            return value.strip(), *_oauth_client(parsed, label)
        return value.strip(), username, None
    if auth_method in ("basic_auth", _OAUTH2_CLIENT_CREDENTIALS):
        raise NodeCredentialError(f"{label} is not a {auth_method} credential")
    # A bare string — a secret created outside the Integration Service's schemas.
    return text, None, None


def _oauth_client(parsed: Mapping[str, Any], label: str) -> tuple[str, OAuthClient]:
    """``(client_id, OAuthClient)`` from a client-credentials secret."""
    client_id = str(parsed.get("clientId") or "").strip()
    if not client_id:
        raise NodeCredentialError(f"{label} is missing its 'clientId' value")
    token_url = str(parsed.get("tokenUrl") or "").strip()
    if not token_url.startswith("https://") or not urllib.parse.urlsplit(token_url).hostname:
        raise NodeCredentialError(f"{label} has no https 'tokenUrl'")
    raw_scopes = parsed.get("scopes") or []
    if isinstance(raw_scopes, str):
        raw_scopes = raw_scopes.replace(",", " ").split()
    scopes = tuple(str(s).strip() for s in raw_scopes if str(s).strip())
    audience = str(parsed.get("audience") or "").strip()
    return client_id, OAuthClient(token_url=token_url, scopes=scopes, audience=audience)
