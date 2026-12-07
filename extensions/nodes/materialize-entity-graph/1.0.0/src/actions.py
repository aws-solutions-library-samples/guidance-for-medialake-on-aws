"""Outbox actions for materialize-entity-graph 1.9.0 (live).

A live-hour pipeline decides what to write, commits that decision to its hour state as
an outbox of actions, applies the actions, and then acknowledges them. This module is
the "apply" half for every entity-plane action: it takes a list of actions, applies
each idempotently through the Entity Service, and reports per action what happened so
the acknowledging step can remove the applied ones and count attempts on the failed
ones.

**Idempotent by key, so a re-apply converges.** An entity is addressed by its
``mintKey`` (the service derives the id from it, and a repeat mint answers 200 with the
existing row), a link by its derived id (the service converges a repeat on the stored
row, and an open-identity link updates in place), evidence by its pointer (a repeat
attach by the same person converges). Applying one action twice is therefore a no-op
the second time, which is what lets an action left pending by a crashed run be applied
again before the next run's actions.

**Poison actions do not fail the run.** A permanent per-action error (a 4xx other than
429) is reported against that action id and the others keep applying; a transient one
(5xx, 429) raises, so the step retries as any step does. An action that names a
``dependsOn`` action that failed in this batch fails with it rather than writing half a
fact (a participant link on an interview that was never created).

**The node names no domain.** Actions carry the entity type, the metadata namespace and
the relationship types; nothing here knows what an interview is.

**1.7.0: ``summarize_interview``**. ``summarize-live-interview`` puts a
``result`` on the action (and the full description on the same-seq upsert or close); this
writes the interview's own-type block with it, crediting the summary's model call in
``contributions``, and gives each participant person the one sentence written for them,
unless a person's description is a human edit.

**1.8.0: generic kinds** (live). ``upsert_entity``,
``update_entity_metadata``, ``set_links`` and ``delete_links`` apply exactly as
``upsert_interview``, ``close_interview``, ``set_participants`` and ``retract_mention``
(the old names keep working), with three differences that keep a story's writes safe:

- a generic metadata write needs ``metadataNamespace`` (on the action, or for
  ``upsert_entity`` on its entity) and fails ``MISSING_NAMESPACE`` without it; only the
  old kinds fall back to the node's default namespace (``entity.interview``);
- a generic metadata write is skipped (applied, ``skipped: stale``) when the entity's
  stored block carries a ``lastAnalysedAt`` newer than the action's, so a replayed older
  action never overwrites a newer story block (resolved finding 7);
- ``delete_links`` finds the link in the SOURCE entity's relationship list (the story of a
  ``has-key-entity`` link, never the key person, resolved finding 6).

``set_links`` with ``skipIfEitherDirection: true`` reads the source's relationship list
once and skips a link whose counterpart is already linked by the same type in either
direction (a ``possibly-same-story`` pair is written once, resolved finding 5).
``summarize_story`` writes a story's own-type block with the summary
``summarize-live-interview`` 1.1.0 put on its ``result``. A failed action on a story
entity reports the service's ``code`` (``ENTITY_MERGED``, ``ENTITY_TRASHED``,
``ENTITY_PURGING``, ``NOT_FOUND``…) in ``failed``, which the acknowledging step reads to
close the story (resolved finding 1).
"""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

#: Every action kind this node applies. The live-hour ``decide`` step emits these
#: (step 6); an unknown kind is a permanent failure of that action, never a
#: silent skip.
KINDS = frozenset(
    {
        "upsert_interview",
        "close_interview",
        "set_participants",
        "upsert_mention",
        "retract_mention",
        "merge_interview",
        "archive_interview",
        "rename_participant",
        "attach_voice_evidence",
        "summarize_interview",
        # 1.8.0: the generic names (live) and the story summary.
        "upsert_entity",
        "update_entity_metadata",
        "set_links",
        "delete_links",
        "summarize_story",
    }
)

#: 1.8.0: the generic kinds, whose metadata writes never fall back to the node default.
GENERIC_KINDS = frozenset(
    {"upsert_entity", "update_entity_metadata", "set_links", "delete_links", "summarize_story"}
)

#: 1.7.0: a person's description from a summary is one sentence; the cap keeps it from
#: growing whatever the model returns.
PERSON_DESCRIPTION_MAX = 600

#: Kinds whose ``links`` are created (or updated in place when open).
_LINK_KINDS = frozenset({"set_participants", "upsert_mention", "set_links"})

#: Statuses that are the action's own fault and will not change on a retry.
_TRANSIENT = frozenset({429})


