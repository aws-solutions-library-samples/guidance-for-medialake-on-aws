"""Collect Entities node handler (1.5.1) — find-or-create the entities a list of
analysis items refers to, once, and emit a lookup map.

**What 1.5.1 changes: an entity's existing links are read one-sided.** Before an
entity-to-entity edge is posted, the source entity's existing links are read so a
link it already carries is not posted twice. 1.5.0 read every link of the entity, both
directions, to keep only the outgoing ones. A person linked from every live hour holds
hundreds of incoming links (on a test deployment one such read answered 1.5 MB and took 3.6 s,
inside a step that runs every minute). 1.5.1 asks the Entity Service for the outgoing
side only (``direction=outgoing``) and still keeps only rows whose source is the
entity, so an older service that ignores the parameter gives the same answer.
Inputs, outputs and parameters are 1.5.0's.

**What 1.5.0 adds: ``requireSameName`` (off by default).** The ``names`` document
lives in pipeline state, so on a whole-asset pipeline it outlives the run that wrote
it. When an earlier run resolved a name or a voice handle to the wrong person, every
later run followed that entry and two speakers of one asset became one person (on
a test deployment a guest's name and handle resolved to the anchor). With the setting on, an
entry of the names document, or a record another handle of this run resolved by name,
is used only when the entity's name is the same person as the candidate's name or one
of its aliases (:func:`_same_person`). Otherwise the candidate is resolved on its own
(external id, then name and aliases), and only an agreeing name is remembered under
the name key. ``names_state_rejected`` counts the entries refused.

**What 1.4.0 adds: one entity per (type, name) per run.** The ``lookup`` buckets are
keyed by spec key, so before 1.4.0 two specs of one entity type (a participant and a
mention of the same person, or an on-screen speaker) never saw each other's queued
creates: each searched the eventually consistent index, missed, and queued its own
create, and one run minted the same name twice. 1.4.0 keeps ``lookup`` keyed by spec
key (it is the node's output, and entity edges resolve through it by ``targetKey``)
and adds an in-run index over ``(entityTypeId, folded name)`` and every folded alias.
A later spec's candidate that hits it puts the SAME record into its own bucket, so
every bucket receives the created entity's id when the batch returns. Inputs, outputs
and parameters are 1.3.1's.

A shared name match never outranks an exact external id: it is refused when the record
holds a different value for the candidate's primary key, when the hour's names document
remembers the candidate's exact handle on another entity, or when the Entity Service
holds the id on another entity (searched unless a persisted record already holds it).
The name fallback of the search never accepts an entity holding a different value for
the candidate's primary key. A shared queued create adopts a later candidate's mint key
and any external id it does not carry yet, never replacing one; each bucket keeps its
own candidate's ``unverified`` flag. Every accepted record, shared or in-bucket, is
remembered in the hour's names document under the candidate's name and handle.

**What 1.3.0 adds**:

* **The ``names`` state document.** A live hour calls this node once per window, so
  the same people are resolved again and again. Every resolution is kept in the
  pipeline-state document of the ``names`` slot (normalized name and external id to
  entity id, for the run's state group, which is the hour), read first, and written
  back with ``update``, so the hour never searches the index again for someone it
  already resolved. The ``names`` slot is ``optional``: the document is used only
  when the pipeline keeps state (pipeline scope). In a pipeline without it, such as
  a whole-asset pipeline that keeps no state, the node resolves every name afresh.
* **``mintKeyTemplate`` on create.** A spec may mint its entities by key
  (``POST /entities`` with ``mintKey``), e.g. ``{entityTypeId}:{assetId}:{normalizedName}``
  within the hour. A concurrent run that also missed the eventually consistent search
  then converges on the same entity instead of creating a twin. Cross-hour matching
  stays the verified name and alias search.
* **``resolveOnly``.** Nothing is created and no edge is written: only entities that
  already exist are resolved, and the rest are reported in ``unresolved``. A shadow
  run uses it to bind voice evidence to existing people without minting any.

**What problem this solves.** An LLM analysis step returns a list of items — the
interviews in a programme, the stories in a bulletin — and each item refers to
people, subjects, organisations and places. Those references are *shared*: on one
real programme the same presenter appears in five of six interviews, and the
topic ``Politics`` appears in nearly all of them. Creating them from inside a
per-item loop is therefore wrong twice over:

* **It races.** ``find-match-entity`` reads OpenSearch, which is eventually
  consistent (its own manifest says so). Two concurrent iterations that both
  need ``Politics`` both miss, and two ``Politics`` entities are created.
* **It is not Map-safe.** A node that writes entities other iterations also want
  is ``shared_resource`` by definition, and ``map-items`` fails closed on
  anything but ``read_only`` / ``item_isolated`` / ``aggregate_only``.

So this node runs ONCE, before any fan-out, deduplicates across the whole list,
and hands downstream a lookup map. The per-item step that follows then only has
to create its own root entity — genuinely item-isolated — and wire edges to
endpoints that already exist. That ordering matters for a second reason: the
graph projection merges an edge with ``MATCH (a) MATCH (b) MERGE (a)-[r]->(b)``,
so a missing endpoint is not an error, it is a silent no-op.

**Two passes, in that order.** The first pass resolves every entity the list refers to
and writes nothing else; the second pass wires the asset-level edges. They are separate
because an edge is only meaningful once both endpoints exist, and the endpoint
set is not known until the last item has been walked — the same person turns up
in most items, and one that already exists must be linked rather than created
again. Splitting them makes that the normal path instead of a special case, and
it makes the existing-link read exact: one read, after all the creates, and one
comparison decides every edge.

**Why it names nothing.** This node knows nothing about interviews, people or
topics. It is driven entirely by a declared mapping — the same way
``load-output`` knows ``startField``/``textField`` and nothing about diarization.
The domain lives in a preset, so the same node serves a bulletin's stories by
changing configuration, never code.

**Identity.** Deduplication inside one invocation is by *external id* when the
spec declares one, otherwise by case-folded name. An external id is the stronger
key and the only one that survives a rename, which is why a spec should declare
one whenever the source data carries a stable handle (a diarization speaker
label, a face id). Against the service, a candidate only counts as matched on an
exact external-id hit or a case-insensitive name/alias equality — never on search
rank, mirroring ``find-match-entity``'s in-node verification.
"""

from __future__ import annotations

import logging
import os
import sys
from typing import Any

try:
    from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler
except ImportError:  # pragma: no cover - only outside Lambda
    from pathlib import Path

    _LAYER = Path(__file__).resolve().parents[5] / "layers" / "node-middleware-python" / "python"
    sys.path.insert(0, str(_LAYER))
    from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402

from medialake_node_core.entity_batch import EntityBatchClient  # noqa: E402
from medialake_node_core.state import NO_CHANGE  # noqa: E402
from node_middleware.provenance import produced_by  # noqa: E402

logger = logging.getLogger(__name__)

JOURNAL_COLLECTED = "COLLECT_ENTITIES_COLLECTED"

#: The manifest's ``state.pipeline`` slot holding this hour's resolutions.
NAMES_SLOT = "names"
_NAMES_SCHEMA = "entity-names/1"

#: Page size for the candidate search. Generous on purpose: verification happens
#: in-node, so a wider page only costs a little latency and buys recall.
_DEFAULT_PAGE_SIZE = 50


