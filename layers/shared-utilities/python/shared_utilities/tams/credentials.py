"""TAMS integration credentials: parsing a secret and the write-credential rules.

One home for what a TAMS integration's secret must hold and what a write integration
may be, so the connector worker (which refuses a bad one at cut time) and the
integrations service's connection probe (which refuses it when it is set) cannot drift.
Nothing here does I/O, and no error message carries a credential value.
"""

from __future__ import annotations

import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any, Literal
from urllib.parse import urlsplit

from shared_utilities.tams.http import TamsHttpClientConfig

READ_SCOPES = frozenset({"tams-api/read"})
WRITE_SCOPES = frozenset({"tams-api/read", "tams-api/write", "tams-api/delete"})
#: What a write integration needs to register and repair the store's webhook: the store
#: answers ``POST /service/webhooks`` to ``write`` and the reads, ``PUT`` and ``DELETE`` on
#: one webhook to ``read``. Delete is not needed, so webhook mode does not ask for it.
WEBHOOK_SCOPES = frozenset({"tams-api/read", "tams-api/write"})
ADMIN_SCOPE = "tams-api/admin"

ScopeProblem = Literal["scope_missing", "admin_granted"]
WriteCredentialPurpose = Literal["write", "webhook"]

_PURPOSE_SCOPES: Mapping[str, frozenset[str]] = {
    "write": WRITE_SCOPES,
    "webhook": WEBHOOK_SCOPES,
}


class TamsCredentialsError(ValueError):
    """The secret lacks a field or holds an unusable one; ``field`` names it, never its value."""

    def __init__(self, field: str) -> None:
        super().__init__(f"the TAMS credential has no usable {field}")
        self.field = field


def _scope_string(value: Any) -> str:
    items = value if isinstance(value, list) else [value or ""]
    return " ".join(
        token for item in items for token in re.split(r"[\s,]+", str(item).strip()) if token
    )


def tams_config_from_credentials(credentials: Mapping[str, Any]) -> TamsHttpClientConfig:
    """Parse a TAMS integration secret (``endpoint``, ``tokenUrl``, ``clientId``,
    ``clientSecret``, ``scopes`` as a list or a space- or comma-separated string)."""
    if not isinstance(credentials, Mapping):
        raise TamsCredentialsError("credential")
    values: dict[str, str] = {}
    for key in ("endpoint", "tokenUrl", "clientId", "clientSecret"):
        raw = credentials.get(key)
        if not isinstance(raw, str) or not raw.strip():
            raise TamsCredentialsError(key)
        values[key] = raw.strip()
    scope = _scope_string(credentials.get("scopes"))
    if not scope:
        raise TamsCredentialsError("scopes")
    # Validate each field on its own so the error names the bad one.
    for key, url in (("endpoint", values["endpoint"]), ("tokenUrl", values["tokenUrl"])):
        parsed = urlsplit(url)
        try:
            _ = parsed.port
        except ValueError as exc:
            raise TamsCredentialsError(key) from exc
        if (
            parsed.scheme != "https"
            or not parsed.hostname
            or parsed.username is not None
            or parsed.password is not None
            or parsed.query
            or parsed.fragment
        ):
            raise TamsCredentialsError(key)
    return TamsHttpClientConfig(
        endpoint=values["endpoint"].rstrip("/"),
        token_url=values["tokenUrl"],
        client_id=values["clientId"],
        client_secret=values["clientSecret"],
        scope=scope,
    )


def store_host(endpoint: str) -> str:
    """The store token of a TAMS API: its host name, lower-cased."""
    host = urlsplit(endpoint).hostname
    if not host:
        raise ValueError("the TAMS endpoint has no host")
    return host.lower()


def scope_problem(
    scopes: Iterable[str], *, required: frozenset[str], forbid_admin: bool
) -> ScopeProblem | None:
    """``admin_granted`` when admin is forbidden and held, ``scope_missing`` when a required
    scope is absent, else ``None``. Admin is reported first: it is the worse problem."""
    held = frozenset(scopes)
    if forbid_admin and ADMIN_SCOPE in held:
        return "admin_granted"
    if not held >= required:
        return "scope_missing"
    return None


@dataclass(frozen=True, slots=True)
class WriteCredentialProblem:
    """Why a credential cannot be a write integration for a given read store."""

    kind: Literal["different_store", "scope_missing", "admin_granted"]


def write_credential_problem(
    config: TamsHttpClientConfig,
    *,
    read_endpoint: str,
    purpose: WriteCredentialPurpose = "write",
) -> WriteCredentialProblem | None:
    """The write-integration rules: the same store host as the read integration, and the
    purpose's scopes without admin. ``write`` (cut writeback, the default) needs read,
    write and delete; ``webhook`` (registering the store webhook) needs read and write.
    A write-only token cannot read the Flow it appends to, and an admin token could do
    far more than a writer ever needs."""
    if purpose not in _PURPOSE_SCOPES:
        raise ValueError(f"unknown write-credential purpose: {purpose!r}")
    try:
        same_store = store_host(config.endpoint) == store_host(read_endpoint)
    except ValueError:
        same_store = False
    if not same_store:
        return WriteCredentialProblem("different_store")
    problem = scope_problem(
        (token for token in str(config.scope or "").split() if token),
        required=_PURPOSE_SCOPES[purpose],
        forbid_admin=True,
    )
    return WriteCredentialProblem(problem) if problem else None
