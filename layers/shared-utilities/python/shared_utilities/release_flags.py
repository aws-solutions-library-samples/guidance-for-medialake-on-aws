"""Release flags: one list, one value per flag, the same for every tenant.

A release flag turns a whole feature on or off for the deployment, lives for weeks, and is
deleted once the feature is released (see ``openwiki/how-to/release-flags.md``). The list is
``contracts/release-flags/flags.json``; :data:`RELEASE_FLAGS` below mirrors it and a layer test
fails on any drift. A platform admin stores a value per flag in the ``release_flags`` map of the
system settings row (Config service). Only flags an admin has set are stored.

Which value wins
    1. The stored value, if a platform admin set one.
    2. The catalog default. The fallback always comes from the catalog, never from a value
       passed at a call site.

What lives here
    * the catalog mirror (:class:`ReleaseFlag`, :data:`RELEASE_FLAGS`);
    * pure functions the Config routes use: :func:`resolve_flags` (stored values against the
      catalog, in OFREP shape), :func:`ofrep_body` and :func:`etag_for`;
    * :class:`ReleaseFlagReader`, the 60 second cache with last-good fallback;
    * an OpenFeature provider over the reader, :func:`configure_release_flags` and
      :func:`release_flag_enabled`, which is what a service calls;
    * :func:`signed_ofrep_fetch`, how a service other than Config gets the OFREP body.

Imports. Standard library only at import time. ``openfeature`` and ``botocore`` are imported
inside the functions that need them, so a Lambda that never reads a flag pays nothing and a
missing package cannot break an import.

The custom authorizer is bundled alone and reads no release flags: it must not import this
module.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sys
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from openfeature.provider import AbstractProvider

__all__ = [
    "CACHE_TTL_SECONDS",
    "ERROR_TTL_SECONDS",
    "FETCH_TIMEOUT_SECONDS",
    "OFREP_PATH",
    "OPENFEATURE_DOMAIN",
    "READ_FAILED_METRIC",
    "READ_FAILED_NAMESPACE",
    "RELEASE_FLAGS",
    "RELEASE_FLAGS_READER_SERVICE",
    "FlagReading",
    "ReleaseFlag",
    "ReleaseFlagReader",
    "configure_release_flags",
    "etag_for",
    "ofrep_body",
    "release_flag_enabled",
    "resolve_flags",
    "signed_ofrep_fetch",
]

logger = logging.getLogger(__name__)

#: The OpenFeature domain the provider is registered under.
OPENFEATURE_DOMAIN = "release-flags"
#: Route 2.1 of the contract, below the Config service path.
OFREP_PATH = "ofrep/v1/evaluate/flags"

CACHE_TTL_SECONDS = 60.0
ERROR_TTL_SECONDS = 5.0
FETCH_TIMEOUT_SECONDS = 5

#: The CloudWatch metric a failed read is counted on (an EMF log line). The platform alarm
#: in ``infra/stacks/data_plane_stack.py`` watches it; an infra test pins the two spellings.
READ_FAILED_NAMESPACE = "MediaLake/ReleaseFlags"
READ_FAILED_METRIC = "ReadFailed"

#: The identity a signed flag read is made as (``X-Source-Service``). The deploy binds
#: every role in a stack that deploys after the API to it
#: (``infra/constants/_services/service_identity.py``), and the authorizer lets it call
#: the flag read and nothing else. An infra test pins the three spellings.
RELEASE_FLAGS_READER_SERVICE = "release-flags-reader"


def _emit_read_failed() -> None:
    """Count one failed read as a CloudWatch metric via an EMF log line. Never raises.

    A failed read answers the catalog default and tells the caller nothing, so without a
    count a service that cannot read flags looks exactly like one whose flags are all at
    their defaults. Two series: the undimensioned one is what the platform alarm watches
    (an alarm needs one exact dimension set, and "any service" has none); ``Service`` says
    which caller, afterwards.
    """
    try:
        service = (
            os.environ.get("POWERTOOLS_SERVICE_NAME")
            or os.environ.get("AWS_LAMBDA_FUNCTION_NAME")
            or "unknown"
        )
        document = {
            "_aws": {
                "Timestamp": int(time.time() * 1000),
                "CloudWatchMetrics": [
                    {
                        "Namespace": READ_FAILED_NAMESPACE,
                        "Dimensions": [[], ["Service"]],
                        "Metrics": [{"Name": READ_FAILED_METRIC, "Unit": "Count"}],
                    }
                ],
            },
            "Service": service,
            READ_FAILED_METRIC: 1,
        }
        sys.stdout.write(json.dumps(document, separators=(",", ":")) + "\n")
        sys.stdout.flush()
    except Exception:  # a metric must never break a flag read
        logger.debug("Could not emit %s metric", READ_FAILED_METRIC, exc_info=True)


REASON_STATIC = "STATIC"
REASON_DEFAULT = "DEFAULT"


@dataclass(frozen=True)
class ReleaseFlag:
    """One flag of the catalog (a row of ``contracts/release-flags/flags.json``)."""

    key: str
    default: bool
    owner: str
    remove_by: str
    description: str


#: Mirror of ``contracts/release-flags/flags.json``, in the same order.
RELEASE_FLAGS: tuple[ReleaseFlag, ...] = (
    ReleaseFlag(
        key="spaces",
        default=False,
        owner="platform-admins",
        remove_by="2027-03-31",
        description=(
            "Shows Spaces (the launcher, the Space screens and the Spaces layout) to every user "
            "instead of the console layout."
        ),
    ),
)


def _catalog(catalog: tuple[ReleaseFlag, ...] | None) -> tuple[ReleaseFlag, ...]:
    # Read the module attribute at call time so a test can inject a catalog.
    return RELEASE_FLAGS if catalog is None else catalog


# ---------------------------------------------------------------------------
# Pure functions used by the Config routes
# ---------------------------------------------------------------------------


def resolve_flags(
    stored: Mapping[str, Any] | None,
    catalog: tuple[ReleaseFlag, ...] | None = None,
) -> list[dict[str, Any]]:
    """The OFREP flag entries (contract section 2.1), in catalog order.

    A stored value that is not a boolean is ignored, and so is a stored key that is not in
    the catalog. ``reason`` is ``STATIC`` when a stored value applies, ``DEFAULT`` otherwise.
    """
    stored = stored if isinstance(stored, Mapping) else {}
    entries: list[dict[str, Any]] = []
    for flag in _catalog(catalog):
        value = stored.get(flag.key)
        is_stored = isinstance(value, bool)
        effective = value if is_stored else flag.default
        entries.append(
            {
                "key": flag.key,
                "value": effective,
                "reason": REASON_STATIC if is_stored else REASON_DEFAULT,
                "variant": "on" if effective else "off",
                "metadata": {
                    "default": flag.default,
                    "owner": flag.owner,
                    "removeBy": flag.remove_by,
                    "description": flag.description,
                },
            }
        )
    return entries


def ofrep_body(flags: list[dict[str, Any]]) -> dict[str, Any]:
    """The raw OFREP bulk-evaluation body: no ``{data, meta}`` envelope."""
    return {"flags": flags}


def etag_for(flags: list[dict[str, Any]]) -> str:
    """A strong ETag (quoted) of the flags array. Stable for equal content."""
    canonical = json.dumps(flags, sort_keys=True, separators=(",", ":"))
    return '"' + hashlib.sha256(canonical.encode()).hexdigest()[:32] + '"'


# ---------------------------------------------------------------------------
# The reader
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class FlagReading:
    """What the reader knows about one flag."""

    value: bool
    reason: str


def _parse_body(body: Any) -> dict[str, FlagReading] | None:
    """``{key: reading}`` from an OFREP body, or ``None`` when the body is not usable."""
    if not isinstance(body, dict) or not isinstance(body.get("flags"), list):
        return None
    readings: dict[str, FlagReading] = {}
    for entry in body["flags"]:
        if not isinstance(entry, dict):
            continue
        key, value = entry.get("key"), entry.get("value")
        if not isinstance(key, str) or not isinstance(value, bool):
            continue
        reason = entry.get("reason")
        readings[key] = FlagReading(
            value, REASON_DEFAULT if reason == REASON_DEFAULT else REASON_STATIC
        )
    return readings


class ReleaseFlagReader:
    """Reads the OFREP body through ``fetch`` with a per-process cache. Never raises.

    Args:
        fetch: Returns the OFREP body (``{"flags": [...]}``), or ``None``, or raises, when
            the answer cannot be had.
        catalog: The catalog to answer from (default: :data:`RELEASE_FLAGS`).
        clock: Monotonic seconds; replaced in tests.

    An answer is kept for :data:`CACHE_TTL_SECONDS`. A failed read keeps the last good answer
    (or the catalog defaults when there never was one) for :data:`ERROR_TTL_SECONDS` only,
    so an outage neither hammers the Config service nor sticks.
    """

    def __init__(
        self,
        fetch: Callable[[], Any],
        *,
        catalog: tuple[ReleaseFlag, ...] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._fetch = fetch
        self._catalog_override = catalog
        self._clock = clock
        self._lock = threading.Lock()
        self._expires = 0.0
        self._last_good: dict[str, FlagReading] = {}

    def read(self, key: str) -> FlagReading | None:
        """The reading for ``key``, or ``None`` when the key is not in the catalog."""
        flag = next((f for f in _catalog(self._catalog_override) if f.key == key), None)
        if flag is None:
            return None
        known = self._current()
        return known.get(key) or FlagReading(flag.default, REASON_DEFAULT)

    def _current(self) -> dict[str, FlagReading]:
        now = self._clock()
        with self._lock:
            if self._expires > now:
                return self._last_good
        parsed = self._try_fetch()
        if parsed is None:
            _emit_read_failed()
        with self._lock:
            if parsed is not None:
                self._last_good = parsed
                self._expires = now + CACHE_TTL_SECONDS
            else:
                self._expires = now + ERROR_TTL_SECONDS
            return self._last_good

    def _try_fetch(self) -> dict[str, FlagReading] | None:
        try:
            return _parse_body(self._fetch())
        except Exception:  # any read failure keeps the last good answer
            logger.warning("Release flag read failed", exc_info=True)
            return None


# ---------------------------------------------------------------------------
# OpenFeature
# ---------------------------------------------------------------------------


def _build_provider(reader: ReleaseFlagReader) -> AbstractProvider:
    """The provider over ``reader``. Imports ``openfeature`` here, not at module import."""
    from openfeature.exception import ErrorCode
    from openfeature.flag_evaluation import FlagResolutionDetails, Reason
    from openfeature.provider import AbstractProvider, Metadata

    class ReleaseFlagProvider(AbstractProvider):
        """Boolean release flags only; every other type answers a proper error."""

        def get_metadata(self) -> Metadata:
            return Metadata(name="Media Lake release flags")

        def resolve_boolean_details(self, flag_key, default_value, evaluation_context=None):
            reading = reader.read(flag_key)
            if reading is None:
                return FlagResolutionDetails(
                    value=default_value,
                    error_code=ErrorCode.FLAG_NOT_FOUND,
                    error_message=f"unknown release flag {flag_key!r}",
                    reason=Reason.ERROR,
                )
            return FlagResolutionDetails(
                value=reading.value,
                reason=reading.reason,
                variant="on" if reading.value else "off",
            )

        def _not_boolean(self, flag_key, default_value):
            known = reader.read(flag_key) is not None
            return FlagResolutionDetails(
                value=default_value,
                error_code=ErrorCode.TYPE_MISMATCH if known else ErrorCode.FLAG_NOT_FOUND,
                error_message=(
                    f"release flag {flag_key!r} is boolean"
                    if known
                    else f"unknown release flag {flag_key!r}"
                ),
                reason=Reason.ERROR,
            )

        def resolve_string_details(self, flag_key, default_value, evaluation_context=None):
            return self._not_boolean(flag_key, default_value)

        def resolve_integer_details(self, flag_key, default_value, evaluation_context=None):
            return self._not_boolean(flag_key, default_value)

        def resolve_float_details(self, flag_key, default_value, evaluation_context=None):
            return self._not_boolean(flag_key, default_value)

        def resolve_object_details(self, flag_key, default_value, evaluation_context=None):
            return self._not_boolean(flag_key, default_value)

    return ReleaseFlagProvider()


def configure_release_flags(fetch: Callable[[], Any]) -> None:
    """Register the release flag provider under the ``release-flags`` OpenFeature domain.

    Call once per process (module scope of a handler). ``fetch`` returns the OFREP body; a
    service other than Config passes :func:`signed_ofrep_fetch`.
    """
    from openfeature import api

    api.set_provider_and_wait(_build_provider(ReleaseFlagReader(fetch)), OPENFEATURE_DOMAIN)


def release_flag_enabled(key: str) -> bool:
    """Whether the release flag ``key`` is on, evaluated through the OpenFeature client.

    The fallback is the catalog default for ``key``. Raises ``KeyError`` for a key that is
    not in the catalog, so a typo fails a test instead of reading as off.
    """
    flag = next((f for f in RELEASE_FLAGS if f.key == key), None)
    if flag is None:
        raise KeyError(f"unknown release flag {key!r}")
    from openfeature import api

    return api.get_client(OPENFEATURE_DOMAIN).get_boolean_value(key, flag.default)


# ---------------------------------------------------------------------------
# How a service other than Config gets the answer
# ---------------------------------------------------------------------------


def _request_tenant_id() -> str | None:
    """The tenant of the request this process is handling, or ``None`` outside one."""
    from shared_utilities.request_context import get_request_context

    return get_request_context().tenant_id or None


def signed_ofrep_fetch(
    *,
    tenant_id: Callable[[], str | None] | None = None,
) -> Callable[[], dict[str, Any] | None]:
    """A ``fetch`` that makes a SigV4-signed ``POST`` to the Config OFREP route.

    The call is made as :data:`RELEASE_FLAGS_READER_SERVICE`, the one identity every
    platform function's role is bound to for this read, so the caller names no service.
    It has a 5 second timeout and returns ``None`` on any failure.

    The call names a tenant in ``X-Tenant-ID``, because the authorizer refuses a service
    call that names none. A release flag has one value for every tenant, so the tenant
    only places the call; it does not change the answer. ``tenant_id`` returns the tenant
    the caller is working in. Left out, it is the tenant of the request being handled,
    which is right for an API handler. A worker with no request context (a queue or event
    consumer) passes its own. With no tenant no call is made and ``fetch`` returns
    ``None``, so the reader answers the catalog defaults and tries again shortly.
    """
    resolve_tenant = tenant_id or _request_tenant_id

    def fetch() -> dict[str, Any] | None:
        try:
            tenant = (resolve_tenant() or "").strip()
        except Exception:  # a tenant lookup must never break a flag read
            logger.warning("Release flag fetch skipped: tenant lookup failed", exc_info=True)
            return None
        if not tenant:
            logger.warning("Release flag fetch skipped: no tenant to name in X-Tenant-ID")
            return None
        from shared_utilities.service_urls import BASE_URL_ENV, base_url_configured

        if not base_url_configured():
            # A wiring fault, not a blip: this function can never read a flag until its
            # stack passes the API address. Said as an error so it is not read as noise.
            logger.error(
                "Release flag fetch skipped: %s is not set (or not an https URL) on this "
                "function, so it cannot reach the Config service and every release flag "
                "reads as its catalog default",
                BASE_URL_ENV,
            )
            return None
        try:
            from botocore.awsrequest import AWSRequest
            from botocore.session import Session as BotocoreSession

            from shared_utilities.service_signing import sign_platform_request
            from shared_utilities.service_urls import ServicePaths, service_url

            url = service_url(ServicePaths.CONFIG, OFREP_PATH)
            body = json.dumps({"context": {}}).encode()
            headers = {
                "Content-Type": "application/json",
                "X-Source-Service": RELEASE_FLAGS_READER_SERVICE,
                "X-Tenant-ID": tenant,
            }
            aws_request = AWSRequest(method="POST", url=url, data=body, headers=headers)
            raw_credentials = BotocoreSession().get_credentials()
            if raw_credentials is None:
                logger.error("No AWS credentials available for SigV4 signing")
                return None
            sign_platform_request(aws_request, credentials=raw_credentials.get_frozen_credentials())
            request = urllib.request.Request(  # nosec B310
                url, data=body, headers=dict(aws_request.headers), method="POST"
            )
            with urllib.request.urlopen(request, timeout=FETCH_TIMEOUT_SECONDS) as response:  # nosec B310
                parsed = json.loads(response.read().decode())
            return parsed if isinstance(parsed, dict) else None
        except (urllib.error.URLError, TimeoutError, ValueError, OSError, RuntimeError) as exc:
            logger.warning("Release flag fetch failed: %s", exc)
            return None

    return fetch
