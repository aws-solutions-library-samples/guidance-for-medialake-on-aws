"""Capabilities contract route.

``GET /v1/schemas/capabilities`` — the single tenant-scoped introspection
contract every consumer (mention composer, agents-service, UI) reads. Built on
every request from the tenant's blocks
(:class:`infra.block_capabilities.BlockCapabilitiesPort`), with a content-hash
ETag and ``If-None-Match`` → 304. Nothing is stored, so there is nothing to go
stale: a block publish is visible on the next read.

Two variants:

- **Intrinsic** (default): the tenant-scoped capability truth. Same bytes for
  every principal on the tenant; ETag = the document's content hash.
- **Effective** (``?effective=true``): the intrinsic document
  intersected with the CALLER's ``metadata_grants`` at read time, PLUS a
  ``metadataNamespaces`` section rendering the caller's own per-namespace
  grants. Never materialized per principal — computed on the fly from the
  intrinsic document + the caller's grants (which ride the authorizer
  context, resolved fresh per authorization). See :func:`_apply_effective_grants`
  for the intersection semantics and :func:`_build_metadata_namespaces` for the
  per-namespace grant section.

"""

from __future__ import annotations

import hashlib
import json as json_mod
import os
from typing import Any

from app import app
from aws_lambda_powertools import Logger
from aws_lambda_powertools.event_handler import Response, content_types
from domain.applies_to import validate_applies_to
from domain.capabilities import build_capabilities_document, compute_document_hash
from domain.errors import SchemaValidationError
from domain.vocabulary import Scope
from infra.block_capabilities import BlockCapabilitiesPort
from infra.constants import SYSTEM_TENANT_ID, TABLE_NAME_ENV_VAR
from infra.record_repository import RecordRepository

from shared_utilities import get_current_context
from shared_utilities.media_types import MEDIA_TYPE_VALUES

logger = Logger(child=True)

_repository = RecordRepository(os.environ.get(TABLE_NAME_ENV_VAR, ""))

# ---------------------------------------------------------------------------
# Effective-variant intersection (launch semantics)
# ---------------------------------------------------------------------------

# The metadata scope each resolvable-type ``kind`` maps to. Entity types map to
# the ``entity`` scope; the ``asset`` resource family maps to the ``asset``
# scope. Any other family (e.g. dormant ``collection``) has no editable grant
# path — its editability is never lifted by a grant.
_KIND_ENTITY_TYPE = "entityType"
_ASSET_FAMILY_NAME = "asset"


def _caller_can_write_scope(grants: list[Any], scope: str) -> bool:
    """Whether the caller holds ANY ``write`` grant covering *scope* (launch semantics).

    Launch interpretation (documented in :func:`get_capabilities`):
    the capabilities document is NOT namespace-grained, so a ``write`` grant on
    ANY namespace for the type's scope keeps ``editable`` true. We therefore only
    ask: does some grant confer the ``write`` action on this scope? Namespace
    narrowing is irrelevant at document granularity (a per-namespace decision is
    the scope owner's job on the actual write).

    ``grants`` are ``MetadataGrant`` models from the caller's request context;
    they are already tenant-bound (resolved from the caller's own permission
    sets in the caller's tenant), so no cross-tenant check is needed here.
    Deny-by-default: no matching grant → ``False``.
    """
    for grant in grants:
        actions = getattr(grant, "actions", None) or []
        if "write" not in actions:
            continue
        scopes = getattr(grant, "scopes", None)
        # ``scopes=None`` (absent) covers every scope; a list narrows it.
        if scopes is None or scope in scopes:
            return True
    return False


def _scope_for_type(type_name: str, entry: dict[str, Any]) -> str | None:
    """Return the metadata scope for a resolvable-type entry, or None.

    Entity types → ``entity``; the ``asset`` family → ``asset``. Anything else
    (dormant ``collection``, unknown families) has no grant-liftable scope.
    """
    if entry.get("kind") == _KIND_ENTITY_TYPE:
        return "entity"
    if type_name == _ASSET_FAMILY_NAME:
        return "asset"
    return None


