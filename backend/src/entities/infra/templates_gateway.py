"""Templates Service gateway — currency and release bodies over SigV4 execute-api.

The entities domain owns no template lineage (Templates does, and a cached
``update_available`` here would have to re-implement catalog targeting to stay
true). So both facts template re-adopt needs are reads through the shared API Gateway,
signed with IAM the same way the Schema Service gateways are:
``X-Source-Service: entity-service`` plus an explicit ``X-Tenant-ID``, because the
signed identity is the *service* and the tenant therefore cannot be inferred from
it.

Two reads, and they fail differently on purpose:

* :meth:`TemplatesGateway.currency` — one bulk call annotating a whole page
  (``POST /templates/update-availability``, capped at 100 refs per call, so a larger page is
  chunked). A failure yields **no rows**, which the caller renders as
  ``unknown``: an unreachable Templates service must never be shown as
  ``current ✓``.
* :meth:`TemplatesGateway.release_body` — the authored document of one published
  release. A failure yields ``None``, which the caller renders as "diff
  unavailable" rather than as "nothing would change".

Neither raises. Every caller here is on a read path whose job is to render a
management surface, and a surface that 500s because a *secondary* fact could not
be fetched is strictly worse than one that says it does not know. The failure is
logged with the ref count and status so an operator can see it; the tenant sees a
named unknown.

"""

from __future__ import annotations

import json
import logging
from collections.abc import Iterable, Sequence
from typing import Any

from domain.view_update_availability import (
    SOURCE_UPDATE_AVAILABILITY_CURRENT,
    SOURCE_UPDATE_AVAILABILITY_DEPRECATED,
    SOURCE_UPDATE_AVAILABILITY_NONE,
    SOURCE_UPDATE_AVAILABILITY_UNAVAILABLE,
    SOURCE_UPDATE_AVAILABILITY_UPDATE_AVAILABLE,
    SourceUpdateAvailability,
)

from shared_utilities.service_urls import ServicePaths, base_url_configured, get_base_url

logger = logging.getLogger(__name__)

__all__ = [
    "CURRENCY_PAGE_CAP",
    "DESTINATION_ENTITY_VIEWS",
    "TemplatesGateway",
    "update_availability_from_wire",
]


#: The Templates destination name entity views are registered under. Runtime
#: coordinates, not template entry ids — the contract: the caller passes what
#: it is rendering (``entityTypeId``) and Templates resolves lineage itself.
DESTINATION_ENTITY_VIEWS = "entity-views"

#: ``UpdateAvailabilityRequest.refs`` is capped at 100 by the route's own validation. Stated
#: here so a larger page is chunked rather than 400'd — a management surface with
#: 120 entity types must not lose currency for all of them.
CURRENCY_PAGE_CAP = 100

_TIMEOUT_SECONDS = 5.0
_SOURCE_SERVICE = "entity-service"

# Wire vocabulary of POST /templates/update-availability. Spelled locally because it is a
# FOREIGN contract: importing it would couple this domain's build to the templates
# package, and restating it is what makes a wire change fail visibly here.
_WIRE_CURRENT = "current"
_WIRE_UPDATE_AVAILABLE = "update_available"
_WIRE_NO_LINEAGE = "no_lineage"
_WIRE_SOURCE_UNAVAILABLE = "source_unavailable"
_WIRE_SOURCE_STATE_DEPRECATED = "deprecated"

_WIRE_TO_CURRENCY = {
    _WIRE_CURRENT: SOURCE_UPDATE_AVAILABILITY_CURRENT,
    _WIRE_UPDATE_AVAILABLE: SOURCE_UPDATE_AVAILABILITY_UPDATE_AVAILABLE,
    _WIRE_NO_LINEAGE: SOURCE_UPDATE_AVAILABILITY_NONE,
}


