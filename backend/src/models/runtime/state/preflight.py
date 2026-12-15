"""Hub preflights and the Hub import token record.

A Hub install is two steps. ``POST /models/runtime/preflights`` starts ``modelctl-preflight``,
whose staging build (``VET_ONLY``) is the only thing that calls the Hub. Its trusted finalizer
stores one immutable :class:`Preflight`. The install or upgrade then names that preflight, and
the API consumes it once (:func:`check_preflight_use`) before creating anything.

A preflight is bound to everything that decided its result (:class:`PreflightBinding`): the
operation and target installation, the source key, the commit, the profile, the variant, the
catalog entry it was vetted against and the rules version. A call whose inputs differ in any of
these is refused rather than silently re-vetted.

Pure: no AWS imports. The table adapter stores and conditionally updates these items.
"""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timedelta
from typing import Any, Literal

from pydantic import Field, model_validator

from shared_utilities.models import InternalModel

from ..errors import ErrorCode, PreflightError
from .clock import UtcDateTime
from .enums import HubTokenStatus, PreflightStatus
from .identity import is_ulid, ulid_created_at

__all__ = [
    "ADMIN_IMPORT_DIGEST",
    "HUB_RULES_VERSION",
    "PREFLIGHT_RETENTION",
    "PREFLIGHT_TTL",
    "HubPackage",
    "HubTokenRecord",
    "Preflight",
    "PreflightBinding",
    "PreflightUse",
    "catalog_entry_digest",
    "check_preflight_use",
]

#: Must equal ``scripts/model_runtime/hub_vetting.py`` ``RULES_VERSION`` (a test pins them):
#: a preflight vetted under other rules is refused.
HUB_RULES_VERSION = "2"
#: A result is usable for one hour after it was started.
PREFLIGHT_TTL = timedelta(hours=1)
#: Kept for audit after expiry, then deleted by the table TTL.
PREFLIGHT_RETENTION = timedelta(days=7)
#: The catalog digest of an admin import, which has no catalog entry.
ADMIN_IMPORT_DIGEST = "admin-import"

#: Binding fields that, when they differ, mean the inputs changed after the preflight.
_DRIFT_FIELDS = ("repo", "revision", "profile", "variant", "catalog_digest", "rules_version")


def catalog_entry_digest(entry: dict[str, Any]) -> str:
    """SHA-256 of one catalog ``import:`` entry in canonical JSON (the "catalog revision").

    A catalog MR that changes anything about the entry (a file hash, the license, the trust
    evidence) changes this digest, so a preflight vetted against the old entry is refused.
    """
    raw = json.dumps(entry, sort_keys=True, separators=(",", ":"), default=str)
    return "sha256:" + hashlib.sha256(raw.encode("utf-8")).hexdigest()


class PreflightBinding(InternalModel):
    """What a preflight result is valid for."""

    operation: Literal["install", "upgrade"]
    #: Required for an upgrade; absent for a first install.
    installation_id: str | None = None
    source_key: str
    repo: str
    revision: str
    profile: str
    variant: str
    catalog_digest: str
    rules_version: str
    admin_import: bool = False

    @model_validator(mode="after")
    def _shape(self) -> PreflightBinding:
        if (self.operation == "upgrade") != (self.installation_id is not None):
            raise ValueError("an upgrade preflight names its installation; an install does not")
        if self.admin_import != (self.catalog_digest == ADMIN_IMPORT_DIGEST):
            raise ValueError("an admin import, and only one, has no catalog digest")
        return self


class Preflight(InternalModel):
    """``PK = PREFLIGHT#<preflightId>, SK = PREFLIGHT``: immutable apart from finish and use.

    ``result`` is the redacted vetting outcome the staging build wrote: selected files with
    their hashes, license, gating, fit and refusals (each with its rule and, where there is
    something to do, a ``help`` block). It never holds the token or any token metadata beyond
    ``token_used``.
    """

    preflight_id: str
    binding: PreflightBinding
    status: PreflightStatus
    run_id: str
    #: Whether the build was given the deployment Hub import token (a ``valid`` one only).
    token_used: bool
    result: dict[str, Any] = Field(default_factory=dict)
    error_code: str | None = None
    message: str | None = None
    started_by: str
    created_at: UtcDateTime
    finished_at: UtcDateTime | None = None
    expires_at: UtcDateTime
    consumed_by: str | None = None
    consumed_at: UtcDateTime | None = None
    #: DynamoDB TTL (epoch seconds) = ``expires_at`` + 7 days.
    ttl: int

    @model_validator(mode="after")
    def _check(self) -> Preflight:
        if not is_ulid(self.preflight_id):
            raise ValueError("preflight_id is a ULID")
        if self.status == PreflightStatus.EXPIRED:
            raise ValueError("expired is derived at read time and never stored")
        if self.expires_at != self.created_at + PREFLIGHT_TTL:
            raise ValueError("expires_at is created_at + 1h")
        if self.ttl != int((self.expires_at + PREFLIGHT_RETENTION).timestamp()):
            raise ValueError("ttl is expires_at + 7 days")
        if self.status in (PreflightStatus.FAILED, PreflightStatus.REFUSED) and not self.error_code:
            raise ValueError("a failed or refused preflight records its error_code")
        if (self.status == PreflightStatus.CONSUMED) != (self.consumed_by is not None):
            raise ValueError("a consumed preflight, and only one, names its consuming key")
        return self

    def status_at(self, now: datetime) -> PreflightStatus:
        """``expired`` from ``expires_at`` on, unless already consumed."""
        if self.status != PreflightStatus.CONSUMED and now >= self.expires_at:
            return PreflightStatus.EXPIRED
        return self.status


