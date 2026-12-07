"""GET /entity-views/resolve?entityType={entityTypeId} — the view-resolution ladder.

The consumer-facing resolution read behind every entity page open. Walks at
most TWO DynamoDB point-reads and NEVER 404s on view absence:

1. **tenant** rung — the caller's own partition's ACTIVE row (partition key
   from ``ctx.tenant_id`` exclusively; no caller input ever names a
   partition);
2. **platform** rung — on miss, the reserved SYSTEM partition's ACTIVE row
   (the ONE deliberate world-readable cross-partition read);
3. **fallback** rung — neither exists: the Generic-Fallback sentinel, HTTP
   200 with ``body``/``scope``/``version`` null. An unknown/bogus entityType
   intentionally does NOT consult the type catalog (no extra read on the hot
   path) — it just walks to the fallback; harmless.

The ACTIVE row embeds the published body snapshot, so the body is
served straight off the point-read — no VERSION reads, no draft reads; drafts
NEVER resolve. ≤100ms server-side is structurally guaranteed by the ≤2
point-read shape (pinned by a read-count test, not a perf test).

Caching: strong ETag, rung-shaped —
``"tenant:{tenantId}:{entityTypeId}:{version}"`` on the tenant rung (the
caller's partition id qualifies the tag: the resolve URL is tenant-invariant,
so an unqualified tag would let tenant A's cached body revalidate as fresh
(304) inside tenant B's session after an active-tenant switch — tenant
isolation extends to the caching path), ``"platform:{entityTypeId}:{version}"``
on the platform rung (the SYSTEM row is the same bytes for every tenant, so a
shared tag is safe), and ``"fallback:{entityTypeId}:0"`` on the fallback rung
(a constant — so 304s work for fallback too; a later publish changes the
computed value and the next revalidation returns 200 with the new body).
``Cache-Control: no-cache`` on 200 AND 304 — per-navigation revalidation,
304 steady state. A 304 carries an empty body and no JSON envelope.

Permission (deliberate subject crossover): consumers are entity READERS, not
view managers — see ``rbac.PERM_RESOLVE``.

Telemetry: one rung count metric + one structured log
line per resolve.
"""

import re

import rbac
from aws_lambda_powertools.event_handler import Response
from aws_lambda_powertools.metrics import MetricUnit
from domain.view_definitions import SYSTEM_PARTITION_TENANT_ID, scope_for_partition
from handler import app, logger, metrics, tracer
from infra.views_repository import ViewsRepository

from shared_utilities import json_response
from shared_utilities.exceptions import ValidationError

_repository = ViewsRepository()

#: Rung vocabulary (matches the wire scope vocabulary; scope mirrors the rung
#: except the fallback's null scope).
RUNG_TENANT = "tenant"
RUNG_PLATFORM = "platform"
RUNG_FALLBACK = "fallback"

#: Per-navigation revalidation: consumers revalidate on every entity
#: open; the 304 steady state keeps the wire cost at headers-only.
_CACHE_CONTROL = "no-cache"

_METRIC_BY_RUNG = {
    RUNG_TENANT: "ViewResolutionRungTenant",
    RUNG_PLATFORM: "ViewResolutionRungPlatform",
    RUNG_FALLBACK: "ViewResolutionRungFallback",
}

#: Charset gate for the ``entityType`` query param: bounds the bytes that
#: ride into the ETag response header — CRLF or quote characters would make
#: API Gateway reject the response (header self-DoS) — and matches the
#: catalog's id shapes. A charset-legal unknown id still walks to fallback.
_ENTITY_TYPE_ID_RE = re.compile(r"^[A-Za-z0-9._-]+$")


def _etag_value(entity_type_id: str, scope: str | None, version: int | None, tenant_id: str) -> str:
    """The unquoted ETag core, rung-shaped.

    - tenant rung: ``tenant:{tenantId}:{entityTypeId}:{version}`` — the
      caller's partition id qualifies the tag because the resolve URL is
      tenant-invariant; without it, tenant A's cached body could revalidate
      as fresh (304) inside tenant B's session after an active-tenant switch.
    - platform rung: ``platform:{entityTypeId}:{version}`` — the SYSTEM row
      is the same bytes for every tenant, so a shared tag is safe.
    - fallback rung (``scope=None``): the constant
      ``fallback:{entityTypeId}:0``.

    A stored ACTIVE row without a usable numeric version
    (hand-seeded or written by the installer) takes 0 in the version slot;
    the scope slot keeps it distinct from the fallback tag, and any real
    publish changes the value.
    """
    if scope is None:
        return f"{RUNG_FALLBACK}:{entity_type_id}:0"
    version_slot = version if version is not None else 0
    if scope == RUNG_TENANT:
        return f"{scope}:{tenant_id}:{entity_type_id}:{version_slot}"
    return f"{scope}:{entity_type_id}:{version_slot}"