def _build_metadata_namespaces(grants: list[Any]) -> dict[str, dict[str, bool]]:
    """Render the caller's OWN metadata grants as a per-namespace grant map.

    Shape: ``{ "<namespace-or-*>": {"write": bool, "promote": bool,
    "rollback": bool} }`` — one entry per namespace pattern that appears in the
    caller's grants, including a ``"*"`` entry when a wildcard grant exists. The
    booleans are the UNION of the caller's grant actions for that pattern (a
    caller with two grants naming the same namespace ORs their actions).

    This section carries no values and no cross-principal data — it is purely
    the caller's own grants, reflected back so the UI can render an honest
    per-namespace read-only / editable affordance. Deny-by-default:
    an unresolvable/empty grant list → ``{}`` (the caller sees no writable
    namespace, matching the effective ``editable=false`` rendering).
    """
    namespaces: dict[str, dict[str, bool]] = {}
    for grant in grants:
        actions = getattr(grant, "actions", None) or []
        patterns = getattr(grant, "namespaces", None) or []
        for pattern in patterns:
            entry = namespaces.setdefault(
                pattern, {"write": False, "promote": False, "rollback": False}
            )
            if "write" in actions:
                entry["write"] = True
            if "promote" in actions:
                entry["promote"] = True
            if "rollback" in actions:
                entry["rollback"] = True
    return namespaces


def _apply_effective_grants(document: dict[str, Any], grants: list[Any]) -> dict[str, Any]:
    """Return a copy of *document* with ``editable`` intersected against *grants*.

    For each resolvable type's keys, ``editable`` stays ``true`` only if the
    intrinsic ``editable`` is ``true`` AND the caller holds a ``write`` grant
    covering the type's scope (:func:`_caller_can_write_scope`). Every other
    field is copied unchanged. A copy is built so the intrinsic document object
    is never mutated.

    The effective document additionally carries a ``metadataNamespaces`` section
    (:func:`_build_metadata_namespaces`) — the caller's own per-namespace grants
    rendered for the UI's per-namespace editability resolver. This section is
    EFFECTIVE-ONLY; the intrinsic document never carries it.
    """
    resolvable = document.get("resolvableTypes") or {}
    new_resolvable: dict[str, Any] = {}

    for type_name, entry in resolvable.items():
        if not isinstance(entry, dict):
            new_resolvable[type_name] = entry
            continue
        scope = _scope_for_type(type_name, entry)
        can_write = _caller_can_write_scope(grants, scope) if scope else False

        new_entry = dict(entry)
        keys = entry.get("keys")
        if isinstance(keys, dict):
            new_keys: dict[str, Any] = {}
            for key_name, key_entry in keys.items():
                if isinstance(key_entry, dict):
                    new_key = dict(key_entry)
                    # editable stays true only if intrinsic editable AND the
                    # caller can write this scope.
                    new_key["editable"] = bool(key_entry.get("editable")) and can_write
                    new_keys[key_name] = new_key
                else:
                    new_keys[key_name] = key_entry
            new_entry["keys"] = new_keys
        new_resolvable[type_name] = new_entry

    new_document = dict(document)
    new_document["resolvableTypes"] = new_resolvable
    # Effective-only: the caller's own per-namespace grants, rendered so the UI
    # can gate edit affordances per namespace (not per scope). Deny-by-default:
    # an empty/unresolvable grant list yields ``{}``.
    new_document["metadataNamespaces"] = _build_metadata_namespaces(grants)
    return new_document


def _effective_etag(content_hash: str, grants_json: str) -> str:
    """Compute the effective-variant ETag (cache-safety).

    ``hash(intrinsic content hash + the VERBATIM metadataGrants context JSON
    string)`` — byte-exact, no re-serialization of the grants. Two principals
    with different grant strings get different ETags; a grants change (a
    different context string) invalidates; and the effective ETag can never
    collide with the shared intrinsic ETag (the intrinsic ETag is the bare
    content hash, this one is a SHA-256 over ``content_hash \\n grants_json``).
    """
    payload = f"{content_hash}\n{grants_json}".encode()
    return hashlib.sha256(payload).hexdigest()


def build_document(
    tenant_id: str, media_type: str | None = None, purpose: str | None = None
) -> tuple[dict[str, Any], str]:
    """The intrinsic document for ``tenant_id`` and its content hash, built now.

    ``media_type`` and ``purpose`` narrow the asset and representation families to the blocks
    that apply to them; the keys contract is unchanged.
    """
    document = build_capabilities_document(
        tenant_id,
        BlockCapabilitiesPort(_repository),
        system_tenant_id=SYSTEM_TENANT_ID,
        media_type=media_type,
        purpose=purpose,
    )
    return document, compute_document_hash(document, tenant_id)