class PreflightUse(InternalModel):
    preflight: Preflight
    #: The consuming key's own retry: the install already happened; replay its result.
    replay: bool = False


def _missing(preflight_id: str, now: datetime) -> PreflightError:
    if is_ulid(preflight_id) and now - ulid_created_at(preflight_id) > PREFLIGHT_TTL:
        return PreflightError(
            ErrorCode.PREFLIGHT_EXPIRED, f"preflight {preflight_id} has expired; run it again"
        )
    return PreflightError(ErrorCode.PREFLIGHT_NOT_FOUND, f"no preflight {preflight_id}")


def check_preflight_use(
    preflight: Preflight | None,
    *,
    preflight_id: str,
    current: PreflightBinding,
    idempotency_key: str,
    now: datetime,
) -> PreflightUse:
    """Decide whether an install or upgrade may consume ``preflight``.

    ``current`` is the binding the call computes from its own inputs and today's catalog.
    First failing check wins:

    1. no item: ``PREFLIGHT_EXPIRED`` for a ULID older than one hour, else ``PREFLIGHT_NOT_FOUND``;
    2. ``PREFLIGHT_MISMATCH`` for another operation, installation or source key;
    3. consumed: the consuming key's retry is a replay; any other key ``PREFLIGHT_CONSUMED``;
    4. ``PREFLIGHT_EXPIRED`` from ``expires_at`` on;
    5. ``PREFLIGHT_NOT_PASSED`` while running, or when it was refused or failed;
    6. ``PREFLIGHT_MISMATCH`` when the commit, profile, variant, catalog entry or rules changed.
    """
    if preflight is None or preflight.preflight_id != preflight_id:
        raise _missing(preflight_id, now)
    bound = preflight.binding
    for name in ("operation", "installation_id", "source_key"):
        if getattr(bound, name) != getattr(current, name):
            raise PreflightError(
                ErrorCode.PREFLIGHT_MISMATCH,
                f"preflight {preflight_id} is for {bound.operation} of {bound.source_key}"
                + (f" on {bound.installation_id}" if bound.installation_id else ""),
            )
    if preflight.status == PreflightStatus.CONSUMED:
        if preflight.consumed_by == idempotency_key:
            return PreflightUse(preflight=preflight, replay=True)
        raise PreflightError(
            ErrorCode.PREFLIGHT_CONSUMED, f"preflight {preflight_id} was already used"
        )
    if preflight.status_at(now) == PreflightStatus.EXPIRED:
        raise PreflightError(
            ErrorCode.PREFLIGHT_EXPIRED, f"preflight {preflight_id} has expired; run it again"
        )
    if preflight.status != PreflightStatus.PASSED:
        detail = preflight.message or preflight.error_code or preflight.status.value
        raise PreflightError(
            ErrorCode.PREFLIGHT_NOT_PASSED,
            f"preflight {preflight_id} is {preflight.status.value}: {detail}",
        )
    drift = [n for n in _DRIFT_FIELDS if getattr(bound, n) != getattr(current, n)]
    if drift:
        raise PreflightError(
            ErrorCode.PREFLIGHT_MISMATCH,
            f"preflight {preflight_id} no longer matches: {', '.join(drift)} changed; run it again",
        )
    return PreflightUse(preflight=preflight)


class HubTokenRecord(InternalModel):
    """``PK = PLATFORM#HUBTOKEN, SK = HUBTOKEN``: the token's state, never the token.

    ``run_id`` is the ``TOKEN_CHECK`` run that decides the state; the finalizer writes only
    when its run is still the current one, so an older check cannot overwrite a newer token.
    """

    status: HubTokenStatus
    run_id: str | None = None
    reason: str | None = None
    #: Non-secret facts the check recorded (fine-grained, gated read), for the operator.
    facts: dict[str, Any] = Field(default_factory=dict)
    updated_by: str
    updated_at: UtcDateTime
    checked_at: UtcDateTime | None = None

    @model_validator(mode="after")
    def _check(self) -> HubTokenRecord:
        if self.status == HubTokenStatus.PENDING and not self.run_id:
            raise ValueError("a pending token names the check that decides it")
        if self.status == HubTokenStatus.INVALID and not self.reason:
            raise ValueError("an invalid token records why")
        return self


class HubPackage(InternalModel):
    """``PK = HUBPKG#<sourceKeyHash>, SK = VERSION#<commit>``: one generated package.

    Immutable. Written by the install or upgrade transaction that consumed the preflight it
    was generated from; a second write is accepted only with the same manifest digest.
    """

    source_key: str
    version: str
    manifest: dict[str, Any]
    manifest_digest: str
    preflight_id: str
    #: ``unreviewed`` for an admin import; ``reviewed``/``tested`` from the catalog entry.
    trust: str
    admin_import: bool
    #: The repository is gated: staging needs the Hub import token.
    gated: bool = False
    #: The installation this package was written for; the next install of the same commit
    #: reads it to reuse that installation's ArtifactSet.
    installation_id: str | None = None
    created_by: str
    created_at: UtcDateTime
