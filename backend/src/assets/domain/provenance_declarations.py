"""Provenance declarations — how a writer that does not register gets its stamp recorded.

Some writers put bytes into a connector-watched location and let the connector
register them, because the connector's ``ObjectIngested`` is what starts the
default pipelines (proxy, thumbnail, embeddings). The Models service's save of a
generation is the first: registering the asset itself would make the connector's
later registration of the same URI a ``no_op`` and no pipeline would run.

Such a writer DECLARES the stamp to the owner (this service) synchronously,
before it writes the bytes: ``PUT /assets/provenance-declarations`` with the
storage URI and its ``producedBy``. The registration that later mints or attaches
that URI uses the declared stamp instead of the thin one it could derive from
object tags, in the same request that writes the representation. So the stamp is
still written once, by the owner, at registration — the declaration is only the
writer's evidence, held for a bounded time.

Trust: only allow-listed service principals may declare (:data:`DECLARERS`), and
only for their own kind of write — the Models service declares ``origin: model``
stamps for media it produced. Every reference is checked against the declaring
tenant: a source asset that is not the tenant's is dropped, never recorded.
"""

from __future__ import annotations

import contextlib
from decimal import Decimal
from typing import Any

from shared_utilities import provenance as provenance_contract

#: Service principals allowed to declare provenance, and the origin each may declare.
DECLARERS: dict[str, str] = {"models-api": provenance_contract.ORIGIN_MODEL}

#: How long an unconsumed declaration is kept. Long enough to outlast a connector
#: backlog; a declaration that was never consumed means the bytes never landed.
DECLARATION_TTL_SECONDS = 7 * 24 * 3600

#: Cap on contributions per declaration (one save is one job; a composite may name a few).
MAX_CONTRIBUTIONS = 16


class DeclarationRejected(ValueError):
    """The declaration cannot be accepted (bad shape, wrong declarer, foreign refs)."""


def build_declared_stamp(
    *,
    declarer: str,
    produced_by: Any,
    written_at: str,
    asset_exists,
) -> dict[str, Any]:
    """The stamp a declaration records, validated and tenant-checked.

    ``asset_exists(asset_id) -> bool`` is the tenant-scoped existence check the
    route supplies; a ``derivedFrom`` source it rejects is dropped.
    """
    origin = DECLARERS.get(declarer)
    if origin is None:
        raise DeclarationRejected(f"service {declarer!r} may not declare provenance")
    if not isinstance(produced_by, dict):
        raise DeclarationRejected("producedBy is required")
    saved_by = produced_by.get("savedBy")
    if not isinstance(saved_by, str) or not saved_by.strip():
        raise DeclarationRejected("producedBy.savedBy (the user who saved) is required")
    contributions = produced_by.get("contributions") or []
    if not isinstance(contributions, list) or not contributions:
        raise DeclarationRejected("producedBy.contributions must name the invocation")
    if len(contributions) > MAX_CONTRIBUTIONS:
        raise DeclarationRejected(f"at most {MAX_CONTRIBUTIONS} contributions per declaration")
    derived_from = []
    for raw in produced_by.get("derivedFrom") or []:
        ident = raw.get("id") if isinstance(raw, dict) else None
        if isinstance(ident, str) and ident.strip() and asset_exists(ident.strip()):
            derived_from.append({"kind": "asset", "id": ident.strip()})
    # An agent that asked for the save: the declarer was
    # itself called through the agent gateway, and its authorizer context carried
    # the run the call was bound to. It forwards those facts; they are recorded
    # only when well-formed and launched by the user who saved.
    verified = _agent_run(produced_by.get("agentRun"), saved_by.strip())
    stamp = provenance_contract.stamp_for_model_write(
        saved_by=saved_by,
        contributions=contributions,
        derived_from=derived_from,
        written_at=written_at,
        verified_agent_run=verified,
    )
    if not stamp["contributions"]:
        raise DeclarationRejected(
            "no contribution survived validation (invocationId and model are required)"
        )
    return stamp


def _plain(value: Any) -> Any:
    """DynamoDB numbers back to JSON numbers (the stamp is re-published on events)."""
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