@app.get("/schemas/capabilities")
def get_capabilities():
    """Return the capabilities document for the caller's tenant.

    Auth: requires ``schemas:read`` (registered in ``permissions.py``).

    Variants (``?effective=true`` query param):

    **Intrinsic** (default): the tenant-scoped capability truth.
    - ``ETag = content_hash`` of the built document (tenant identity is baked into
      the hash input, so two tenants never share an ETag).
    - ``If-None-Match`` matching the hash → 304 with no body.
    - ``Cache-Control: private, max-age=60`` + ``Vary: Authorization``. Every
      principal on the tenant sees the same bytes, but the browser cache must not
      hand them to a different signed-in caller.

    **Effective** (``?effective=true``): the intrinsic document with
    each key's ``editable`` intersected against the CALLER's ``metadata_grants``
    at read time — NEVER materialized per principal. For each resolvable type,
    ``editable`` stays ``true`` only if the intrinsic ``editable`` is ``true``
    AND the caller holds a ``write`` grant covering the type's scope (entity
    types → scope ``entity``; the ``asset`` family → scope ``asset``).

    **Per-namespace grants section (``metadataNamespaces``, effective-only):** the
    effective document additionally carries ``metadataNamespaces`` — a map of
    ``{ "<namespace-or-*>": {"write": bool, "promote": bool, "rollback": bool} }``
    rendering the caller's OWN grants (one entry per namespace pattern in the
    grants, including a ``"*"`` entry for a wildcard grant; booleans union the
    caller's grant actions for that pattern). It carries no values and no
    cross-principal data. This lets the UI gate edit affordances PER NAMESPACE
    rather than per scope — a caller with a write grant on one namespace no
    longer sees edit affordances on every namespace. Deny-by-default: an
    empty/unresolvable grant list renders ``metadataNamespaces: {}``. The
    intrinsic (non-effective) document NEVER carries this section.

    The per-key ``editable`` intersection remains scope-grained (a ``write``
    grant on ANY namespace for the type's scope keeps a resolvable-type key's
    ``editable`` true); the finer per-namespace decision the UI needs for
    arbitrary metadata fields is served by ``metadataNamespaces``.

    **Grants-unknown fallback (deny-by-default):** when ``metadata_grants_json``
    is the empty string — the authorizer's ~4 KB context budget truncated the
    field, or the caller went through a non-custom (Cognito) authorizer that
    emits no ``metadataGrants`` — the caller's parsed grants are ``[]`` and the
    effective variant computes ``editable=false`` for EVERY key. This is a
    deliberate deny-by-default rendering, NOT a silent degrade: with no grant
    evidence the read-only view refuses to claim any key is editable. Note that
    the permissions-store fallback (re-reading a scope owner's grants from
    the permissions store when the authorizer budget truncated them) applies to
    **write-path enforcement**, not to this read-only capabilities rendering —
    the effective document never triggers a permissions-store read.

    Cache-safety: the effective variant is ``Cache-Control: private``
    + ``Vary: Authorization`` (shared/edge caching prohibited), and its ETag is
    ``hash(intrinsic content hash + the VERBATIM metadataGrants context JSON
    string)`` — byte-exact, no re-serialization. Different-grant principals get
    different ETags; a grants change invalidates; and the effective ETag never
    collides with the shared intrinsic ETag.

    Built per request (:func:`build_document`). The ETag is the content hash of the
    built document, so a block publish moves it on the next read.

    No values in the response body — the pure document assembly
    filters every value-carrying field (enum ``allowedValues``, defaults).
    """
    context = get_current_context()
    tenant_id = context.tenant_id
    effective = _is_effective_requested()

    media_type, purpose = _narrowing_params()
    document, content_hash = build_document(tenant_id, media_type, purpose)

    if not effective:
        return _serve_intrinsic(document, content_hash)
    return _serve_effective(document, content_hash, context)


def _serve_intrinsic(document: dict[str, Any], content_hash: str) -> Response:
    """Serve the intrinsic variant with content-hash ETag + 304 handling."""
    if_none_match_header = _extract_if_none_match()
    if if_none_match_header and _etag_matches(if_none_match_header, content_hash):
        return Response(
            status_code=304,
            content_type=content_types.APPLICATION_JSON,
            headers={
                "ETag": f'"{content_hash}"',
                "Cache-Control": "private, max-age=60",
                "Vary": "Authorization",
            },
            body="",
        )

    envelope: dict[str, Any] = {
        "data": document,
        "meta": {
            "contentHash": content_hash,
        },
    }
    return Response(
        status_code=200,
        content_type=content_types.APPLICATION_JSON,
        headers={
            "ETag": f'"{content_hash}"',
            # The intrinsic doc is tenant-scoped but NOT per-principal —
            # every principal on the same tenant sees the same bytes. Still
            # ``private`` because tenants are private domains; ``max-age``
            # tolerates client re-checks without pinning consumers to a
            # stale document across a publish (the ETag flips immediately).
            # ``Vary: Authorization`` keys the browser's private cache to the caller,
            # whose tenant the document belongs to.
            "Cache-Control": "private, max-age=60",
            "Vary": "Authorization",
        },
        body=json_mod.dumps(envelope),
    )