def _entities_base_url() -> str:
    """Entity Service base URL — mirrors create-entity / find-match-entity."""
    base = os.environ.get("ENTITY_SERVICE_URL", "") or os.environ.get("ASSET_SERVICE_URL", "")
    if not base:
        raise RuntimeError(
            "collect-entities requires ENTITY_SERVICE_URL or ASSET_SERVICE_URL in the environment."
        )
    return base.rstrip("/")


def _walk(data: Any, path: str | None) -> Any:
    """Dot-path walk through dicts AND lists.

    A numeric segment indexes a sequence, so ``participants.0.name`` resolves.
    Returns ``None`` when any segment is absent rather than raising: an absent
    optional field is normal in model output, and a crash here would fail the
    whole run over one missing affiliation.
    """
    if not path:
        return data
    node = data
    for part in path.split("."):
        if isinstance(node, dict):
            node = node.get(part)
        elif isinstance(node, (list, tuple)) and part.isdigit():
            idx = int(part)
            node = node[idx] if idx < len(node) else None
        else:
            return None
        if node is None:
            return None
    return node


def _as_list(value: Any) -> list[Any]:
    """Normalise a resolved path to a list of source objects.

    A spec's ``itemsPath`` may resolve to a list (``participants``), to a single
    object, or to nothing. Treating all three uniformly is what lets one spec
    describe both ``topics: [...]`` and a scalar field on the item itself.
    """
    if value is None:
        return []
    if isinstance(value, list):
        return [v for v in value if v is not None]
    return [value]


def _render(template: str, source: dict[str, Any], extra: dict[str, str]) -> str:
    """Fill ``{field}`` placeholders from the source object, then from ``extra``.

    Used for external-id templates such as ``{assetId}:{speaker_id}``. A
    placeholder that resolves to nothing makes the whole template empty rather
    than producing a half-built key like ``asset-1:`` — a partial identity is
    worse than none, because it collides with every other partial.
    """
    out = template
    for key, value in list(extra.items()):
        out = out.replace("{" + key + "}", str(value))
    while "{" in out and "}" in out:
        start = out.index("{")
        end = out.index("}", start) if "}" in out[start:] else -1
        if end < 0:
            break
        field = out[start + 1 : end]
        resolved = _walk(source, field)
        if resolved is None or str(resolved).strip() == "":
            return ""
        out = out[:start] + str(resolved).strip() + out[end + 1 :]
    return out.strip()


def _verify(
    candidates: list[dict[str, Any]],
    *,
    name: str,
    ext_key: str,
    ext_value: str,
    aliases: list[str] | None = None,
) -> dict | None:
    """Return the first candidate that matches EXACTLY, or ``None``.

    Search rank is never evidence of identity — a fuzzy hit on "Northwind
    Research" must not resolve to "Northwind". Only an exact external-id hit, or
    a case-insensitive equality between any of OUR strings (name or aliases) and
    any of THEIRS, counts.

    That symmetry matters across assets. Asset 1 may hold the tidy spelling as its
    name and the transcription's rendering as an alias, while asset 2 arrives with
    the rendering as its name; comparing only name-to-name would miss a pair that
    agrees perfectly on an alias. Widening the comparison to alias-vs-alias does
    not loosen the test — it is still exact equality, never similarity.
    """
    if ext_key and ext_value:
        for c in candidates:
            if str((c.get("externalIds") or {}).get(ext_key, "")) == ext_value:
                return c

    ours = {s.casefold() for s in [name, *(aliases or [])] if s}
    if not ours:
        return None
    for c in candidates:
        held = str((c.get("externalIds") or {}).get(ext_key, "")) if ext_key else ""
        if ext_value and held and held != ext_value:
            # 1.4.0: a name never binds an id to an entity holding another value for it.
            continue
        theirs = {str(c.get("name") or "").casefold()}
        theirs |= {str(a).casefold() for a in (c.get("aliases") or [])}
        if ours & (theirs - {""}):
            return c
    return None


def _name_tokens(name: str) -> frozenset[str]:
    """Case-folded alphanumeric name tokens.

    Split on anything but letters, digits and apostrophes so a transcription's
    stray spacing ("Anne -Katrine") tokenises the same as the tidy form.
    """
    import re

    return frozenset(t for t in re.split(r"[^\w']+", name.casefold()) if t)


def _same_person(a: str, b: str) -> bool:
    """Whether two names for one handle are one person under two renderings.

    A shortened form is not a different person: broadcast says "Kaylee Lyons"
    once and "Kaylee" for the rest of the hour, and a handle claimed by both is
    still one voice. So a name whose tokens are a SUBSET of the other's is the
    same person; only two names sharing no such containment are a real clash
    (e.g. two guests a diarization run labelled alike).

    Deliberately not fuzzy. Phonetic or edit-distance matching would also merge
    two genuinely different people who happen to sound alike, and the cost of
    that error — one person's words attributed to another — is far higher than
    the cost of reporting a clash that turns out to be benign.
    """
    ta, tb = _name_tokens(a), _name_tokens(b)
    if not ta or not tb:
        return True
    return ta <= tb or tb <= ta


def _names_agree(entity_name: Any, candidate: dict[str, Any]) -> bool:
    """Whether an entity's name is the candidate's person under some rendering (1.5.0).

    True when the name is :func:`_same_person` with the candidate's name or one of its
    aliases, so a spelling the card promoted ("Joe Mathieu", spoken "Joe Matthew") still
    agrees with an entity minted under the spoken form.
    """
    held = str(entity_name or "").strip()
    if not held:
        return True
    names = [candidate.get("name"), *(candidate.get("aliases") or [])]
    return any(_same_person(held, str(n)) for n in names if str(n or "").strip())


def _resolved_entity_ids(
    lookup: dict[str, dict[str, Any]],
    specs: list[dict[str, Any]],
    spec: dict[str, Any],
    items_path: str | None,
) -> set[str]:
    """Entity ids already resolved by the spec(s) that collect ``items_path``.

    Specs run in declaration order, so by the time an excluding spec runs, the
    spec owning the excluded list (participants, ahead of mentions in every shipped
    preset) has filled its lookup bucket. A spec declared AFTER the excluding one
    contributes nothing here, and the name-based exclusion still applies.
    """
    ids: set[str] = set()
    for owner in specs:
        if owner is spec or owner.get("itemsPath") != items_path:
            continue
        if owner.get("entityTypeId") != spec.get("entityTypeId"):
            continue  # participants also feed the organization spec
        for record in (lookup.get(str(owner.get("key") or "")) or {}).values():
            if isinstance(record, dict) and record.get("entity_id"):
                ids.add(str(record["entity_id"]))
    return ids


def _folded_names(candidate: dict[str, Any]) -> list[str]:
    """The case-folded name and aliases a candidate is known by in this run (1.4.0)."""
    folded: list[str] = []
    for value in [candidate["name"], *candidate.get("aliases", [])]:
        text = str(value or "").strip().casefold()
        if text and text not in folded:
            folded.append(text)
    return folded


def _shared_record(
    by_type: dict[tuple[str, str], dict[str, Any]],
    entity_type_id: str,
    candidate: dict[str, Any],
) -> dict[str, Any] | None:
    """The record another spec of this run holds for this candidate, or ``None``.

    Exact case-folded equality on the name or an alias, within one entity type: the
    same bar ``_verify`` sets, so two different people are never folded together.
    """
    for folded in _folded_names(candidate):
        record = by_type.get((entity_type_id, folded))
        if record is not None:
            return record
    return None