def _if_none_match_values() -> list[str]:
    """The candidate tags from ``If-None-Match``, leniently normalized.

    Split on commas; strip whitespace, the optional weak ``W/`` prefix, and
    optional surrounding quotes — clients echo our strong quoted tag, but
    older ones send it unquoted and some proxies weaken it. REST API v1
    events may carry the header in any casing, so the common spellings are
    all checked (capabilities-route precedent).
    """
    headers = app.current_event.headers or {}
    raw = (
        headers.get("If-None-Match") or headers.get("if-none-match") or headers.get("IF-NONE-MATCH")
    )
    if not raw:
        return []
    values: list[str] = []
    for part in raw.split(","):
        candidate = part.strip()
        if candidate.startswith("W/"):
            candidate = candidate[2:].strip()
        if len(candidate) >= 2 and candidate.startswith('"') and candidate.endswith('"'):
            candidate = candidate[1:-1]
        if candidate:
            values.append(candidate)
    return values


@app.get("/entity-views/resolve")
@tracer.capture_method
def resolve_view():
    """Walk the ladder, honor ``If-None-Match``, record rung telemetry.

    Raises:
        ValidationError: 400 when the ``entityType`` query param is missing,
            empty, or contains characters outside ``[A-Za-z0-9._-]``.
    """
    ctx = rbac.require_permission(rbac.PERM_RESOLVE)

    params = app.current_event.query_string_parameters or {}
    entity_type_id = (params.get("entityType") or "").strip()
    if not entity_type_id:
        raise ValidationError("Missing required query parameter: entityType", field="entityType")
    if not _ENTITY_TYPE_ID_RE.fullmatch(entity_type_id):
        raise ValidationError(
            "Invalid entityType: only [A-Za-z0-9._-] characters are allowed",
            field="entityType",
        )

    # The ladder — partition keys come from ctx.tenant_id and the fixed
    # SYSTEM constant ONLY (tenant isolation is structural).
    row = _repository.get_active(ctx.tenant_id, entity_type_id)
    if row is not None:
        rung = RUNG_TENANT
        scope = scope_for_partition(ctx.tenant_id)
    else:
        row = _repository.get_active(SYSTEM_PARTITION_TENANT_ID, entity_type_id)
        if row is not None:
            rung = RUNG_PLATFORM
            scope = scope_for_partition(SYSTEM_PARTITION_TENANT_ID)
        else:
            rung = RUNG_FALLBACK
            scope = None

    raw_version = row.get("version") if row else None
    version = raw_version if isinstance(raw_version, int) else None

    etag_value = _etag_value(entity_type_id, scope, version, ctx.tenant_id)
    etag = f'"{etag_value}"'
    if_none_match = _if_none_match_values()
    # RFC 7232 a bare "*" matches ANY current representation — and
    # every resolve has one (even the fallback rung serves the sentinel), so
    # "*" always revalidates to 304.
    revalidated = "*" in if_none_match or etag_value in if_none_match

    # Telemetry: one rung count metric + one structured log line per
    # resolve — the 304 steady state still counts (it IS a render).
    metrics.add_metric(name=_METRIC_BY_RUNG[rung], unit=MetricUnit.Count, value=1)
    logger.info(
        "Entity view resolved",
        entity_type_id=entity_type_id,
        rung=rung,
        scope=scope,
        version=version,
        revalidated=revalidated,
    )

    if revalidated:
        # 304: empty body, NO JSON envelope (HTTP spec), same two headers as
        # the 200 so intermediaries keep revalidating. Deliberately NO
        # content type: a 304 carries no content, and this resolver runs with
        # ``enable_validation=True`` — its response middleware JSON-encodes
        # any application/json body, which would turn the empty body into a
        # literal ``null`` on the wire.
        return Response(
            status_code=304,
            headers={"ETag": etag, "Cache-Control": _CACHE_CONTROL},
        )

    # Already-camelCase payload; convert_case=False so the published body
    # rides VERBATIM (author-cased definition content — the 1.1 preserve-keys
    # precedent) and the fallback's null scope/version/body stay explicit
    # nulls on the wire.
    response = json_response(
        {
            "entityType": entity_type_id,
            "scope": scope,
            "version": version,
            "rung": rung,
            "body": (row.get("definition") or {}) if row else None,
        },
        convert_case=False,
    )
    response.headers["ETag"] = etag
    response.headers["Cache-Control"] = _CACHE_CONTROL
    return response