def update_availability_from_wire(row: Any) -> SourceUpdateAvailability | None:
    """Map one currency row onto :class:`SourceUpdateAvailability`, or ``None`` if unusable.

    ``source_unavailable`` is the one status that splits, on the ``sourceState``
    discriminator: ``deprecated`` is a lifecycle fact about content this tenant
    holds, anything else stays undifferentiated. An unrecognised status returns
    ``None`` rather than guessing — the caller then renders ``unknown``, which is
    the honest answer to "the service told us something we do not understand".
    """
    if not isinstance(row, dict):
        return None
    status = row.get("status")
    entry = row.get("entry") if isinstance(row.get("entry"), dict) else {}
    plane = entry.get("plane") or None
    entry_id = entry.get("entryId") or entry.get("entry_id") or None

    if status == _WIRE_SOURCE_UNAVAILABLE:
        state = row.get("sourceState") or row.get("source_state")
        currency = (
            SOURCE_UPDATE_AVAILABILITY_DEPRECATED
            if state == _WIRE_SOURCE_STATE_DEPRECATED
            else SOURCE_UPDATE_AVAILABILITY_UNAVAILABLE
        )
        # No version facts survive this status on the wire, and none are invented
        # here — "there is something newer" is what the browse verb refused.
        return SourceUpdateAvailability(currency=currency, plane=plane, entry_id=entry_id)

    currency = _WIRE_TO_CURRENCY.get(str(status))
    if currency is None:
        logger.warning("Unrecognised template currency status", extra={"status": status})
        return None
    return SourceUpdateAvailability(
        currency=currency,
        plane=plane,
        entry_id=entry_id,
        imported_version=row.get("importedVersion") or row.get("imported_version") or None,
        newest_version=row.get("newestVisibleVersion") or row.get("newest_visible_version") or None,
    )