class ActionFailed(Exception):
    """A permanent failure of one action: recorded, never raised past the batch."""

    def __init__(self, status: int, code: str, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.code = code
        self.message = message


class TransientServiceError(RuntimeError):
    """A 5xx or 429 from the Entity Service: the step is retried."""


def entity_id_for_mint_key(tenant_id: str, mint_key: str) -> str:
    """The id the Entity Service derives for ``mint_key`` in ``tenant_id``.

    Mirrors ``routes.create_entity._entity_id_for`` (a uuid5 of ``{tenant}:{mintKey}``
    under the URL namespace). Used only to address an entity that an earlier action of
    the same outbox minted; the mint itself always goes through the service, which
    remains the authority for the id.
    """
    return f"entity-{uuid.uuid5(uuid.NAMESPACE_URL, f'{tenant_id}:{mint_key}')}"


def _detail(response: Any) -> tuple[str, str]:
    try:
        error = (response.json() or {}).get("error") or {}
    except Exception:  # noqa: BLE001 — a body that is not JSON carries no detail
        return "", ""
    return str(error.get("code") or ""), str(error.get("message") or "")


def _check(response: Any, what: str, *, ok_extra: tuple[int, ...] = ()) -> Any:
    """Classify a service response: 2xx passes, 5xx/429 raise transient, 4xx fail."""
    status = int(response.status_code)
    if 200 <= status < 300 or status in ok_extra:
        return response
    code, message = _detail(response)
    if status >= 500 or status in _TRANSIENT:
        raise TransientServiceError(f"{what} failed with status {status}. {message}".strip())
    raise ActionFailed(status, code or f"HTTP_{status}", f"{what}: {message or status}")


def _plain(value: Any) -> Any:
    """Numbers as the JSON reader sees them, so stored and desired metadata compare."""
    if isinstance(value, bool) or value is None:
        return value
    if isinstance(value, int | float):
        return float(value)
    if isinstance(value, dict):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


def metadata_differs(existing: dict[str, Any], namespace: str, desired: dict[str, Any]) -> bool:
    """Whether any desired key differs from what the entity already holds.

    Compared against both the mint-time metadata and the namespace's production
    mirror, so a status already written through the envelope is not re-versioned on
    every replay.
    """
    metadata = existing.get("metadata") if isinstance(existing, dict) else None
    metadata = metadata if isinstance(metadata, dict) else {}
    mirror = metadata.get(namespace) if isinstance(metadata.get(namespace), dict) else {}
    return any(
        _plain(mirror.get(key, metadata.get(key))) != _plain(value)
        for key, value in desired.items()
    )


def _contributions(action: dict[str, Any]) -> list[dict[str, Any]] | None:
    """An upsert's or close's ``contributions`` (1.7.0), set when it carries a summary.

    ``summarize-live-interview`` writes the summary into the same-seq upsert or close,
    whose write then leaves the ``summarize_interview`` action nothing to change; without
    the contribution here the version holding the summary would credit no model.
    """
    raw = action.get("contributions")
    items = [c for c in raw if isinstance(c, dict)] if isinstance(raw, list) else []
    return items or None


def _namespace_block(existing: dict[str, Any], namespace: str) -> dict[str, Any] | None:
    """The entity's ``namespace`` value, or ``None`` when it has none.

    Unlike :func:`metadata_differs` this never falls back to the flat mint-time keys: a
    governed write REPLACES the namespace value, so the question is whether that value
    is already the desired one.
    """
    metadata = existing.get("metadata") if isinstance(existing, dict) else None
    block = metadata.get(namespace) if isinstance(metadata, dict) else None
    return block if isinstance(block, dict) else None


def _instant(value: Any) -> datetime | None:
    """An ISO-8601 timestamp (``Z`` or an offset) as an aware datetime; ``None`` otherwise."""
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    return moment if moment.tzinfo is not None else None


def is_stale(existing: dict[str, Any], namespace: str, desired: dict[str, Any]) -> bool:
    """Whether the stored block is newer than ``desired`` by ``lastAnalysedAt`` (1.8.0).

    A replayed action from an earlier run carries an older ``lastAnalysedAt`` than the
    block a later run already wrote; writing it would put the older story back (resolved
    finding 7). Either side without a readable timestamp is never stale, and an equal
    timestamp is not newer, so the metadata and summary writes of one run both apply.
    """
    block = _namespace_block(existing, namespace) or {}
    stored, wanted = _instant(block.get("lastAnalysedAt")), _instant(desired.get("lastAnalysedAt"))
    return stored is not None and wanted is not None and stored > wanted


def _rows(response: Any) -> list[dict[str, Any]]:
    """The ``items`` of a ``GET /entities/{id}/relationships`` answer."""
    data = (response.json() or {}).get("data") or {}
    return [row for row in data.get("items") or [] if isinstance(row, dict)]


#: Pages one link read follows before it refuses to decide (1.17.2).
_LINK_READ_MAX_PAGES = 50


def _next_cursor(response: Any) -> str:
    """``pagination.nextCursor`` of a list answer, ``""`` on the last page."""
    data = (response.json() or {}).get("data") or {}
    return str((data.get("pagination") or {}).get("nextCursor") or "")


def _linked_either_way(rows: list[dict[str, Any]], rel: str, one: str, other: str) -> bool:
    """Whether ``rows`` hold a ``rel`` link between ``one`` and ``other``, either way.

    The list route takes no type filter, so the type is matched here (resolved
    finding 5); the source's list carries its inbound links too.
    """
    pair = {one, other}
    return any(
        str(row.get("relationshipType") or "") == rel
        and {str(row.get("sourceId") or ""), str(row.get("targetId") or "")} == pair
        for row in rows
    )


def _written_by_pipeline(entity: dict[str, Any], versions: dict[str, Any] | None) -> bool:
    """Whether a person's description was last written by a pipeline, not a person.

    The namespace's production version decides: its ``provenance.origin`` (a version
    written before provenance stamps counts as a pipeline's when it names its run). A
    migrated flat value, or no version at all, is the mint's: the entity's own
    ``provenance.origin``. Anything else (a user's or an agent's edit) is a human edit.
    """
    rows = [r for r in (versions or {}).get("versions") or [] if isinstance(r, dict)]
    production = ((versions or {}).get("aliases") or {}).get("production")
    row = next(
        (
            r
            for r in rows
            if production is not None
            and _plain(r.get("version", r.get("meta_version"))) == _plain(production)
        ),
        None,
    )
    if row is not None and str(row.get("origin") or "") != "migration":
        provenance = row.get("provenance")
        if isinstance(provenance, dict) and provenance.get("origin"):
            return str(provenance["origin"]) == "pipeline"
        return bool(row.get("created_by_run_id") or row.get("createdByRunId"))
    provenance = entity.get("provenance") if isinstance(entity, dict) else None
    return isinstance(provenance, dict) and str(provenance.get("origin") or "") == "pipeline"


class ActionApplier:
    """Applies one batch of outbox actions through the Entity Service."""

    def __init__(
        self,
        ctx: Any,
        *,
        base_url: str,
        produced_by_body: dict[str, Any] | None,
        policy_ref: str,
        default_namespace: str,
        asset_id: str,
    ) -> None:
        self._ctx = ctx
        self._base = base_url
        self._produced_by = produced_by_body or None
        self._policy_ref = policy_ref
        self._default_namespace = default_namespace
        self._asset_id = asset_id
        self.calls = 0

    # -- addressing ----------------------------------------------------------

    def _authorization(self, action: dict[str, Any]) -> dict[str, str]:
        given = action.get("authorization")
        if isinstance(given, dict) and (given.get("reviewId") or given.get("policyRef")):
            return {k: str(v) for k, v in given.items() if v}
        return {"policyRef": self._policy_ref, "runId": str(self._ctx.execution_id or "")}

    def ref_id(self, ref: Any) -> tuple[str, bool]:
        """``(id, is_asset)`` for an endpoint reference, or raise ``ActionFailed``.

        ``{"entityId"}`` is used as given, ``{"mintKey"}`` addresses an entity this or
        an earlier run minted, ``{"assetId"}`` (or ``{"asset": true}`` for the run's
        subject asset) is an asset endpoint.
        """
        if not isinstance(ref, dict):
            raise ActionFailed(
                400, "ACTION_INVALID", f"endpoint reference {ref!r} is not an object"
            )
        if ref.get("entityId"):
            return str(ref["entityId"]), False
        if ref.get("mintKey"):
            return entity_id_for_mint_key(str(self._ctx.tenant_id), str(ref["mintKey"])), False
        if ref.get("assetId"):
            return str(ref["assetId"]), True
        if ref.get("asset") and self._asset_id:
            return self._asset_id, True
        raise ActionFailed(
            400,
            "ACTION_INVALID",
            f"endpoint reference {sorted(ref)} names no entityId, mintKey or assetId",
        )

    # -- HTTP ----------------------------------------------------------------

    def _post(self, path: str, body: dict[str, Any]) -> Any:
        self.calls += 1
        return self._ctx.http.post(f"{self._base}/v1/{path}", json=body)

    def _patch(self, path: str, body: dict[str, Any]) -> Any:
        self.calls += 1
        return self._ctx.http.patch(f"{self._base}/v1/{path}", json=body)

    def _get(self, path: str, params: dict[str, str] | None = None) -> Any:
        self.calls += 1
        return self._ctx.http.get(f"{self._base}/v1/{path}", params=params or {})

    def _delete(self, path: str) -> Any:
        self.calls += 1
        return self._ctx.http.delete(f"{self._base}/v1/{path}")

    def _with_provenance(self, body: dict[str, Any]) -> dict[str, Any]:
        return {**body, "producedBy": self._produced_by} if self._produced_by else body

    # -- entity writes -------------------------------------------------------

    def mint(self, entity: dict[str, Any]) -> tuple[dict[str, Any], bool]:
        """``POST /entities`` with ``mintKey``: ``(entity, created)``. 200 is "existed"."""
        mint_key = str(entity.get("mintKey") or "").strip()
        type_id = str(entity.get("entityTypeId") or "").strip()
        name = str(entity.get("name") or "").strip()
        if not (mint_key and type_id and name):
            raise ActionFailed(
                400, "ACTION_INVALID", "an entity to mint needs mintKey, entityTypeId and name"
            )
        body = {
            "entityTypeId": type_id,
            "name": name,
            "mintKey": mint_key,
            "aliases": [str(a) for a in entity.get("aliases") or [] if str(a).strip()],
            "externalIds": dict(entity.get("externalIds") or {}),
            "metadata": dict(entity.get("metadata") or {}),
        }
        response = _check(self._post("entities", self._with_provenance(body)), "entity mint")
        data = (response.json() or {}).get("data") or {}
        return data, int(response.status_code) == 201

    def write_metadata(
        self,
        entity_id: str,
        namespace: str,
        value: dict[str, Any],
        contributions: list[dict[str, Any]] | None = None,
    ) -> None:
        """The scope owner's system envelope: a versioned, schema-validated replace.

        1.7.0: ``contributions`` (the generation contributions of an AI-written value)
        ride on the envelope, so the version's provenance names the prompt and model.
        """
        body: dict[str, Any] = {
            "namespace": namespace,
            "value": value,
            "createdByRunId": str(getattr(self._ctx, "node_run_id", "") or ""),
        }
        if contributions:
            body["contributions"] = contributions
        _check(self._patch(f"entities/{entity_id}/metadata", body), "entity metadata write")

    # -- per kind ------------------------------------------------------------

    def _namespace(self, action: dict[str, Any], *, generic: bool, entity: Any = None) -> str:
        """The metadata namespace a write targets.

        The old kinds fall back to the node's default (``entity.interview``); a generic
        kind (1.8.0) must name its namespace, so a story block is never written into the
        interview namespace by omission.
        """
        named = str(action.get("metadataNamespace") or "").strip()
        if not named and isinstance(entity, dict):
            named = str(entity.get("metadataNamespace") or "").strip()
        if named:
            return named
        if generic:
            raise ActionFailed(
                400,
                "MISSING_NAMESPACE",
                f"{action.get('kind')} writes metadata and needs 'metadataNamespace'",
            )
        return self._default_namespace

    def upsert_interview(self, action: dict[str, Any], *, generic: bool = False) -> dict[str, Any]:
        kind = str(action.get("kind") or "upsert_interview")
        entity = action.get("entity")
        if not isinstance(entity, dict):
            raise ActionFailed(400, "ACTION_INVALID", f"{kind} needs an 'entity' object")
        namespace = self._namespace(action, generic=generic, entity=entity)
        data, created = self.mint(entity)
        entity_id = str(data.get("entityId") or "")
        if not entity_id:
            raise ActionFailed(502, "ENTITY_NO_ID", "the mint returned no entityId")
        desired = dict(entity.get("metadata") or {})
        updated = False
        if not created and desired and metadata_differs(data, namespace, desired):
            if generic and is_stale(data, namespace, desired):
                return {"entity_id": entity_id, "created": False, "updated": False,
                        "skipped": "stale"}  # fmt: skip
            # The row existed (a replay, or a status change of a live interview under
            # `on_open`): its status and fields move through the governed write, which
            # versions them, rather than through the mint, which never overwrites.
            self.write_metadata(entity_id, namespace, desired, _contributions(action))
            updated = True
        return {"entity_id": entity_id, "created": created, "updated": updated}

    def close_interview(self, action: dict[str, Any], *, generic: bool = False) -> dict[str, Any]:
        kind = str(action.get("kind") or "close_interview")
        entity_id, _ = self.ref_id(action.get("entityRef"))
        desired = dict(action.get("metadata") or {})
        if not desired:
            raise ActionFailed(400, "ACTION_INVALID", f"{kind} needs 'metadata'")
        namespace = self._namespace(action, generic=generic)
        current = self._get(f"entities/{entity_id}")
        existing = (_check(current, "entity read").json() or {}).get("data") or {}
        if metadata_differs(existing, namespace, desired):
            if generic and is_stale(existing, namespace, desired):
                return {"entity_id": entity_id, "updated": False, "skipped": "stale"}
            self.write_metadata(entity_id, namespace, desired, _contributions(action))
            return {"entity_id": entity_id, "updated": True}
        return {"entity_id": entity_id, "updated": False}

    def links(self, action: dict[str, Any]) -> dict[str, Any]:
        created = existing = skipped = 0
        either_way = action.get("skipIfEitherDirection") is True
        #: (entity, type, counterpart) -> the rows read, once per pair (1.17.2).
        listed: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
        for link in action.get("links") or []:
            if not isinstance(link, dict):
                raise ActionFailed(400, "ACTION_INVALID", "every link must be an object")
            rel = str(link.get("relationshipType") or "").strip()
            if not rel:
                raise ActionFailed(400, "ACTION_INVALID", "every link needs relationshipType")
            source_id, is_asset = self.ref_id(link.get("from"))
            target_id, target_is_asset = self.ref_id(link.get("to"))
            if target_is_asset:
                raise ActionFailed(400, "ACTION_INVALID", "a link target must be an entity")
            if either_way and not is_asset:
                rows = self._links_between(source_id, rel, target_id, listed)
                if _linked_either_way(rows, rel, source_id, target_id):
                    skipped += 1
                    continue
            path = (
                f"entities/assets/{source_id}/relationships"
                if is_asset
                else f"entities/{source_id}/relationships"
            )
            body = self._with_provenance(
                {
                    "relationshipType": rel,
                    "targetEntityId": target_id,
                    "metadata": dict(link.get("metadata") or {}),
                }
            )
            # The service derives the link id and converges a repeat (200); an open
            # link is updated in place on the same id.
            response = _check(self._post(path, body), f"link {rel!r} {source_id} -> {target_id}")
            if int(response.status_code) == 201:
                created += 1
            else:
                existing += 1
        out = {"links_created": created, "links_existing": existing}
        if either_way:
            out["links_skipped"] = skipped
        return out

    def retract_mention(self, action: dict[str, Any], *, generic: bool = False) -> dict[str, Any]:
        """Delete the links an earlier action wrote, found by type, target and anchors.

        1.8.0 ``delete_links`` (``generic``) looks the link up in the SOURCE entity's
        list: the story of a ``has-key-entity`` link, never the key entity, whose list
        holds every story it is key to (resolved finding 6). An asset source has no
        entity list, so its link is looked up from the target, as ``retract_mention``.
        """
        removed = 0
        #: (entity, type, counterpart) -> the rows read, once per pair. Up to 1.17.1 an
        #: entity's whole list was read; a key entity's list holds every story it is key
        #: to, and an organisation's held 1,718 links and answered 504 (1.17.2).
        listed: dict[tuple[str, str, str], list[dict[str, Any]]] = {}
        for link in action.get("links") or []:
            if not isinstance(link, dict):
                raise ActionFailed(400, "ACTION_INVALID", "every link must be an object")
            rel = str(link.get("relationshipType") or "").strip()
            source_id, source_is_asset = self.ref_id(link.get("from"))
            target_id, _ = self.ref_id(link.get("to"))
            relationship_id = str(link.get("relationshipId") or "")
            if not relationship_id:
                relationship_id = self._find_link(
                    rel,
                    source_id,
                    target_id,
                    dict(link.get("metadata") or {}),
                    list_of=source_id if generic and not source_is_asset else target_id,
                    listed=listed,
                )
            if not relationship_id:
                continue  # already gone: a retraction that converged
            _check(
                self._delete(f"entities/{source_id}/relationships/{relationship_id}"),
                f"unlink {relationship_id}",
                ok_extra=(404,),
            )
            removed += 1
        return {"links_removed": removed}

    def _links_between(
        self,
        owner: str,
        rel: str,
        counterpart: str,
        listed: dict[tuple[str, str, str], list[dict[str, Any]]] | None,
    ) -> list[dict[str, Any]]:
        """The ``rel`` links between ``owner`` and ``counterpart``, every page (1.17.2).

        Read from ``owner``'s list, filtered by the service to one type and one
        counterpart and followed to the last ``nextCursor``. The filters are checked
        again here, so a service that ignores them answers the same.
        """
        key = (owner, rel, counterpart)
        if listed is not None and key in listed:
            return listed[key]
        params = {"pageSize": "500", "relationshipType": rel, "counterpartId": counterpart}
        rows: list[dict[str, Any]] = []
        cursor = ""
        for _ in range(_LINK_READ_MAX_PAGES):
            page = {**params, **({"cursor": cursor} if cursor else {})}
            response = _check(self._get(f"entities/{owner}/relationships", page), "link read")
            rows.extend(
                row
                for row in _rows(response)
                if str(row.get("relationshipType") or "") == rel
                and counterpart in (str(row.get("sourceId") or ""), str(row.get("targetId") or ""))
            )
            cursor = _next_cursor(response)
            if not cursor:
                break
        else:
            raise ActionFailed(
                502, "LINK_READ_UNBOUNDED", f"{owner}'s links did not end within the page limit"
            )
        if listed is not None:
            listed[key] = rows
        return rows

    def _find_link(
        self,
        rel: str,
        source_id: str,
        target_id: str,
        metadata: dict[str, Any],
        *,
        list_of: str | None = None,
        listed: dict[tuple[str, str, str], list[dict[str, Any]]] | None = None,
    ) -> str:
        # By default the TARGET's list, which carries both directions, including an
        # inbound asset edge; 1.8.0 delete_links reads the source's instead.
        owner = list_of or target_id
        counterpart = source_id if owner == target_id else target_id
        rows = self._links_between(owner, rel, counterpart, listed)
        start = metadata.get("startTime", metadata.get("start_time"))
        for row in rows:
            if str(row.get("relationshipType") or "") != rel:
                continue
            if str(row.get("sourceId") or "") != source_id:
                continue
            if str(row.get("targetId") or "") != target_id:
                continue
            row_meta = row.get("metadata") or {}
            row_start = row_meta.get("startTime", row_meta.get("start_time"))
            if start is None or _plain(row_start) == _plain(start):
                return str(row.get("relationshipId") or "")
        return ""

    def merge_interview(self, action: dict[str, Any]) -> dict[str, Any]:
        """Retire the losing interview of two the live analysis joined into one.

        Archived, not merged: ``POST /entities/{id}/merge`` refuses every service
        principal (collapsing identities is a reviewer's decision), so a pipeline merge
        always failed with 403 and the loser stayed a live duplicate of the survivor.
        Archiving is the transition the entity service lets a pipeline make on an
        interview it minted; the reason names the survivor. A loser never minted is a
        no-op, as for ``archive_interview``.
        """
        loser_id, _ = self.ref_id(action.get("entityRef"))
        survivor_id, _ = self.ref_id(action.get("into"))
        self._close_before_archive(loser_id, action)
        body: dict[str, Any] = {
            "authorization": self._authorization(action),
            "reason": f"Merged into {survivor_id}: the live analysis found one interview here.",
        }
        _check(
            self._post(f"entities/{loser_id}/archive", body),
            "entity archive (merge)",
            ok_extra=(404,),
        )
        return {"entity_id": loser_id, "merged_into": survivor_id, "archived": True}

    def _close_before_archive(self, entity_id: str, action: dict[str, Any]) -> None:
        """Write the closing metadata an archive action carries before archiving.

        An interview minted live under ``on_open`` and then retracted or merged away is
        archived, not closed, and archiving leaves its ``analysisStatus`` alone: on
        a test deployment every such interview still read live on its page and matched search's
        live filter after its hour was final. A never-minted one (404) has nothing to
        close; one already closed is left as it is.
        """
        desired = dict(action.get("metadata") or {})
        if not desired:
            return
        response = _check(self._get(f"entities/{entity_id}"), "entity read", ok_extra=(404,))
        if int(response.status_code) == 404:
            return
        existing = (response.json() or {}).get("data") or {}
        namespace = str(action.get("metadataNamespace") or self._default_namespace)
        if metadata_differs(existing, namespace, desired):
            self.write_metadata(entity_id, namespace, desired)

    def archive_interview(self, action: dict[str, Any]) -> dict[str, Any]:
        entity_id, _ = self.ref_id(action.get("entityRef"))
        self._close_before_archive(entity_id, action)
        body: dict[str, Any] = {"authorization": self._authorization(action)}
        if action.get("reason"):
            body["reason"] = str(action["reason"])[:500]
        # A retracted interview that was never minted has nothing to archive.
        _check(self._post(f"entities/{entity_id}/archive", body), "entity archive", ok_extra=(404,))
        return {"entity_id": entity_id}

    def rename_participant(self, action: dict[str, Any]) -> dict[str, Any]:
        """A late card names a speaker: the card's name wins, the spoken form stays an alias."""
        entity_id, _ = self.ref_id(action.get("entityRef"))
        name = str(action.get("name") or "").strip()
        if not name:
            raise ActionFailed(400, "ACTION_INVALID", "rename_participant needs 'name'")
        current = (_check(self._get(f"entities/{entity_id}"), "entity read").json() or {}).get(
            "data"
        ) or {}
        aliases = [str(a) for a in current.get("aliases") or []]
        for candidate in [current.get("name"), action.get("alias")]:
            text = str(candidate or "").strip()
            if text and text != name and text not in aliases:
                aliases.append(text)
        if current.get("name") == name and aliases == list(current.get("aliases") or []):
            return {"entity_id": entity_id, "updated": False}
        _check(
            self._patch(f"entities/{entity_id}", {"name": name, "aliases": aliases}),
            "entity rename",
        )
        return {"entity_id": entity_id, "updated": True}

    def attach_voice_evidence(self, action: dict[str, Any]) -> dict[str, Any]:
        """Bind stored voiceprints to the person they were stored for.

        One ``POST /entities/{id}/evidence`` per voiceprint; a repeat by the same person
        converges. A pointer another person already holds is a 409, which fails the
        action so ``ack`` deletes the unattached vectors and raises a conflict proposal.
        A tenant whose switch is not ``persistent`` gets a 400
        ``EVIDENCE_VOICE_TENANT_OFF``, which fails the action the same way: the route,
        not this node, reads the switch, so a run that started before the switch was
        turned off cannot bind after the purge.
        """
        attached = 0
        for evidence in action.get("evidence") or []:
            if not isinstance(evidence, dict):
                raise ActionFailed(400, "ACTION_INVALID", "every evidence entry must be an object")
            person_id, is_asset = self.ref_id(evidence.get("entityRef"))
            if is_asset:
                raise ActionFailed(400, "ACTION_INVALID", "voice evidence binds to a person")
            pointer = {
                "vector_index_id": str(evidence.get("vectorIndexId") or ""),
                "vector_key": str(evidence.get("vectorKey") or ""),
            }
            body = {
                "modality": "voice",
                "pointer": pointer,
                "sourceAssetId": str(evidence.get("sourceAssetId") or self._asset_id or ""),
                "authorization": self._authorization(action),
            }
            _check(self._post(f"entities/{person_id}/evidence", body), "voice evidence attach")
            attached += 1
        return {"evidence_attached": attached}

    def summarize_interview(self, action: dict[str, Any]) -> dict[str, Any]:
        """Write a final interview's summary and its participants' sentences (1.7.0).

        The interview's own-type block is written from the action's ``metadata`` with
        the summary's description (``summaryStatus: summarized``), crediting the
        summary's model call in ``contributions``; a skipped or absent result writes the
        metadata as it stands (it records why). Either is written only when the block
        is missing or differs, so a replay writes nothing. Then each person the summary
        wrote a sentence for gets it as their description (:meth:`_describe_person`). A
        person that cannot be read or written is reported in the result and does not
        fail the action; a 5xx or 429 still retries the step.
        """
        entity_id, _ = self.ref_id(action.get("entityRef"))
        result = action.get("result") if isinstance(action.get("result"), dict) else {}
        desired = dict(action.get("metadata") or {})
        if not desired:
            raise ActionFailed(400, "ACTION_INVALID", "summarize_interview needs 'metadata'")
        namespace = str(action.get("metadataNamespace") or self._default_namespace)
        summarized = (
            result.get("status") == "summarized" and str(result.get("description") or "").strip()
        )
        contribution = result.get("contribution") if summarized else None
        if summarized:
            desired = {
                **desired,
                "description": str(result["description"]).strip(),
                "summaryStatus": "summarized",
            }
            desired.pop("summaryReason", None)
        existing = (_check(self._get(f"entities/{entity_id}"), "entity read").json() or {}).get(
            "data"
        ) or {}
        block = _namespace_block(existing, namespace)
        updated = block is None or _plain(block) != _plain(desired)
        if updated:
            self.write_metadata(
                entity_id,
                namespace,
                desired,
                [contribution] if isinstance(contribution, dict) else None,
            )
        persons: dict[str, list[Any]] = {
            "written": [],
            "unchanged": [],
            "human_edit": [],
            "failed": [],
        }
        for person in (result.get("persons") or []) if summarized else []:
            if not isinstance(person, dict):
                continue
            person_id = str(person.get("personId") or "").strip()
            summary = " ".join(str(person.get("summary") or "").split())
            if not (person_id and summary):
                continue
            try:
                outcome = self._describe_person(
                    person_id,
                    summary[:PERSON_DESCRIPTION_MAX],
                    contribution if isinstance(contribution, dict) else None,
                )
            except ActionFailed as exc:
                persons["failed"].append(
                    {
                        "personId": person_id,
                        "status": exc.status,
                        "code": exc.code,
                        "message": exc.message[:300],
                    }
                )
                continue
            persons[outcome].append(person_id)
        renamed = (
            self._retitle_interview(entity_id, existing, action, result) if summarized else None
        )
        return {
            "entity_id": entity_id,
            "interview_updated": updated,
            "persons": persons,
            "renamed": renamed,
        }

    def _retitle_interview(
        self,
        entity_id: str,
        existing: dict[str, Any],
        action: dict[str, Any],
        result: dict[str, Any],
    ) -> str | None:
        """1.16.0: name the interview after the summary's ``title`` (summarize-live-interview
        1.3.0), written from the whole interview.

        Only a name the pipeline wrote is replaced: the request's subject or boundary
        reason, or the ``Interview`` fallback. Anything else is someone's edit and stays.
        The name it replaces is kept as an alias. Returns ``renamed``, ``unchanged``,
        ``human_edit`` or ``None`` when the result has no title.
        """
        title = " ".join(str(result.get("title") or "").split())
        if not title:
            return None
        current = " ".join(str(existing.get("name") or "").split())
        if current == title:
            return "unchanged"
        request = action.get("request") if isinstance(action.get("request"), dict) else {}
        written = {
            " ".join(str(request.get(key) or "").split()) for key in ("subject", "boundaryReason")
        } | {"Interview"}
        if current and current not in written:
            return "human_edit"
        aliases = [str(a) for a in existing.get("aliases") or []]
        if current and current not in aliases:
            aliases.append(current)
        _check(
            self._patch(f"entities/{entity_id}", {"name": title[:200], "aliases": aliases}),
            "interview rename",
        )
        return "renamed"

    def describe_entity(
        self,
        entity_id: str,
        description: str,
        *,
        extra: dict[str, Any] | None = None,
        contributions: list[dict[str, Any]] | None = None,
    ) -> str:
        """:meth:`_describe_person` for an item-mode edge target (1.9.0, ``describeTargetPath``).

        The same rule as a live summary's participant: written when the entity has no
        description or a pipeline wrote the one it has, never over a human edit.
        1.10.0: ``extra`` metadata (a review flag such as ``nameReviewNote``) is written
        with it, and ``contributions`` credit the run's prompts on the version.
        """
        return self._describe_person(
            entity_id, description, None, extra=extra, contributions=contributions
        )

    def describe_entity_if_empty(
        self, entity_id: str, description: str, *, replace_prefix: str = ""
    ) -> str:
        """Give an entity ``description`` only when it has none (1.14.0, reconcile).

        ``written`` or ``kept``. A card's caption is weaker evidence than any sentence a
        summary, a person or an agent wrote, so it never replaces one.

        1.15.0: a description that starts with ``replace_prefix`` (the template's own
        first part, "<name>, shown on a name card") and that a pipeline wrote is this
        template's earlier text, so it is replaced when it differs. That is how the
        1.14.0 text "shown on a name cardas ..." is corrected. A person's or an agent's
        edit is still never replaced.
        """
        entity = (_check(self._get(f"entities/{entity_id}"), "entity read").json() or {}).get(
            "data"
        ) or {}
        type_id = str(entity.get("entityTypeId") or entity.get("entity_type_id") or "person")
        namespace = f"entity.{type_id}"
        metadata = entity.get("metadata") if isinstance(entity.get("metadata"), dict) else {}
        block = _namespace_block(entity, namespace) or {}
        current = str(block.get("description") or metadata.get("description") or "").strip()
        if current:
            if current == description or not replace_prefix:
                return "kept"
            if not current.startswith(replace_prefix):
                return "kept"
            response = _check(
                self._get(f"entities/{entity_id}/metadata/{namespace}/versions"),
                "person metadata versions read",
                ok_extra=(404,),
            )
            versions = (
                None
                if int(response.status_code) == 404
                else (response.json() or {}).get("data") or {}
            )
            if not _written_by_pipeline(entity, versions):
                return "kept"
        self.write_metadata(entity_id, namespace, {**block, "description": description}, None)
        return "written"

    def _describe_person(
        self,
        person_id: str,
        summary: str,
        contribution: dict[str, Any] | None,
        *,
        extra: dict[str, Any] | None = None,
        contributions: list[dict[str, Any]] | None = None,
    ) -> str:
        """Give one person the summary's sentence; ``written``/``unchanged``/``human_edit``.

        Written only when the person has no description, or the one they have was
        written by a pipeline (:func:`_written_by_pipeline`); a user's or an agent's
        edit is never overwritten. The newest summary replaces an older one, so the
        description never grows. The person's whole own-type value is read and
        replaced, because a governed write replaces the namespace.
        """
        entity = (_check(self._get(f"entities/{person_id}"), "person read").json() or {}).get(
            "data"
        ) or {}
        type_id = str(entity.get("entityTypeId") or entity.get("entity_type_id") or "person")
        namespace = f"entity.{type_id}"
        metadata = entity.get("metadata") if isinstance(entity.get("metadata"), dict) else {}
        block = _namespace_block(entity, namespace) or {}
        current = str(block.get("description") or metadata.get("description") or "").strip()
        extra = dict(extra or {})
        flags_held = all(
            _plain(block.get(key, metadata.get(key))) == _plain(value)
            for key, value in extra.items()
        )
        if current == summary and flags_held:
            return "unchanged"
        if current and current != summary:
            response = _check(
                self._get(f"entities/{person_id}/metadata/{namespace}/versions"),
                "person metadata versions read",
                ok_extra=(404,),
            )
            versions = (
                None
                if int(response.status_code) == 404
                else (response.json() or {}).get("data") or {}
            )
            if not _written_by_pipeline(entity, versions):
                return "human_edit"
        self.write_metadata(
            person_id,
            namespace,
            {**block, **extra, "description": summary},
            [contribution] if contribution else (contributions or None),
        )
        return "written"

    def summarize_story(self, action: dict[str, Any]) -> dict[str, Any]:
        """Write a story's own-type block with its summary (1.8.0, live stories).

        ``summarize-live-interview`` 1.1.0 puts ``result`` on the action. Summarized:
        ``{**metadata, summary, description, summaryStatus: summarized}``, crediting the
        summary call in ``contributions``. Skipped: ``{**metadata, summaryStatus:
        skipped, summaryReason}``, so the story keeps its previous summary and records
        why. No result (the summary step did not run): the metadata as it stands. Written
        only when the block differs and is not newer (:func:`is_stale`), so a replay
        writes nothing.
        """
        entity_id, _ = self.ref_id(action.get("entityRef"))
        desired = dict(action.get("metadata") or {})
        if not desired:
            raise ActionFailed(400, "ACTION_INVALID", "summarize_story needs 'metadata'")
        namespace = self._namespace(action, generic=True)
        result = action.get("result") if isinstance(action.get("result"), dict) else None
        summary = " ".join(str((result or {}).get("summary") or "").split())
        contribution = None
        if result is not None and result.get("status") == "summarized" and summary:
            desired = {
                **desired,
                "summary": summary,
                "description": summary,
                "summaryStatus": "summarized",
            }
            desired.pop("summaryReason", None)
            contribution = result.get("contribution")
        elif result is not None:
            desired = {
                **desired,
                "summaryStatus": "skipped",
                "summaryReason": str(result.get("reason") or "other"),
            }
        existing = (_check(self._get(f"entities/{entity_id}"), "entity read").json() or {}).get(
            "data"
        ) or {}
        block = _namespace_block(existing, namespace)
        if block is not None and _plain(block) == _plain(desired):
            return {"entity_id": entity_id, "story_updated": False}
        if is_stale(existing, namespace, desired):
            return {"entity_id": entity_id, "story_updated": False, "skipped": "stale"}
        self.write_metadata(
            entity_id,
            namespace,
            desired,
            [contribution] if isinstance(contribution, dict) else None,
        )
        return {"entity_id": entity_id, "story_updated": True}

    # -- dispatch ------------------------------------------------------------

    def apply(self, action: dict[str, Any]) -> dict[str, Any]:
        kind = str(action.get("kind") or "")
        if kind not in KINDS:
            raise ActionFailed(400, "ACTION_UNKNOWN_KIND", f"unknown action kind {kind!r}")
        if kind == "upsert_interview":
            return self.upsert_interview(action)
        if kind == "upsert_entity":
            return self.upsert_interview(action, generic=True)
        if kind == "close_interview":
            return self.close_interview(action)
        if kind == "update_entity_metadata":
            return self.close_interview(action, generic=True)
        if kind in _LINK_KINDS:
            return self.links(action)
        if kind == "retract_mention":
            return self.retract_mention(action)
        if kind == "delete_links":
            return self.retract_mention(action, generic=True)
        if kind == "merge_interview":
            return self.merge_interview(action)
        if kind == "archive_interview":
            return self.archive_interview(action)
        if kind == "rename_participant":
            return self.rename_participant(action)
        if kind == "summarize_interview":
            return self.summarize_interview(action)
        if kind == "summarize_story":
            return self.summarize_story(action)
        return self.attach_voice_evidence(action)


def apply_actions(applier: ActionApplier, actions: list[Any]) -> dict[str, Any]:
    """Apply a batch in order; permanent failures are reported per action id.

    Returns ``{applied: [id], failed: [{id, kind, status, code, message}], results}``.
    """
    applied: list[str] = []
    failed: list[dict[str, Any]] = []
    results: dict[str, Any] = {}
    failed_ids: set[str] = set()
    for raw in actions:
        action = raw if isinstance(raw, dict) else {}
        action_id = str(action.get("id") or "")
        kind = str(action.get("kind") or "")
        if not action_id:
            failed.append(
                {
                    "id": "",
                    "kind": kind,
                    "status": 400,
                    "code": "ACTION_INVALID",
                    "message": "every action needs an id",
                }
            )
            continue
        blocked = [d for d in action.get("dependsOn") or [] if str(d) in failed_ids]
        if blocked:
            failed_ids.add(action_id)
            failed.append(
                {
                    "id": action_id,
                    "kind": kind,
                    "status": 424,
                    "code": "ACTION_DEPENDENCY_FAILED",
                    "message": f"depends on failed action(s) {sorted(map(str, blocked))}",
                }
            )
            continue
        try:
            results[action_id] = applier.apply(action)
        except ActionFailed as exc:
            failed_ids.add(action_id)
            failed.append(
                {
                    "id": action_id,
                    "kind": kind,
                    "status": exc.status,
                    "code": exc.code,
                    "message": exc.message[:500],
                }
            )
            continue
        applied.append(action_id)
    return {"applied": applied, "failed": failed, "results": results}