def _candidate_external_ids(candidate: dict[str, Any]) -> dict[str, str]:
    """Every external id a candidate carries, the primary last so it wins a collision."""
    ids = {str(k): str(v) for k, v in (candidate.get("additional_external_ids") or {}).items()}
    if candidate.get("external_id_key") and candidate.get("external_id_value"):
        ids[str(candidate["external_id_key"])] = str(candidate["external_id_value"])
    return ids


def _shared_primary_holds(
    ctx: NodeContext,
    record: dict[str, Any],
    candidate: dict[str, Any],
    *,
    entity_type_id: str,
    held_ids: dict[str, str],
    page_size: int,
) -> bool:
    """Whether a name-only shared match may stand against the candidate's primary id.

    A name never outranks an exact external id. The match is refused when the record
    holds a different value for the candidate's primary key, or when the Entity Service
    holds that exact id on another entity; the candidate is then resolved on its own,
    and the id search finds the owner. Only an id confirmed on a persisted record skips
    the search: an id a still-queued create merely carries proves nothing about who owns
    it in the service.
    """
    key = str(candidate.get("external_id_key") or "")
    value = str(candidate.get("external_id_value") or "")
    if not key or not value:
        return True
    if key in held_ids and held_ids[key] != value:
        return False
    pending = str(record.get("entity_id") or "").startswith(_PENDING)
    if key in held_ids and not pending:
        return True
    hits = _search(ctx, entity_type_id=entity_type_id, query=value, page_size=page_size)
    owner = next((c for c in hits if str((c.get("externalIds") or {}).get(key, "")) == value), None)
    return owner is None or str(owner.get("entityId") or "") == str(record.get("entity_id"))


def _adopt_candidate_keys(
    queued_by_ref: dict[str, dict[str, Any]],
    record: dict[str, Any],
    candidate: dict[str, Any],
    held_ids: dict[str, str],
) -> None:
    """Give a shared, still-queued create the candidate's mint key and compatible ids.

    A queued create with a mint key wins over a later candidate without one (the
    record is simply reused); an unkeyed queued create adopts a later candidate's key,
    so the keyed convergence across concurrent runs still holds. External ids the
    create does not carry yet (a provider id, a Wikidata QID that the portrait step
    resolves by) are added; a conflicting value is never replaced. A record that is
    already persisted keeps its ids (``_create_operation``'s rule).
    """
    pending = str(record.get("entity_id") or "")
    if not pending.startswith(_PENDING):
        return
    operation = queued_by_ref.get(pending[len(_PENDING) :])
    if operation is None:
        return
    payload = operation.get("payload")
    if not isinstance(payload, dict):
        return
    mint_key = str(candidate.get("mint_key") or "")
    if mint_key and not payload.get("mintKey"):
        payload["mintKey"] = mint_key
    external_ids = payload.setdefault("externalIds", {})
    for key, value in _candidate_external_ids(candidate).items():
        if key not in external_ids:
            external_ids[key] = value
            held_ids[key] = value


def _metadata_for_edge(spec: dict[str, Any], source: dict[str, Any]) -> dict[str, Any]:
    """Static edge metadata merged with values read from the source object."""
    metadata: dict[str, Any] = dict(spec.get("metadata") or {})
    for target, path in (spec.get("metadataPaths") or {}).items():
        value = _walk(source, path)
        if value is not None and str(value).strip() != "":
            metadata[target] = value
    return metadata


def normalize_name(name: str) -> str:
    """The name as a mint key carries it: case-folded tokens joined by one hyphen.

    The same tokenisation ``_same_person`` compares on, so "Anne -Katrine Smith" and
    "anne-katrine smith" key the same entity and a stray space never mints a twin.
    """
    import re

    return "-".join(t for t in re.split(r"[^\w']+", name.casefold()) if t)


def _names_key(entity_type_id: str, identity: str) -> str:
    """Key of one resolution in the ``names`` document: type, then identity."""
    return f"{entity_type_id}|{identity}"


def _build_candidate(
    spec: dict[str, Any],
    source: dict[str, Any],
    extra: dict[str, str],
) -> dict[str, Any] | None:
    """Project one source object into an entity candidate, or ``None`` to skip.

    A candidate with no resolvable name is skipped deliberately rather than
    invented: on real material a diarized speaker is often never named, and
    creating "Unknown" entities would pollute the graph with rows nothing can
    ever resolve. The caller counts the skips so the omission is visible.
    """
    name = _walk(source, spec.get("namePath"))
    name = str(name).strip() if name is not None else ""
    if not name:
        return None

    aliases: list[str] = []
    for alias_path in spec.get("aliasPaths") or []:
        value = _walk(source, alias_path)
        if value is not None and str(value).strip() and str(value).strip() != name:
            aliases.append(str(value).strip())

    ext_key = str(spec.get("externalIdKey") or "").strip()
    ext_value = ""
    if ext_key and spec.get("externalIdTemplate"):
        ext_value = _render(str(spec["externalIdTemplate"]), source, extra)

    # Extra external ids written ALONGSIDE the primary one (1.1.0), as
    # ``{key: path}``. Deliberately NOT part of `identity` below and not given to
    # `_match`: the primary external id is what makes two mentions of one person the
    # same row, and a second identifier joining that decision would let a provider's
    # secondary link merge two entities the primary says are distinct.
    #
    # The motivating case is a STATED identity a downstream node can act on:
    # `resolve-person-portrait` resolves a Person against Wikidata by name and refuses
    # a name two humans share as `ambiguous`, but short-circuits all of its identity
    # gates when the entity already carries `wikidata:Q…`. Rekognition returns that QID
    # on every recognised face, so the pipeline can state it instead of making the
    # portrait node guess.
    #
    # An empty or unresolvable value is DROPPED rather than written blank: `wikidata:""`
    # is not a weaker claim about identity, it is a false one, and the consumer gate
    # would act on it.
    additional: dict[str, str] = {}
    for key, path in (spec.get("additionalExternalIds") or {}).items():
        key = str(key or "").strip()
        if not key or key == ext_key:
            # The primary owns its namespace. Letting an extra reuse that key would
            # make which one lands depend on dict order.
            continue
        value = _walk(source, str(path or "")) if path else None
        value = str(value).strip() if value is not None else ""
        if value:
            additional[key] = value

    metadata: dict[str, Any] = dict(spec.get("staticMetadata") or {})
    for target, path in (spec.get("metadataPaths") or {}).items():
        value = _walk(source, path)
        if value is not None and str(value).strip() != "":
            metadata[target] = value

    # A flagged candidate is marked NOT verified rather than dropped. The flag
    # exists because the upstream model may re-spell a name it read: the
    # spelling is usually right and occasionally invented, so the honest
    # outcome is a record a reviewer can find, not a silent accept and not a
    # discard of a real person.
    flag_path = spec.get("unverifiedWhenPath")
    unverified = bool(_walk(source, flag_path)) if flag_path else False
    if unverified:
        for target, value in (spec.get("unverifiedMetadata") or {}).items():
            metadata[target] = value

    mint_key = ""
    if spec.get("mintKeyTemplate"):
        mint_key = _render(
            str(spec["mintKeyTemplate"]),
            source,
            {
                **extra,
                "entityTypeId": str(spec.get("entityTypeId") or ""),
                "normalizedName": normalize_name(name),
            },
        )

    return {
        "name": name,
        "aliases": aliases,
        "mint_key": mint_key,
        "external_id_key": ext_key,
        "external_id_value": ext_value,
        "additional_external_ids": additional,
        "metadata": metadata,
        "unverified": unverified,
        # External id first: it is the only key that survives a rename. The ADDITIONAL
        # ids are deliberately absent from this — identity is one decision, and it
        # belongs to the primary.
        "identity": ext_value or name.casefold(),
    }