class TemplatesGateway:
    """Reads the Templates Service needs to answer for. Never raises.

    Args:
        http: Optional injected transport exposing
            ``request(method, url, *, headers, body, timeout)``. Tests supply a
            fake; production builds the SigV4 sender lazily.
        base_url: Overrides the resolved base URL (tests, and the worker wiring).
    """

    def __init__(self, *, http: Any = None, base_url: str | None = None) -> None:
        self._http = http
        self._configured_base_url = base_url

    @property
    def _base_url(self) -> str:
        """Resolved per call, not at construction.

        The instance is a module-level singleton in the route, so an env var read in
        ``__init__`` would be read at import time — before a test (or a worker that
        configures its own environment) could set it. Same lazy contract as the
        Schema Service gateways.

        The base itself comes from ``shared_utilities.service_urls`` rather than a
        TEMPLATES_SERVICE_* variable of this module's own: there is one REST API behind
        every seam in this domain, and a per-service name asserted that there were
        several. Tolerant resolution, because an unconfigured seam is a supported state
        here — currency answers ``unknown`` rather than raising.

        **The base already carries the ``/v1`` stage, so a path must NOT repeat it.**
        ``PLATFORM_API_BASE_URL`` is ``https://{api}.execute-api.{region}.amazonaws.com/v1/``
        and every path is appended verbatim, so a path written ``/v1/templates/...`` built
        ``/v1/v1/templates/...`` — which API Gateway rejects with **403 BEFORE the authorizer
        runs**. That leaves no decision in an authorizer log to find, and arrives here as an
        ordinary non-2xx, so it surfaced two layers up as the wizard's ``ENTITYVIEW-034``
        ("the archetype could not be read") for EVERY entity type while the archetype was
        published and readable the whole time. Paths are built from :class:`ServicePaths`
        now — the same lesson ``entity_type_authority`` and
        ``assets/infra/namespace_catalog_resolver`` already record.
        """
        raw = self._configured_base_url
        if raw is None:
            raw = get_base_url() if base_url_configured() else ""
        return raw.rstrip("/")

    # -- transport ----------------------------------------------------------

    def _send(self, method: str, path: str, *, tenant_id: str, body: Any = None) -> Any:
        """One signed call. Returns the parsed ``data`` block, or ``None``.

        ``None`` for every failure shape — unconfigured endpoint, transport error,
        non-2xx, unparseable body — because the distinction never changes what a
        caller does: it renders a named unknown either way. What differs is what
        is *logged*, which is where the distinction belongs.
        """
        if not self._base_url:
            logger.warning("No shared API base URL configured; template currency unresolvable")
            return None
        headers = {"X-Tenant-ID": tenant_id, "X-Source-Service": _SOURCE_SERVICE}
        payload = None
        if body is not None:
            payload = json.dumps(body)
            headers["Content-Type"] = "application/json"
        try:
            response = self._request(
                method, f"{self._base_url}{path}", headers=headers, body=payload
            )
        except Exception:  # noqa: BLE001 — transport/timeout/credentials all → unknown
            logger.warning("Templates read failed", extra={"path": path}, exc_info=True)
            return None
        status = getattr(response, "status_code", 0)
        if not 200 <= status < 300:
            logger.warning(
                "Templates read returned a non-2xx",
                extra={"path": path, "status_code": status},
            )
            return None
        try:
            return (response.json() or {}).get("data")
        except Exception:  # noqa: BLE001 — a 2xx with an unparseable body is unknown
            logger.warning("Templates read returned an unparseable body", extra={"path": path})
            return None

    def _request(self, method: str, url: str, *, headers: dict[str, str], body: str | None) -> Any:
        if self._http is not None:
            return self._http.request(
                method, url, headers=headers, body=body, timeout=_TIMEOUT_SECONDS
            )
        from infra.sigv4 import signed_request  # noqa: PLC0415 — lazy (test seams)

        return signed_request(method, url, headers=headers, body=body, timeout=_TIMEOUT_SECONDS)

    # -- reads --------------------------------------------------------------

    def currency(
        self, runtime_ids: Sequence[str], *, tenant_id: str
    ) -> dict[str, SourceUpdateAvailability]:
        """Currency for a page of entity types, keyed by ``entityTypeId``.

        A type absent from the result is a type whose currency is unknown — the
        caller supplies its own default rather than this returning a fabricated
        row, so "we did not get an answer" and "the answer was ``none``" stay
        distinguishable at the only place that can tell them apart.
        """
        answers: dict[str, SourceUpdateAvailability] = {}
        for chunk in _chunked(runtime_ids, CURRENCY_PAGE_CAP):
            data = self._send(
                "POST",
                f"{ServicePaths.TEMPLATES}/update-availability",
                tenant_id=tenant_id,
                body={
                    "refs": [
                        {"destination": DESTINATION_ENTITY_VIEWS, "runtimeResourceId": runtime_id}
                        for runtime_id in chunk
                    ]
                },
            )
            for row in (data or {}).get("items") or []:
                runtime_id = (
                    row.get("runtimeResourceId") or row.get("runtime_resource_id")
                    if isinstance(row, dict)
                    else None
                )
                mapped = update_availability_from_wire(row)
                if runtime_id and mapped is not None:
                    answers[str(runtime_id)] = mapped
        return answers

    def latest_release_version(self, *, plane: str, entry_id: str, tenant_id: str) -> str | None:
        """The version of the catalog entry's current release, or ``None``.

        ``release_body`` needs a version and the catalog has no "latest" alias for one,
        so a caller that wants the CURRENT body — the wizard, whose whole promise is a
        draft built from what the platform ships today — has to ask what current is.

        Pinning a version in this service's code was the alternative and was rejected:
        a re-released archetype would then never reach the wizard, which is the exact
        staleness the currency check exists to surface. A constant would also put
        the catalog's release history in two places.

        Same non-raising contract as ``release_body``: an unusable answer is ``None``, and
        the caller decides whether it can degrade. Only the ``resource`` plane is
        readable, for the same reason (a package resolves to many resources).
        """
        if plane != "resource" or not entry_id:
            return None
        data = self._send(
            "GET", f"{ServicePaths.TEMPLATES}/resources/{entry_id}", tenant_id=tenant_id
        )
        if not isinstance(data, dict):
            return None
        version = data.get("latest_release_version") or data.get("latestReleaseVersion")
        return str(version) if isinstance(version, str) and version else None

    def release_body(self, *, plane: str, entry_id: str, version: str, tenant_id: str) -> Any:
        """The authored document of one published release, or ``None``.

        Only the ``resource`` plane is readable: it is the plane every shipped
        entity-view seed and archetype lives on, and the only one where "the body"
        is unambiguous (a package release resolves to many resources, so its body
        route would need a selector this caller has no way to supply). An
        unsupported plane returns ``None`` without a call, and the re-adopt
        decision names the limit rather than offering a blind action.
        """
        if plane != "resource" or not entry_id or not version:
            return None
        data = self._send(
            "GET",
            f"{ServicePaths.TEMPLATES}/resources/{entry_id}/releases/{version}/body",
            tenant_id=tenant_id,
        )
        if not isinstance(data, dict):
            return None
        return data.get("body")


def _chunked(items: Sequence[str], size: int) -> Iterable[Sequence[str]]:
    for start in range(0, len(items), size):
        yield items[start : start + size]