def _serve_effective(document: dict[str, Any], content_hash: str, context: Any) -> Response:
    """Serve the effective variant — grants-intersected, per-caller.

    The ETag hashes the intrinsic content hash together with the VERBATIM
    ``metadataGrants`` context string (byte-exact — never re-serialized), so it
    varies per grant set and invalidates on any grant change. ``Cache-Control:
    private`` + ``Vary: Authorization`` prohibit shared/edge caching.
    """
    # Verbatim grants string as delivered by the authorizer context — hashing
    # this exact byte sequence (not a re-serialization) is what pins the ETag
    # to the caller's actual grants (cache-safety).
    grants_json = getattr(context, "metadata_grants_json", "") or ""
    etag = _effective_etag(content_hash, grants_json)

    headers = {
        "ETag": f'"{etag}"',
        # Per-principal content — never shared/edge cacheable.
        "Cache-Control": "private",
        "Vary": "Authorization",
    }

    if_none_match_header = _extract_if_none_match()
    if if_none_match_header and _etag_matches(if_none_match_header, etag):
        return Response(
            status_code=304,
            content_type=content_types.APPLICATION_JSON,
            headers=headers,
            body="",
        )

    effective_document = _apply_effective_grants(document, context.metadata_grants)
    envelope: dict[str, Any] = {
        "data": effective_document,
        "meta": {
            "contentHash": content_hash,
            "effective": True,
        },
    }
    return Response(
        status_code=200,
        content_type=content_types.APPLICATION_JSON,
        headers=headers,
        body=json_mod.dumps(envelope),
    )


def _narrowing_params() -> tuple[str | None, str | None]:
    """The optional ``mediaType`` and ``purpose`` query values, validated.

    ``mediaType`` is one of the asset media types; ``purpose`` is ``type/subtype`` with a
    first-level type from the shared purpose vocabulary. Anything else is a 422, so a
    misspelling never silently returns the unnarrowed document.
    """
    event = app.current_event
    media_type = (event.get_query_string_value("mediaType") or "").strip() or None
    purpose = (event.get_query_string_value("purpose") or "").strip() or None
    if media_type is not None and media_type not in MEDIA_TYPE_VALUES:
        raise SchemaValidationError(
            f"mediaType {media_type!r} is not one of {sorted(MEDIA_TYPE_VALUES)}.",
            field="mediaType",
        )
    if purpose is not None:
        if "/" not in purpose:
            raise SchemaValidationError(
                "purpose must be 'type/subtype', such as 'proxy/video'.", field="purpose"
            )
        try:
            validate_applies_to(Scope.REPRESENTATION, [purpose])
        except SchemaValidationError as error:
            # The refusal names the query parameter the caller sent, not `appliesTo`.
            raise SchemaValidationError(error.message, field="purpose") from error
    return media_type, purpose


def _is_effective_requested() -> bool:
    """Whether ``?effective=true`` is present on the request (case-insensitive)."""
    params = app.current_event.query_string_parameters or {}
    value = params.get("effective")
    return isinstance(value, str) and value.strip().lower() == "true"


# ---------------------------------------------------------------------------
# ETag header parsing
# ---------------------------------------------------------------------------


def _extract_if_none_match() -> str | None:
    """Pull the ``If-None-Match`` header value from the current event.

    Powertools normalizes headers to a case-insensitive map, but the raw
    event may carry them either mixed-case (REST API v1) or lower-case
    (HTTP API v2). Check both.
    """
    headers = app.current_event.headers or {}
    return (
        headers.get("If-None-Match") or headers.get("if-none-match") or headers.get("IF-NONE-MATCH")
    )


def _etag_matches(header_value: str, content_hash: str) -> bool:
    """Whether an ``If-None-Match`` header value matches *content_hash*.

    Tolerates the standard tag forms:
    - ``"<hash>"`` — strong ETag, quoted (the value we emit).
    - ``<hash>``   — unquoted (older clients).
    - ``W/"<hash>"`` — weak ETag prefix (RFC 7232).
    """
    v = header_value.strip()
    if v.startswith("W/"):
        v = v[2:].strip()
    if v.startswith('"') and v.endswith('"') and len(v) >= 2:
        v = v[1:-1]
    return v == content_hash