def _search(ctx: NodeContext, *, entity_type_id: str, query: str, page_size: int) -> list[dict]:
    """One candidate search against the Entity Service."""
    response = ctx.http.get(
        f"{_entities_base_url()}/v1/entities",
        params={"q": query, "type": entity_type_id, "pageSize": str(page_size)},
    )
    if not 200 <= response.status_code < 300:
        try:
            detail = (response.json().get("error") or {}).get("message", "")
        except Exception:  # noqa: BLE001
            detail = ""
        raise RuntimeError(
            f"collect-entities: entity search failed with status "
            f"{response.status_code}. {detail}".strip()
        )
    return ((response.json() or {}).get("data") or {}).get("items") or []


def _find_existing(
    ctx: NodeContext,
    *,
    entity_type_id: str,
    candidate: dict[str, Any],
    page_size: int,
) -> dict[str, Any] | None:
    """Search the Entity Service and verify a hit in-node, or return ``None``.

    Searches by external id, then by name, then by EACH alias, stopping at the
    first verified hit. The alias queries are what make a second asset converge
    on the first: an external id built from an asset-scoped handle (a diarization
    speaker label) can never match across assets by construction, so the only
    cross-asset keys are the name and the aliases — and we already carry the
    verbatim spelling the source actually used as an alias. Searching only by the
    display name threw that away in one direction: asset 2 spelling a surname the
    way asset 1's ALIAS spells it would have missed.

    Verification is unchanged and stays exact. A wider search only ever raises
    recall; it never loosens what counts as a match, because a wrong merge (two
    real people under one name) is far more expensive than a duplicate the
    platform's identity resolution can still converge later.
    """
    queries: list[str] = []
    for q in [candidate["external_id_value"], candidate["name"], *candidate["aliases"]]:
        if q and q not in queries:
            queries.append(q)

    for query in queries:
        hit = _verify(
            _search(ctx, entity_type_id=entity_type_id, query=query, page_size=page_size),
            name=candidate["name"],
            ext_key=candidate["external_id_key"],
            ext_value=candidate["external_id_value"],
            aliases=candidate["aliases"],
        )
        if hit:
            return hit
    return None


def _create_operation(
    *, ref: str, entity_type_id: str, candidate: dict[str, Any]
) -> dict[str, Any]:
    """The batch ``create`` operation for one candidate (sent with the batch's run).

    Additional external ids (1.2.0) are written here and ONLY here, which is the same
    rule `metadata` already follows: an entity the search MATCHED keeps what it has.
    That is a real limitation rather than an oversight — a match means another run
    already stated this entity's identity, and overwriting it from a later, weaker
    source is how an identifier silently changes owner. An existing entity that needs
    a new identifier is a repair, not a collection.
    """
    external_ids: dict[str, str] = dict(candidate.get("additional_external_ids") or {})
    if candidate["external_id_key"] and candidate["external_id_value"]:
        # Written LAST so the primary wins any collision the filter above missed.
        external_ids[candidate["external_id_key"]] = candidate["external_id_value"]

    payload: dict[str, Any] = {
        "entityTypeId": entity_type_id,
        "name": candidate["name"],
        "aliases": candidate["aliases"],
        "externalIds": external_ids,
        "metadata": candidate["metadata"],
    }
    if candidate.get("mint_key"):
        # 1.3.0: minted by key. A repeat (a concurrent run that missed the same
        # search) converges on the existing row, which the batch reports as `existed`,
        # instead of creating a twin.
        payload["mintKey"] = candidate["mint_key"]
    return {"ref": ref, "type": "create", "payload": payload}


#: Stands in for an entity id until the batch that creates it has been written.
_PENDING = "pending:"


#: Pages one entity's outgoing links may span before the read refuses to decide.
_ENTITY_LINK_MAX_PAGES = 50


def _existing_entity_edges(ctx: NodeContext, entity_id: str) -> set[tuple[str, str]]:
    """One entity's existing outgoing links as ``{(relationship_type, target_id)}``.

    ``GET /entities/{id}/relationships?direction=outgoing`` returns only the links the
    entity is the source of, a page at a time; every page is read, following
    ``nextCursor`` (1.5.2). A person linked
    from every hour of a live source holds thousands of incoming links, and reading them
    with the outgoing ones answered 504. ``source_id == entity_id`` is still checked, so
    a service that ignores the parameter reads the same.
    """
    found: set[tuple[str, str]] = set()
    cursor = ""
    for _ in range(_ENTITY_LINK_MAX_PAGES):
        params = {"direction": "outgoing", "pageSize": "500"}
        if cursor:
            params["cursor"] = cursor
        response = ctx.http.get(
            f"{_entities_base_url()}/v1/entities/{entity_id}/relationships",
            params=params,
        )
        if response.status_code == 404:
            return set()
        if not 200 <= response.status_code < 300:
            raise RuntimeError(
                f"collect-entities: reading entity {entity_id}'s existing links failed "
                f"with status {response.status_code}."
            )
        data = (response.json() or {}).get("data") or {}
        for row in data.get("items") or []:
            if str(row.get("sourceId") or "") == entity_id:
                found.add(
                    (
                        str(row.get("relationshipType") or ""),
                        str(row.get("targetId") or ""),
                    )
                )
        cursor = str((data.get("pagination") or {}).get("nextCursor") or "")
        if not cursor:
            return found
    raise RuntimeError(
        f"collect-entities: entity {entity_id}'s outgoing links did not end within "
        f"{_ENTITY_LINK_MAX_PAGES} pages."
    )


def _link_entities_operation(
    *, ref: str, source_id: str, target_id: str, relationship_type: str, metadata: dict[str, Any]
) -> dict[str, Any]:
    """The batch operation for one entity→entity link. The caller ruled out duplicates."""
    return {
        "ref": ref,
        "type": "addRelationship",
        "payload": {
            "entityId": source_id,
            "relationshipType": relationship_type,
            "targetEntityId": target_id,
            "metadata": metadata,
        },
    }