def connector_stamp(req: Any, *, written_at: str) -> dict[str, Any]:
    """The stamp a connector registration records when nothing was declared.

    What the object tags carry (identities only: job, provider/model, sources) —
    the fallback for objects a foreign producer wrote into a watched location.
    """
    from domain.generation_origin import contribution_from_object_tags, derived_from_object_tags

    object_tags = getattr(req, "object_tags", None)
    generation = contribution_from_object_tags(object_tags)
    return provenance_contract.stamp(
        origin=provenance_contract.ORIGIN_CONNECTOR,
        actor=provenance_contract.ref(
            "connector", str(getattr(req, "connector_id", "") or "unknown")
        ),
        written_at=written_at,
        contributions=[generation] if generation else [],
        derived_from=derived_from_object_tags(object_tags),
    )


def registration_stamp(
    repo, *, tenant_id: str, req: Any, written_at: str
) -> tuple[dict[str, Any], bool]:
    """``(stamp, declared)`` for a registration of ``req``'s storage location.

    The declared stamp (its ``writtenAt`` set to the registration's time) when a
    writer declared one for this URI in this tenant; otherwise the connector stamp.
    A failed lookup degrades to the connector stamp — registration must not fail
    because evidence could not be read.
    """
    uri = getattr(getattr(req, "storage_location", None), "uri", None)
    declaration = None
    if isinstance(uri, str) and uri:
        try:
            declaration = repo.get_provenance_declaration(tenant_id, uri)
        except Exception:  # noqa: BLE001 — evidence lookup must not fail the registration
            declaration = None
    if declaration and isinstance(declaration.get("stamp"), dict):
        stamp = _plain(dict(declaration["stamp"]))
        stamp["writtenAt"] = written_at
        return stamp, True
    return connector_stamp(req, written_at=written_at), False


#: Intents a writer may declare for the bytes it is about to land.
#: ``version_of`` names the representation the object is the next version of.
DECLARABLE_INTENTS = frozenset({"version_of"})


def declared_intent(repo, *, tenant_id: str, req: Any) -> dict | None:
    """The intent a writer declared for ``req``'s storage location, or ``None``.

    ``{"intent": "version_of", "assetId": ..., "representationId": ...}``. A failed
    lookup is ``None``: registration must not fail because evidence could not be read.
    """
    uri = getattr(getattr(req, "storage_location", None), "uri", None)
    if not isinstance(uri, str) or not uri:
        return None
    try:
        declaration = repo.get_provenance_declaration(tenant_id, uri)
    except Exception:  # noqa: BLE001
        return None
    intent = (declaration or {}).get("intent")
    if not isinstance(intent, dict) or intent.get("intent") not in DECLARABLE_INTENTS:
        return None
    return _plain(dict(intent))


def validate_intent(raw: Any, *, asset_exists) -> dict | None:
    """The declared intent, checked: a known kind naming an asset of the declaring tenant."""
    if raw is None:
        return None
    if not isinstance(raw, dict) or raw.get("intent") not in DECLARABLE_INTENTS:
        raise DeclarationRejected("intent must be one of: " + ", ".join(sorted(DECLARABLE_INTENTS)))
    asset_id = raw.get("assetId")
    rep_id = raw.get("representationId")
    if not isinstance(asset_id, str) or not asset_id or not isinstance(rep_id, str) or not rep_id:
        raise DeclarationRejected("a version_of intent names assetId and representationId")
    if not asset_exists(asset_id):
        raise DeclarationRejected(f"intent names an unknown asset {asset_id!r}")
    return {"intent": raw["intent"], "assetId": asset_id, "representationId": rep_id}


def consume_declaration(repo, *, tenant_id: str, req: Any) -> None:
    """Drop the declaration a registration used (best effort; the TTL is the backstop)."""
    uri = getattr(getattr(req, "storage_location", None), "uri", None)
    if not isinstance(uri, str) or not uri:
        return
    with contextlib.suppress(Exception):
        repo.delete_provenance_declaration(tenant_id, uri)


def _agent_run(raw: Any, saved_by: str) -> dict[str, Any] | None:
    """The forwarded run, when it is a verified run of the user who saved."""
    if not isinstance(raw, dict) or raw.get("verified") is not True:
        return None
    invocation_id = raw.get("invocationId")
    agent = raw.get("agent")
    if not isinstance(invocation_id, str) or not invocation_id.strip():
        return None
    if not isinstance(agent, dict) or not isinstance(agent.get("id"), str) or not agent["id"]:
        return None
    if raw.get("principalId") != saved_by:
        return None
    return raw