def _existing_asset_edges(ctx: NodeContext, asset_id: str) -> set[tuple[str, str]]:
    """The asset's existing typed links as ``{(relationship_type, entity_id)}``.

    Read once per invocation because the Entity Service offers no other way to
    stay idempotent: it mints a fresh ``rel-{uuid}`` for every link and enforces
    no uniqueness, so posting the same edge twice creates a SECOND relationship
    row and bumps the entity's counter again. There is no 409.

    This function replaces exactly that mistaken assumption. The previous version
    posted blind and treated a 409 as "already linked, a re-run" — a branch the
    service never takes, which meant every redrive silently doubled the asset's
    edges and its relationship counts.

    Paged: the route caps a page and the same asset accumulates a link per
    distinct entity, which on a 47-minute programme already exceeds the default.
    """
    found: set[tuple[str, str]] = set()
    cursor = ""
    while True:
        params = {"pageSize": "200"}
        if cursor:
            params["cursor"] = cursor
        response = ctx.http.get(
            f"{_entities_base_url()}/v1/entities/assets/{asset_id}/relationships", params=params
        )
        if response.status_code == 404:
            return found  # no links yet is a shape, not an error
        if not 200 <= response.status_code < 300:
            raise RuntimeError(
                f"collect-entities: reading the asset's existing links failed with "
                f"status {response.status_code}."
            )
        payload = (response.json() or {}).get("data") or {}
        for group in payload.get("groups") or []:
            rel = str(group.get("relationshipType") or "")
            for link in group.get("links") or []:
                found.add((rel, str(link.get("entityId") or "")))
        pagination = payload.get("pagination") or {}
        cursor = str(pagination.get("nextCursor") or "")
        if not cursor:
            return found


def _link_asset_operation(
    *,
    ref: str,
    asset_id: str,
    entity_id: str,
    relationship_type: str,
    metadata: dict[str, Any],
) -> dict[str, Any]:
    """The batch operation linking the asset to a collected entity.

    Why this belongs here and not in the per-item step. An edge from the ASSET is
    a fact about the whole asset, so a per-item loop would try to create it once
    per item: a presenter appearing in nine items would produce nine relationship
    rows for one edge. The graph MERGE is idempotent, but the relationship record
    is not.

    An asset-scoped relationship (one whose ``sourceTypes`` is ``["asset"]``)
    therefore belongs here, in the step that sees the whole list, rather than in a
    per-item processor. It is also what lets the per-item step declare
    ``item_isolated`` truthfully instead of optimistically.
    """
    return {
        "ref": ref,
        "type": "addAssetRelationship",
        "payload": {
            "assetId": asset_id,
            "relationshipType": relationship_type,
            "targetEntityId": entity_id,
            "metadata": metadata,
        },
    }


def _resolve_asset_id(config: dict[str, Any], data: dict[str, Any]) -> str:
    """Resolve the asset id used by external-id templates."""
    configured = config.get("assetId")
    if isinstance(configured, str) and configured.strip():
        return configured.strip()
    detail = data.get("detail") if isinstance(data, dict) else None
    for candidate in (
        (detail or {}).get("asset_id") if isinstance(detail, dict) else None,
        (detail or {}).get("assetId") if isinstance(detail, dict) else None,
        data.get("asset_id"),
        data.get("assetId"),
    ):
        if isinstance(candidate, str) and candidate.strip():
            return candidate.strip()
    return ""


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Find-or-create every distinct entity a list of items refers to."""
    log = ctx.logger or logger
    config = dict(ctx.config)
    data = inputs.data or {}
    # Provenance for every entity this run creates: this run and every model call
    # whose output named the entities (the lower-thirds case carries two prompts).
    produced_by_body = produced_by(ctx, inputs, data)

    specs = config.get("collect")
    if not isinstance(specs, list) or not specs:
        raise ValueError("collect-entities: 'collect' must be a non-empty array of specs")

    asset_id = _resolve_asset_id(config, data)
    extra = {"assetId": asset_id}
    page_size = int(config.get("pageSize") or _DEFAULT_PAGE_SIZE)

    root = _walk(data, config.get("sourcePath") or None)
    if root is None:
        root = data
    # An LLM node returns the answer verbatim, so the analysis may still be a
    # JSON string; parse it rather than failing on a shape nothing walked into.
    if isinstance(root, str):
        import json as _json

        try:
            root = _json.loads(root)
        except ValueError as exc:
            raise ValueError(
                f"collect-entities: sourcePath {config.get('sourcePath')!r} is a string "
                "that is not JSON"
            ) from exc

    items = _as_list(_walk(root, config.get("listPath") or None))
    if not items and config.get("failOnEmpty", True):
        raise ValueError(
            f"collect-entities: no items at sourcePath={config.get('sourcePath')!r} "
            f"listPath={config.get('listPath')!r}"
        )

    # 1.3.0 — resolve-only (a shadow run binds evidence to existing people and mints
    # nobody) and the hour's `names` document. The `names` slot is optional: in a
    # pipeline that keeps no pipeline-scope state the compiler gives the node no
    # state block, so `ctx.state.enabled` is false (and `ctx.state` is absent in a
    # unit test that wires none) and the node runs without memory. When state is
    # enabled every call goes through, so a state FAILURE raises and is never read
    # as "no names".
    resolve_only = bool(config.get("resolveOnly"))
    state = getattr(ctx, "state", None)
    names_scope = state.pipeline() if state is not None and state.enabled else None
    names_doc = names_scope.get(NAMES_SLOT) if names_scope is not None else None
    known_names: dict[str, Any] = dict(
        ((names_doc.value if names_doc is not None else None) or {}).get("entries") or {}
    )
    new_names: dict[str, dict[str, Any]] = {}
    from_state = 0
    #: 1.5.0 — entries refused because their entity is another person (requireSameName).
    require_same_name = config.get("requireSameName") is True
    names_rejected = 0
    unresolved: list[dict[str, Any]] = []
    # Every write goes through the entity batch client: creates in one phase, links in
    # the next. It chunks at 100, derives batchIds from this run and step (so a redrive
    # replays, for the 24 hours the service remembers), carries the run as provenance
    # and resubmits only what the service did not attempt. Built lazily so a node with
    # nothing to write never needs the service URL.
    batch_holder: list[EntityBatchClient] = []

    def batch() -> EntityBatchClient:
        if not batch_holder:
            batch_holder.append(
                EntityBatchClient(
                    ctx.http,
                    _entities_base_url(),
                    run=produced_by_body or None,
                    step=str(
                        getattr(ctx, "step_name", "") or getattr(ctx, "instance_id", "") or ""
                    ),
                )
            )
        return batch_holder[0]

    #: Creates queued in the first pass, written together before the second.
    queued_creates: list[dict[str, Any]] = []

    lookup: dict[str, dict[str, Any]] = {}
    #: 1.4.0 — (entity type, folded name or alias) -> the ONE record this run holds
    #: for it, across every spec. Shares the record objects of ``lookup``.
    by_type: dict[tuple[str, str], dict[str, Any]] = {}
    #: pending create ref -> its queued operation, so a later keyed candidate can
    #: give an unkeyed queued create its mint key.
    queued_by_ref: dict[str, dict[str, Any]] = {}
    #: id(record) -> the external ids that record is known to hold in this run, so a
    #: name-only shared match never overrides an exact id.
    ids_by_record: dict[int, dict[str, str]] = {}
    created = matched = skipped = asset_edges = excluded_count = 0
    asset_edges_existing = 0
    #: (key, external_id) -> case-folded name of the FIRST claimant.
    claims: dict[tuple[str, str], str] = {}
    conflicts: list[dict[str, Any]] = []
    #: Asset edges owed, accumulated in the first pass and written in the second.
    #: Keyed on (relationship_type, entity_id) so one distinct entity owes one
    #: edge no matter how many items mentioned it.
    owed_edges: dict[tuple[str, str], dict[str, Any]] = {}
    #: Entity→entity edges owed, keyed on (relationship_type, source_entity_id,
    #: target_key, case-folded target name). The target is stored by NAME rather
    #: than by id because the spec that resolves it may not have run yet — the second pass
    #: happens after every spec, so by then the lookup can answer.
    owed_entity_edges: dict[tuple[str, str, str, str], dict[str, Any]] = {}
    entity_edges = entity_edges_existing = 0
    unresolved_entity_edges: list[dict[str, Any]] = []

    for spec in specs:
        key = str(spec.get("key") or "").strip()
        entity_type_id = str(spec.get("entityTypeId") or "").strip()
        if not key or not entity_type_id:
            raise ValueError("collect-entities: every spec needs 'key' and 'entityTypeId'")
        bucket = lookup.setdefault(key, {})

        # Names to skip because another list ALREADY carries them, gathered from
        # the whole item list before collecting anything.
        #
        # Measured need: the extraction reports a presenter both as a speaking
        # participant and among the people a segment names aloud, and the two
        # must not become two people — one of which would also acquire a
        # "mentions" edge pointing at someone who actually speaks.
        #
        # The scope is the WHOLE list, not one item, because that is where the
        # overlap actually lives. On one real programme the four overlapping
        # names appear as participant in one segment and as a mention in a
        # different one, and zero segments contain a name in both of their own
        # lists; scoping the check to a single item left the option inert on the
        # exact data it was written for. Within one asset a name that speaks
        # anywhere is a speaker everywhere — the same assumption the diarization
        # handle already makes — so the wider scope is the correct one and it
        # subsumes the per-item case rather than trading it away.
        #
        # Aliases count too (1.1.2). The participant's NAME is often the corrected
        # spelling — merge-onscreen-names promotes the lower-third caption — while
        # the mention keeps the transcript's rendering. On one programme the host
        # spoke as "Joe Matthew", his caption read "JOE MATHIEU", the participant
        # became "Joe Mathieu", and the mention "Joe Matthew" was compared against
        # names only, so it slipped through, resolved to the host via his alias, and
        # gave him a "mentions" edge on his own show. The aliases come from the
        # spec that collects the excluded list (same itemsPath), so the comparison
        # uses exactly the spellings that list's entities are stored under.
        excluded: set[str] = set()
        exclude = spec.get("excludeMatching")
        if isinstance(exclude, dict):
            exclude_path = exclude.get("itemsPath") or None
            exclude_alias_paths: list[str] = []
            for owner in specs:
                if (
                    owner is not spec
                    and owner.get("itemsPath") == exclude_path
                    and owner.get("entityTypeId") == spec.get("entityTypeId")
                ):
                    exclude_alias_paths = list(owner.get("aliasPaths") or [])
                    break
            for item in items:
                for other in _as_list(_walk(item, exclude_path)):
                    if not isinstance(other, dict):
                        other = {"value": other}
                    names = [_walk(other, exclude.get("namePath") or spec.get("namePath"))]
                    names += [_walk(other, path) for path in exclude_alias_paths]
                    for name in names:
                        if name is not None and str(name).strip():
                            excluded.add(str(name).strip().casefold())
            excluded_entity_ids = _resolved_entity_ids(lookup, specs, spec, exclude_path)
        else:
            excluded_entity_ids = set()

        for item in items:
            for source in _as_list(_walk(item, spec.get("itemsPath") or None)):
                if not isinstance(source, dict):
                    # A bare string list (e.g. ["Politics"]) is a legitimate
                    # shape; wrap it so namePath can address it as a field.
                    source = {"value": source}
                candidate = _build_candidate(spec, source, extra)
                if candidate is None:
                    skipped += 1
                    continue
                # The same person reached through two lists is one person. The
                # stronger list wins by declaration: the spec that does NOT
                # declare excludeMatching keeps the source, so the participant —
                # who carries a speaker handle and an affiliation — stays and the
                # bare mention drops. Nothing is lost by dropping it: the edge it
                # would have contributed is redundant beside the one the speaking
                # side already creates, and both rest on the same evidence.
                if candidate["name"].casefold() in excluded:
                    excluded_count += 1
                    continue
                identity = candidate["identity"]

                # The conflict check MUST precede the already-seen short circuit.
                # Testing the bucket first is what hid the bug: a second person
                # sharing a handle looks like a repeat of the first and is
                # skipped before anyone asks whether the NAME also matches.
                #
                # The SAME external id arriving with a DIFFERENT name is not a
                # duplicate, it is a CONFLICT: the upstream producer gave two
                # people one handle. Found on real material — a diarization run
                # labelled two different guests SPEAKER_00, and keying on the
                # handle alone silently discarded the second person entirely.
                #
                # So the handle goes to the first claimant and the second is
                # still created, by name, WITHOUT the contested handle, and the
                # clash is reported. Dropping a named person is the one outcome
                # that is never acceptable: a wrong handle can be repaired, an
                # absent person cannot even be noticed.
                claimed = claims.get((key, candidate["external_id_value"]))
                if (
                    candidate["external_id_value"]
                    and claimed
                    and not _same_person(claimed, candidate["name"])
                ):
                    conflicts.append(
                        {
                            "key": key,
                            "external_id": candidate["external_id_value"],
                            "held_by": claimed,
                            "also_claimed_by": candidate["name"],
                        }
                    )
                    candidate = {
                        **candidate,
                        "external_id_key": "",
                        "external_id_value": "",
                        "identity": candidate["name"].casefold(),
                    }
                    identity = candidate["identity"]
                elif candidate["external_id_value"]:
                    claims[(key, candidate["external_id_value"])] = candidate["name"].casefold()

                if identity in bucket:
                    continue  # already resolved in THIS invocation — no race

                # The same NAME under a second handle, already resolved in THIS run, is
                # the same person: diarization routinely splits one voice into two speaker
                # labels. Found on a test deployment — Jamie Dimon as SPEAKER_00 and SPEAKER_01 became two
                # person entities. The handle made them two identities here, and the name
                # search below, which would have converged them, ran a second after the
                # first create and before the Entity Service had indexed it. Reuse the
                # record rather than asking the index. Exact case-folded equality only, the
                # same bar `_verify` sets, so this never merges two different people.
                record = bucket.get(candidate["name"].casefold())
                refused: dict[str, Any] | None = None
                if (
                    require_same_name
                    and record is not None
                    and not _names_agree(record.get("name"), candidate)
                ):
                    # 1.5.0: another handle indexed this name onto an entity that is
                    # someone else (resolved by that handle); it is not this voice.
                    names_rejected += 1
                    refused, record = record, None
                if record is None:
                    # 1.4.0: another spec of this type already resolved or queued this
                    # name (or one of its aliases) in this run. Reuse that record so the
                    # run mints the person once and every bucket gets the same id.
                    record = _shared_record(by_type, entity_type_id, candidate)
                    if (
                        require_same_name
                        and record is not None
                        and not _names_agree(record.get("name"), candidate)
                    ):
                        names_rejected += 0 if record is refused else 1
                        record = None
                    exact = known_names.get(_names_key(entity_type_id, identity))
                    if (
                        record is not None
                        and identity != candidate["name"].casefold()
                        and isinstance(exact, dict)
                        and exact.get("entity_id")
                        and str(exact["entity_id"]) != str(record.get("entity_id"))
                    ):
                        # An earlier window remembered this exact handle on another
                        # entity: the handle outranks the shared name.
                        record = None
                    if record is not None and not _shared_primary_holds(
                        ctx,
                        record,
                        candidate,
                        entity_type_id=entity_type_id,
                        held_ids=ids_by_record.get(id(record), {}),
                        page_size=page_size,
                    ):
                        record = None
                    if record is not None:
                        matched += 1
                        _adopt_candidate_keys(
                            queued_by_ref,
                            record,
                            candidate,
                            ids_by_record.setdefault(id(record), {}),
                        )
                        # This bucket's own entry: the same entity (and pending ref, which
                        # the batch resolves in every bucket), with this candidate's flag.
                        record = {**record, "unverified": candidate["unverified"]}
                name_key = _names_key(entity_type_id, candidate["name"].casefold())
                identity_key = _names_key(entity_type_id, identity)
                if require_same_name:
                    # 1.5.0: an entry naming another person is stale; resolve afresh.
                    remembered = None
                    for state_key in dict.fromkeys((identity_key, name_key)):
                        entry = known_names.get(state_key)
                        if not isinstance(entry, dict) or not entry.get("entity_id"):
                            continue
                        if _names_agree(entry.get("name"), candidate):
                            remembered = entry
                            break
                        names_rejected += 1
                else:
                    remembered = known_names.get(identity_key) or known_names.get(name_key)
                if record is None and isinstance(remembered, dict) and remembered.get("entity_id"):
                    # Resolved by an earlier window of this hour: no search, no create.
                    from_state += 1
                    matched += 1
                    record = {
                        "entity_id": str(remembered["entity_id"]),
                        "entity_type_id": str(remembered.get("entity_type_id") or entity_type_id),
                        "name": str(remembered.get("name") or candidate["name"]),
                        "matched": True,
                        "unverified": candidate["unverified"],
                    }
                if record is None:
                    existing = _find_existing(
                        ctx,
                        entity_type_id=entity_type_id,
                        candidate=candidate,
                        page_size=page_size,
                    )
                    if existing:
                        entity = existing
                        matched += 1
                        was_matched = True
                    elif resolve_only:
                        # Nothing is minted in resolve-only mode: the person is not
                        # known yet, and is reported so the caller can see why no
                        # evidence was bound.
                        unresolved.append(
                            {
                                "key": key,
                                "entity_type_id": entity_type_id,
                                "name": candidate["name"],
                            }
                        )
                        continue
                    else:
                        # Queued, not written: the id is filled in once the batch has
                        # run. Nothing in this pass needs it (the in-run twin check
                        # reads the bucket, never the service).
                        create_ref = f"create-{len(queued_creates)}"
                        operation = _create_operation(
                            ref=create_ref, entity_type_id=entity_type_id, candidate=candidate
                        )
                        queued_creates.append(operation)
                        queued_by_ref[create_ref] = operation
                        entity = {
                            "entityId": f"{_PENDING}{create_ref}",
                            "entityTypeId": entity_type_id,
                            "name": candidate["name"],
                        }
                        created += 1
                        was_matched = False

                    record = {
                        "entity_id": entity.get("entityId") or "",
                        "entity_type_id": entity.get("entityTypeId") or entity_type_id,
                        "name": entity.get("name") or candidate["name"],
                        "matched": was_matched,
                        "unverified": candidate["unverified"],
                    }
                    ids_by_record[id(record)] = (
                        {str(k): str(v) for k, v in (entity.get("externalIds") or {}).items()}
                        if was_matched
                        else _candidate_external_ids(candidate)
                    )
                    if record["entity_id"]:
                        remembered_record = {
                            "entity_id": record["entity_id"],
                            "entity_type_id": record["entity_type_id"],
                            "name": record["name"],
                        }
                        new_names[identity_key] = remembered_record
                        if not require_same_name or _names_agree(record["name"], candidate):
                            new_names.setdefault(name_key, remembered_record)
                # Indexed under BOTH keys so the downstream per-item step can
                # look up by whichever it holds, without re-implementing this
                # node's identity rule. Duplicating a pointer is cheap;
                # duplicating a rule drifts.
                if record["entity_id"]:
                    # Every accepted record, a shared or in-bucket reuse included, is
                    # remembered under this candidate's name and handle, so a later
                    # window naming the handle differently finds it before the index does.
                    staged = {
                        "entity_id": record["entity_id"],
                        "entity_type_id": record["entity_type_id"],
                        "name": record["name"],
                    }
                    new_names.setdefault(identity_key, staged)
                    # 1.5.0: a name is remembered only on an entity it names, so a voice
                    # resolved by handle to someone else never teaches the name.
                    if not require_same_name or _names_agree(record["name"], candidate):
                        new_names.setdefault(name_key, staged)
                bucket[identity] = record
                bucket.setdefault(candidate["name"].casefold(), record)
                for folded in _folded_names(candidate):
                    by_type.setdefault((entity_type_id, folded), record)

                # Asset-level edge, noted now and written in the second pass. Once per
                # DISTINCT entity, never once per item. Declared per spec so the
                # node still names no domain.
                asset_edge = spec.get("assetEdge")
                if asset_edge and asset_id and record["entity_id"] in excluded_entity_ids:
                    # Different spelling, same person: the mention resolved to an
                    # entity the excluded list already collected (an alias learned
                    # on an earlier asset, say). The name check above cannot see
                    # that; the resolved id can. The entity stays in the lookup —
                    # it is the same record — only the redundant edge is dropped.
                    excluded_count += 1
                    asset_edge = None
                if asset_edge and asset_id and record["entity_id"]:
                    rel = str(asset_edge.get("relationshipType") or "").strip()
                    if rel:
                        owed_edges.setdefault(
                            (rel, record["entity_id"]),
                            dict(asset_edge.get("metadata") or {}),
                        )

                # Entity→entity edges belong here for the same reason the asset
                # edges do. An affiliation is a fact about the PERSON, not about
                # the item that happened to state it, so a per-item processor
                # would race: two concurrent iterations both read "not linked"
                # and both create it. Only a step that sees the whole list can
                # deduplicate it, and this is that step.
                for entity_edge in spec.get("entityEdges") or []:
                    rel = str(entity_edge.get("relationshipType") or "").strip()
                    target_key = str(entity_edge.get("targetKey") or "").strip()
                    if not rel or not target_key or not record["entity_id"]:
                        continue
                    target_name = _walk(source, entity_edge.get("targetNamePath"))
                    target_name = str(target_name).strip() if target_name is not None else ""
                    if not target_name:
                        continue  # nothing was stated, so nothing is missing
                    owed_entity_edges.setdefault(
                        (rel, record["entity_id"], target_key, target_name.casefold()),
                        {
                            "metadata": _metadata_for_edge(entity_edge, source),
                            "target_name": target_name,
                            "source_name": record["name"],
                        },
                    )

    # --- second pass: every entity now exists, so wire the edges ----------------
    #
    # Deliberately AFTER the whole entity pass rather than interleaved with it.
    # An edge is only meaningful once both endpoints exist, and the endpoint set
    # is not known until the last item has been walked: the same person turns up
    # in most items, and an entity found to already exist must be linked, not
    # created again. Splitting the phases makes that the normal path instead of a
    # special case — the first pass answers "which entities are there", the second answers
    # "which links are missing", and neither has to reason about the other.
    #
    # It also makes the existing-link read exact. Interleaved, the read happened
    # at whatever point the first asset edge came up, so it could miss links
    # created moments later by the same run; done here it happens once, after all
    # the creates, and one comparison decides every edge.
    if resolve_only:
        # Resolve-only writes no edge: a shadow run must leave the graph as it was.
        owed_edges.clear()
        owed_entity_edges.clear()
    if queued_creates:
        outcomes = batch().submit(queued_creates, phase="entities")
        real_ids = {o.ref: str(o.result.get("entityId") or "") for o in outcomes}
        for bucket in lookup.values():
            for record in bucket.values():
                pending = str(record.get("entity_id") or "")
                if pending.startswith(_PENDING):
                    record["entity_id"] = real_ids.get(pending[len(_PENDING) :], "")

        def _real(entity_id: str) -> str:
            if entity_id.startswith(_PENDING):
                return real_ids.get(entity_id[len(_PENDING) :], "")
            return entity_id

        owed_edges = {(rel, _real(eid)): meta for (rel, eid), meta in owed_edges.items()}
        owed_entity_edges = {
            (rel, _real(source), target_key, folded): owed
            for (rel, source, target_key, folded), owed in owed_entity_edges.items()
        }
        # The hour's `names` document remembers the real id, never the placeholder.
        new_names = {
            key: {**remembered, "entity_id": _real(str(remembered.get("entity_id") or ""))}
            for key, remembered in new_names.items()
        }
        new_names = {k: v for k, v in new_names.items() if v["entity_id"]}
        # A keyed mint (1.3.0) that converged on an entity another run had just made
        # was found, not created, so it is counted as matched.
        converged = sum(1 for o in outcomes if o.result.get("existed"))
        created -= converged
        matched += converged

    #: Link operations queued by the second pass, written together at the end.
    queued_links: list[dict[str, Any]] = []
    asset_link_refs: set[str] = set()
    if owed_edges:
        existing_edges = _existing_asset_edges(ctx, asset_id)
        for (rel, entity_id), metadata in owed_edges.items():
            if (rel, entity_id) in existing_edges:
                asset_edges_existing += 1
                continue
            link_ref = f"asset-link-{len(queued_links)}"
            asset_link_refs.add(link_ref)
            queued_links.append(
                _link_asset_operation(
                    ref=link_ref,
                    asset_id=asset_id,
                    entity_id=entity_id,
                    relationship_type=rel,
                    metadata=metadata,
                )
            )
            existing_edges.add((rel, entity_id))
            asset_edges += 1

    #: entity id -> its existing outgoing links, read once per source.
    seen_links: dict[str, set[tuple[str, str]]] = {}
    for (rel, source_id, target_key, target_folded), owed in owed_entity_edges.items():
        target = (lookup.get(target_key) or {}).get(target_folded)
        if not isinstance(target, dict) or not target.get("entity_id"):
            # The target was never collected — usually because no spec declares
            # that key. Reported, never invented: the graph projection would
            # accept the edge and silently drop it.
            unresolved_entity_edges.append(
                {
                    "relationship_type": rel,
                    "from": owed["source_name"],
                    "to": owed["target_name"],
                    "target_key": target_key,
                }
            )
            continue
        target_id = str(target["entity_id"])
        if target_id == source_id:
            continue  # a self-link every shipped type forbids
        if source_id not in seen_links:
            seen_links[source_id] = _existing_entity_edges(ctx, source_id)
        if (rel, target_id) in seen_links[source_id]:
            entity_edges_existing += 1
            continue
        queued_links.append(
            _link_entities_operation(
                ref=f"entity-link-{len(queued_links)}",
                source_id=source_id,
                target_id=target_id,
                relationship_type=rel,
                metadata=owed["metadata"],
            )
        )
        seen_links[source_id].add((rel, target_id))
        entity_edges += 1

    if queued_links:
        # One ordered write for every link. A link the service already holds (a
        # redrive of this run, or an edge another writer made) comes back as existing
        # rather than as a second row, so it is moved between the counters.
        for outcome in batch().submit(queued_links, phase="links"):
            if outcome.status != "replayed" and not outcome.result.get("existed"):
                continue
            if outcome.ref in asset_link_refs:
                asset_edges, asset_edges_existing = asset_edges - 1, asset_edges_existing + 1
            else:
                entity_edges, entity_edges_existing = entity_edges - 1, entity_edges_existing + 1
    names_written = 0
    if names_scope is not None and new_names:
        # `update` re-reads on a conflict and re-applies, so two runs of one hour that
        # resolved different people both land; merging by key makes it idempotent.
        def _merge_names(value: dict[str, Any] | None) -> Any:
            entries = dict(((value or {}).get("entries")) or {})
            changed = {k: v for k, v in new_names.items() if entries.get(k) != v}
            if not changed:
                return NO_CHANGE
            entries.update(changed)
            return {"schema": _NAMES_SCHEMA, "entries": entries}

        names_scope.update(NAMES_SLOT, _merge_names)
        names_written = len(new_names)

    log.info(
        JOURNAL_COLLECTED,
        extra={
            # NOT "created": that is a reserved LogRecord attribute, and
            # Logger.makeRecord raises KeyError("Attempt to overwrite 'created'
            # in LogRecord") rather than shadowing it. The node's OUTPUT keeps the
            # plain name — it is part of the contract downstream reads — so only
            # the log field is prefixed.
            "entities_created": created,
            "matched": matched,
            "skipped_unnamed": skipped,
            "skipped_excluded": excluded_count,
            "handle_conflicts": len(conflicts),
            "asset_edges": asset_edges,
            "asset_edges_existing": asset_edges_existing,
            "entity_edges": entity_edges,
            "entity_edges_existing": entity_edges_existing,
            "entity_edges_unresolved": len(unresolved_entity_edges),
            "from_names_state": from_state,
            "names_state_rejected": names_rejected,
            "names_written": names_written,
            "resolve_only": resolve_only,
            "unresolved": len(unresolved),
            "keys": {k: len(v) for k, v in lookup.items()},
            "item_count": len(items),
            "asset_id": asset_id,
            "tenant_id": ctx.tenant_id,
            "execution_id": ctx.execution_id,
        },
    )

    return NodeOutput(
        data={
            "lookup": lookup,
            "created": created,
            "matched": matched,
            "skipped_unnamed": skipped,
            # Sources dropped because the same name is already carried by
            # another list on the same item. Counted so the exclusion is
            # visible instead of being an unexplained gap in the totals.
            "skipped_excluded": excluded_count,
            # A handle two people claimed. Reported, never silently resolved.
            "asset_edges": asset_edges,
            # Already present, so a redrive is a no-op instead of a doubling.
            "asset_edges_existing": asset_edges_existing,
            "entity_edges": entity_edges,
            "entity_edges_existing": entity_edges_existing,
            # Declared but with no collected target. Reported because the graph
            # projection would accept the edge and drop it silently.
            "entity_edges_unresolved": unresolved_entity_edges,
            "conflicts": conflicts,
            # 1.3.0: resolutions answered by the hour's `names` state (no search),
            # and, in resolve-only mode, the names nothing existing matched.
            "from_names_state": from_state,
            # 1.5.0: names-state entries and in-run name matches refused because the
            # entity is another person (requireSameName; 0 with it off).
            "names_state_rejected": names_rejected,
            "unresolved": unresolved,
            "item_count": len(items),
            "asset_id": asset_id,
            # Pass the items through so a following map-items can resolve
            # items_path against THIS node without reaching back upstream.
            "items": items,
        }
    )
