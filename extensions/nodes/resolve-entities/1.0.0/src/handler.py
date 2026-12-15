"""Resolve Entities node handler (1.1.0) — find or create the entities a list of
analysis items refers to, once per identity, and emit a lookup map.

The node opens merge reviews by default: one ``identity_merge`` review per pair of
people the Entity Service could not tell apart, waiting unassigned in the Identity queue
(``mergeReviewQueueId`` picks another queue). Teams reach reviews through queue
membership. The request and its error
mapping come from ``medialake_node_core.reviews``.

Resolve Entities is Collect Entities 1.2.1 under a name that says what it does, plus
identity keys and resolution outcomes.

**1.1.0** adds two opt-in spec options carried over from the lower-third branch:
``claimEvidencePaths`` (a contested external id goes to the claimant with transcript
evidence) and ``excludeMatching.resolveExcluded`` (an excluded name still resolves to
the excluding list's entity). Both are described below.

**What changed from collect-entities 1.2.1 (1.0.0)**

* **Identity keys.** Every create carries the ``mintKey`` that
  :func:`medialake_node_core.entity_identity.choose_identity` builds for the spec's
  resolution policy, so a create the Entity Service has seen before (another asset,
  another run, a parallel step) returns that entity instead of a duplicate, and one
  whose entity was merged returns the survivor. The search below no longer has to
  win the race against the search index's lag.
* **Resolution policy per spec** (``resolution``: ``auto``, ``resolve``,
  ``corroborate``, ``create``; ``auto`` is ``corroborate`` for person types). Under
  ``corroborate`` an existing entity found by NAME or ALIAS is only used when one of
  the spec's ``corroborateWith`` fields agrees with it (an external id still matches
  on its own). A person with no corroborating value is created on its own and flagged
  ``uncorroborated``: two people who share a name are never merged on the name alone.
  ``corroborateWith`` values are also written to the entity's metadata, so the next
  run can corroborate against them.
* **Outcome flags.** Every lookup record carries ``resolution`` (``outcome``,
  ``resolved``, ``basis``, ``identityKey``), and the output counts each outcome.
* **Resolve only.** ``edges: skip`` returns the lookup without writing any edge, for a
  pipeline that links in a later step.

Everything else (the two phases, the batch writes, excludeMatching, handle conflicts,
in-run twins, entity edges) is unchanged; the reasons below are 1.2.1's.

**Collect Entities 1.2.1's design notes**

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

**A contested external id (1.1.0).** Two different people claiming one external id
is a conflict, and up to 1.2.0 the first claimant always held it. A spec may now
declare ``claimEvidencePaths``: a claimant whose source carries a value at one of
those paths holds the id over one that carries none, and among equals the first
still holds it. Without the option nothing changes.

**An excluded name still resolves (1.1.0).** ``excludeMatching`` drops a source whose
name another list carries anywhere in the programme, so a per-item edge naming it (a
mention of someone who speaks in another item) found no lookup entry and was never
written. With ``excludeMatching.resolveExcluded: true`` the dropped name is indexed in
this spec's bucket under the record the excluding list's own spec resolved. Nothing is
created and no asset edge is added. Without the option nothing changes.
"""

from __future__ import annotations

import logging
import os
import re
import sys
from collections.abc import Callable
from typing import Any

try:
    from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler
except ImportError:  # pragma: no cover - only outside Lambda
    from pathlib import Path

    _LAYER = Path(__file__).resolve().parents[5] / "layers" / "node-middleware-python" / "python"
    sys.path.insert(0, str(_LAYER))
    from node_middleware import NodeContext, NodeInput, NodeOutput, node_handler  # noqa: E402

from medialake_node_core.entity_batch import EntityBatchClient  # noqa: E402
from medialake_node_core.entity_identity import (  # noqa: E402
    POLICIES,
    choose_identity,
    default_policy,
    is_resolved,
    score_candidate,
)
from medialake_node_core.errors import NodePermanentError, NodeTransientError  # noqa: E402
from medialake_node_core.reviews import create_review, review_request  # noqa: E402
from node_middleware.provenance import produced_by  # noqa: E402

logger = logging.getLogger(__name__)

JOURNAL_COLLECTED = "RESOLVE_ENTITIES_RESOLVED"

#: Page size for the candidate search. Generous on purpose: verification happens
#: in-node, so a wider page only costs a little latency and buys recall.
_DEFAULT_PAGE_SIZE = 50


def _entities_base_url() -> str:
    """Entity Service base URL — mirrors create-entity / find-match-entity."""
    base = os.environ.get("ENTITY_SERVICE_URL", "") or os.environ.get("ASSET_SERVICE_URL", "")
    if not base:
        raise RuntimeError(
            "resolve-entities requires ENTITY_SERVICE_URL or ASSET_SERVICE_URL in the environment."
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
    accept: Callable[[dict[str, Any]], bool] | None = None,
) -> dict | None:
    """Return the first candidate that matches EXACTLY (and that *accept* takes), or ``None``.

    *accept* is the policy check. It is applied per candidate rather than to the first
    exact hit, because a search for a common name returns several same-name entities:
    in the dev news sync four mention-only people (no affiliation) ranked above the
    affiliated one, the first was refused as uncorroborated, and the one that agreed was
    never looked at, so a second programme created a duplicate.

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
    ok = accept or (lambda _c: True)
    if ext_key and ext_value:
        for c in candidates:
            if str((c.get("externalIds") or {}).get(ext_key, "")) == ext_value and ok(c):
                return c

    ours = {s.casefold() for s in [name, *(aliases or [])] if s}
    if not ours:
        return None
    for c in candidates:
        theirs = {str(c.get("name") or "").casefold()}
        theirs |= {str(a).casefold() for a in (c.get("aliases") or [])}
        if ours & (theirs - {""}) and ok(c):
            return c
    return None


def _name_tokens(name: str) -> frozenset[str]:
    """Case-folded alphanumeric name tokens.

    Split on anything but letters, digits and apostrophes so a transcription's
    stray spacing ("Anne -Katrine") tokenises the same as the tidy form.
    """

    return frozenset(t for t in re.split(r"[^\w']+", name.casefold()) if t)


def _same_person(a: str, b: str) -> bool:
    """Whether two names for one handle are one person under two renderings.

    A shortened form is not a different person: broadcast says "Haylee Ryons"
    once and "Haylee" for the rest of the hour, and a handle claimed by both is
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


def _evidence_paths(spec: dict[str, Any]) -> list[str]:
    """A spec's ``claimEvidencePaths``, validated. Malformed is a config bug: fatal."""
    paths = spec.get("claimEvidencePaths")
    if not isinstance(paths, list) or not all(isinstance(p, str) and p.strip() for p in paths):
        raise ValueError(
            f"resolve-entities: spec {str(spec.get('key') or '')!r}: claimEvidencePaths "
            f"must be a list of non-empty strings, got {paths!r}"
        )
    return [p.strip() for p in paths]


def _resolve_excluded(spec: dict[str, Any]) -> bool:
    """A spec's ``excludeMatching.resolveExcluded`` (1.1.0), validated.

    Absent is ``False``. Anything but a boolean is a config bug and fatal, checked for
    every spec before the first Entity Service call like ``claimEvidencePaths``.
    """
    exclude = spec.get("excludeMatching")
    if not isinstance(exclude, dict) or "resolveExcluded" not in exclude:
        return False
    value = exclude["resolveExcluded"]
    if not isinstance(value, bool):
        raise ValueError(
            f"resolve-entities: spec {str(spec.get('key') or '')!r}: "
            f"excludeMatching.resolveExcluded must be a boolean, got {value!r}"
        )
    return value


def _declares_resolve_excluded(spec: Any) -> bool:
    return (
        isinstance(spec, dict)
        and isinstance(spec.get("excludeMatching"), dict)
        and "resolveExcluded" in spec["excludeMatching"]
    )


def _owner_record(
    lookup: dict[str, dict[str, Any]],
    owner: dict[str, Any],
    owner_source: dict[str, Any],
    extra: dict[str, str],
) -> dict[str, Any] | None:
    """The record the excluding list's own spec resolved for one of its sources.

    Read through the owner's ``_build_candidate``, so the name rule is the owner's and
    no second one exists. ``None`` when the owner has no name for the source (an
    unnamed participant) or never resolved it.
    """
    candidate = _build_candidate(owner, owner_source, extra)
    if candidate is None:
        return None
    bucket = lookup.get(str(owner.get("key") or "").strip()) or {}
    # By NAME first. The external id is not safe here: when two people claimed one speaker
    # id, the handle points at the claimant that held it, so a lookup by handle returned
    # the other person (one guest's mention resolved to another guest who shared her
    # speaker id). The name index holds this source's own record.
    record = bucket.get(candidate["name"].casefold()) or bucket.get(candidate["identity"])
    return record if isinstance(record, dict) and record.get("entity_id") else None


def _has_evidence(value: Any) -> bool:
    """Whether a value read at an evidence path says anything.

    ``0`` is evidence (a sentence id); ``None``, an empty or blank string, an empty
    list or object, and ``False`` are not.
    """
    if value is None or value is False:
        return False
    if isinstance(value, (list, dict)):
        return bool(value)
    return str(value).strip() != ""


def _evidence_holders(
    spec: dict[str, Any],
    items: list[Any],
    extra: dict[str, str],
    excluded: set[str],
    evidence_paths: list[str],
) -> list[tuple[str, str, bool]]:
    """Who holds each external id when evidence decides, before anything is created.

    The motivating case, measured on a real programme: the analysis named the
    co-anchor once, from his own words, while a caption-only reading put a guest's
    name on his speaker id five times, the FIRST of them before his. First-come gave
    the guest his id. A claimant whose source carries a value at any evidence path
    (the spelling the transcript used, the sentence that named them, a merge's
    transcript-derived fill) has said something a caption alone has not, so it holds
    the id over one that has none. Among equals the first holds it, as before.

    Returns ``(external_id, holder_casefolded, moved)`` per contested or uncontested
    id, where ``moved`` says evidence changed the holder away from a DIFFERENT first
    claimant. Reads only: no Entity Service call.
    """
    first: dict[str, str] = {}
    strong: dict[str, str] = {}
    for item in items:
        for source in _as_list(_walk(item, spec.get("itemsPath") or None)):
            if not isinstance(source, dict):
                source = {"value": source}
            candidate = _build_candidate(spec, source, extra)
            if candidate is None or not candidate["external_id_value"]:
                continue
            if candidate["name"].casefold() in excluded:
                continue
            external_id = candidate["external_id_value"]
            name = candidate["name"].casefold()
            first.setdefault(external_id, name)
            if external_id not in strong and any(
                _has_evidence(_walk(source, path)) for path in evidence_paths
            ):
                strong[external_id] = name
    out: list[tuple[str, str, bool]] = []
    for external_id, first_name in first.items():
        holder = strong.get(external_id, first_name)
        out.append((external_id, holder, not _same_person(holder, first_name)))
    return out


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


def _metadata_for_edge(spec: dict[str, Any], source: dict[str, Any]) -> dict[str, Any]:
    """Static edge metadata merged with values read from the source object."""
    metadata: dict[str, Any] = dict(spec.get("metadata") or {})
    for target, path in (spec.get("metadataPaths") or {}).items():
        value = _walk(source, path)
        if value is not None and str(value).strip() != "":
            metadata[target] = value
    return metadata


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

    # Corroborating values (1.0.0): read from the source, written to the entity's
    # metadata so a later run has something to corroborate against.
    corroboration: dict[str, str] = {}
    for field_path in _corroborate_with(spec):
        value = _walk(source, field_path)
        if value is not None and str(value).strip():
            corroboration[field_path] = str(value).strip()
            metadata.setdefault(field_path.rsplit(".", 1)[-1], str(value).strip())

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

    return {
        "name": name,
        "aliases": aliases,
        "external_id_key": ext_key,
        "external_id_value": ext_value,
        # The observation's handle for POST /entities/resolve: the speaker id for a
        # voiced participant, else the name.
        "handle": _handle(ext_value, name),
        "role": _text_at(source, spec.get("rolePath")),
        "web_sources": _list_at(source, spec.get("webSourcesPath")),
        "start_time": _text_at(source, spec.get("startTimePath")),
        "end_time": _text_at(source, spec.get("endTimePath")),
        "additional_external_ids": additional,
        "metadata": metadata,
        "unverified": unverified,
        "corroboration": corroboration,
        # External id first: it is the only key that survives a rename. The ADDITIONAL
        # ids are deliberately absent from this — identity is one decision, and it
        # belongs to the primary.
        "identity": ext_value or name.casefold(),
    }


def _policy(spec: dict[str, Any]) -> str:
    policy = str(spec.get("resolution") or "auto")
    if policy == "auto":
        policy = default_policy(str(spec.get("entityTypeId") or ""))
    if policy not in POLICIES:
        raise ValueError(
            f"resolve-entities: spec {spec.get('key')!r} resolution must be auto or one of "
            f"{POLICIES}, not {policy!r}"
        )
    return policy


def _corroborate_with(spec: dict[str, Any]) -> list[str]:
    value = spec.get("corroborateWith") or []
    if isinstance(value, str):
        value = [v.strip() for v in value.split(",")]
    return [str(v).strip() for v in value if str(v).strip()]


def _identity(spec: dict[str, Any], candidate: dict[str, Any], asset_id: str = ""):
    """The identity key choice for one candidate under its spec's policy.

    A person with no corroborating value is keyed to the asset (name + asset id), so a
    re-run of the same asset converges on the entity the first run created instead of
    adding a second one; another asset's same-named mention still gets its own.
    """
    ext = (
        {candidate["external_id_key"]: candidate["external_id_value"]}
        if candidate["external_id_key"] and candidate["external_id_value"]
        else {}
    )
    return choose_identity(
        str(spec.get("entityTypeId") or ""),
        candidate["name"],
        policy=_policy(spec),
        external_ids=ext,
        corroborate_with=list(candidate.get("corroboration") or {}),
        fields=candidate.get("corroboration") or {},
        scope=("asset", asset_id) if asset_id else None,
    )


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
            f"resolve-entities: entity search failed with status "
            f"{response.status_code}. {detail}".strip()
        )
    return ((response.json() or {}).get("data") or {}).get("items") or []


def _find_existing(
    ctx: NodeContext,
    *,
    entity_type_id: str,
    candidate: dict[str, Any],
    page_size: int,
    policy: str = "resolve",
    corroborate_with: list[str] | None = None,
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
    if policy == "create":
        return None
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
            accept=lambda c: _usable(c, candidate, entity_type_id, policy, corroborate_with or []),
        )
        if hit:
            return hit
    return None


def _text_at(source: dict[str, Any], path: Any) -> str:
    """The text at an optional spec path; "" when the path is unset or holds no text.

    Not ``_walk(source, "")``: an empty path walks to the source itself, which is how a
    whole participant object was once sent as a start time.
    """
    if not path:
        return ""
    value = _walk(source, str(path))
    return str(value).strip() if isinstance(value, (str, int, float)) else ""


def _list_at(source: dict[str, Any], path: Any) -> list[Any]:
    """The list at an optional spec path; [] when unset or not a list."""
    if not path:
        return []
    value = _walk(source, str(path))
    return value if isinstance(value, list) else []


def _handle(ext_value: str, name: str) -> str:
    """The observation handle: the candidate's external id (a per-asset handle such as a
    voice id), else its name in this asset."""
    return ext_value or f"name:{name.casefold()}"


def _uses_service(spec: dict[str, Any]) -> bool:
    """Whether a spec's people are resolved by ``POST /entities/resolve`` (person-resolution).

    The default for every ``corroborate`` spec; ``resolver: node`` keeps the 1.0.0 search
    rules (for a type the service does not resolve).
    """
    return _policy(spec) == "corroborate" and str(spec.get("resolver") or "service") == "service"


#: Observations per resolve request: the route's limit.
_RESOLVE_CHUNK = 25


def _observation(candidate: dict[str, Any]) -> dict[str, Any]:
    """One candidate as a ``POST /entities/resolve`` observation (empty fields dropped)."""
    external = dict(candidate.get("additional_external_ids") or {})
    if candidate["external_id_key"] and candidate["external_id_value"]:
        external[candidate["external_id_key"]] = candidate["external_id_value"]
    body = {
        "handle": candidate["handle"],
        "name": candidate["name"],
        "aliases": candidate["aliases"],
        "affiliation": next(iter((candidate.get("corroboration") or {}).values()), ""),
        "role": candidate.get("role") or "",
        "webSources": [w for w in candidate.get("web_sources") or [] if isinstance(w, dict)],
        "externalIds": external,
        "startTime": candidate.get("start_time") or "",
        "endTime": candidate.get("end_time") or "",
        "metadata": candidate["metadata"],
    }
    return {k: v for k, v in body.items() if v not in ("", [], {})}


def _resolve_people(
    ctx: NodeContext,
    *,
    entity_type_id: str,
    asset_id: str,
    run: dict[str, Any] | None,
    candidates: list[dict[str, Any]],
) -> dict[str, dict[str, Any]]:
    """``{handle: result}`` from ``POST /entities/resolve``, in chunks of 25.

    A 503 (``RESOLVE_BUSY``: another programme holds one of the names) and any other 5xx
    are transient: the step is retried, and re-resolving an observation already written
    returns its person (rule 1), so a retry converges.
    """
    results: dict[str, dict[str, Any]] = {}
    for start in range(0, len(candidates), _RESOLVE_CHUNK):
        body: dict[str, Any] = {
            "entityTypeId": entity_type_id,
            "assetId": asset_id,
            "observations": [_observation(c) for c in candidates[start : start + _RESOLVE_CHUNK]],
        }
        if run:
            body["run"] = run
        response = ctx.http.post(f"{_entities_base_url()}/v1/entities/resolve", json=body)
        status = int(getattr(response, "status_code", 0) or 0)
        if status == 429 or status >= 500:
            raise NodeTransientError(
                f"resolve-entities: POST /entities/resolve answered {status}; retried"
            )
        if not 200 <= status < 300:
            try:
                detail = ((response.json() or {}).get("error") or {}).get("message", "")
            except Exception:  # noqa: BLE001
                detail = ""
            raise NodePermanentError(
                f"resolve-entities: POST /entities/resolve answered {status}. {detail}".strip()
            )
        for item in ((response.json() or {}).get("data") or {}).get("results") or []:
            if item.get("status") == "notAttempted":
                raise NodeTransientError(
                    "resolve-entities: the Entity Service ran out of time resolving people; retried"
                )
            results[str(item.get("handle") or "")] = item
    return results


def _usable(
    hit: dict[str, Any],
    candidate: dict[str, Any],
    entity_type_id: str,
    policy: str,
    corroborate_with: list[str],
) -> bool:
    """Whether a verified hit may be used under the spec's policy (1.0.0).

    ``resolve``: always. ``corroborate``: an external-id hit, or a name/alias hit that
    one corroborating field agrees with. A same-name stranger is never reused.
    """
    if policy != "corroborate":
        return True
    ext_key, ext_value = candidate["external_id_key"], candidate["external_id_value"]
    if ext_key and ext_value and str((hit.get("externalIds") or {}).get(ext_key, "")) == ext_value:
        return True
    mention = {
        "name": candidate["name"],
        "aliases": candidate["aliases"],
        **{f.rsplit(".", 1)[-1]: v for f, v in (candidate.get("corroboration") or {}).items()},
    }
    fields = [f.rsplit(".", 1)[-1] for f in corroborate_with]
    return score_candidate(
        mention, hit, entity_type_id=entity_type_id, policy=policy, corroborate_with=fields
    ).corroborated


def _create_operation(
    *, ref: str, entity_type_id: str, candidate: dict[str, Any], mint_key: str | None = None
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
    if mint_key:
        # The identity key (1.0.0). Without one the batch derives a key from this
        # operation's idempotency key, so a redrive still converges on its own create.
        payload["mintKey"] = mint_key
    return {"ref": ref, "type": "create", "payload": payload}


#: Stands in for an entity id until the batch that creates it has been written.
_PENDING = "pending:"
#: Stands in for a person's id until POST /entities/resolve has answered.
_SERVICE = "resolving:"


#: Pages one entity's outgoing links may span before the read refuses to decide.
_ENTITY_LINK_MAX_PAGES = 50


def _existing_entity_edges(ctx: NodeContext, entity_id: str) -> set[tuple[str, str]]:
    """One entity's existing outgoing links as ``{(relationship_type, target_id)}``.

    ``GET /entities/{id}/relationships?direction=outgoing`` returns only the links the
    entity is the source of, a page at a time; every page is read, following
    ``nextCursor`` (1.1.1). A person linked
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
                f"resolve-entities: reading entity {entity_id}'s existing links failed "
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
        f"resolve-entities: entity {entity_id}'s outgoing links did not end within "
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
                f"resolve-entities: reading the asset's existing links failed with "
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


def _settle(resolution: dict[str, Any] | None, by_ref: dict[str, dict[str, Any]]) -> None:
    """Turn a queued create's provisional outcome into what the service did."""
    if not isinstance(resolution, dict) or "ref" not in resolution:
        return
    result = by_ref.get(resolution.pop("ref")) or {}
    keyed = bool(resolution.get("identityKey"))
    if result.get("resolvedFrom"):
        resolution.update(outcome="merged_redirect", resolvedFrom=result["resolvedFrom"])
    elif result.get("existed") and keyed:
        # An unkeyed create that "existed" is this run's own redrive, not a resolution.
        resolution["outcome"] = "converged"
    resolution["resolved"] = is_resolved(resolution["outcome"])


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
        raise ValueError("resolve-entities: 'collect' must be a non-empty array of specs")

    edges_mode = str(config.get("edges") or "write")
    if edges_mode not in ("write", "skip"):
        raise ValueError("resolve-entities: edges must be write or skip")
    # Checked for EVERY spec before the first Entity Service call: specs run in order
    # and each one searches and creates, so a malformed option on the third spec
    # found while walking it would fail the node after the first two had written.
    for spec in specs:
        _policy(spec)
        if isinstance(spec, dict) and "claimEvidencePaths" in spec:
            _evidence_paths(spec)
        if isinstance(spec, dict):
            _resolve_excluded(spec)
    # The output gains excluded_resolved only when a spec declares the option.
    reports_resolved = any(_declares_resolve_excluded(spec) for spec in specs)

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
                f"resolve-entities: sourcePath {config.get('sourcePath')!r} is a string "
                "that is not JSON"
            ) from exc

    items = _as_list(_walk(root, config.get("listPath") or None))
    if not items and config.get("failOnEmpty", True):
        raise ValueError(
            f"resolve-entities: no items at sourcePath={config.get('sourcePath')!r} "
            f"listPath={config.get('listPath')!r}"
        )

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
    #: (lookup key, entity type) -> candidates the Entity Service resolves.
    service_queue: dict[tuple[str, str], list[dict[str, Any]]] = {}
    #: placeholder -> the service's result for it.
    service_results: dict[str, dict[str, Any]] = {}

    lookup: dict[str, dict[str, Any]] = {}
    created = matched = skipped = asset_edges = excluded_count = 0
    asset_edges_existing = 0
    excluded_resolved = 0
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
            raise ValueError("resolve-entities: every spec needs 'key' and 'entityTypeId'")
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
        # spoke as "Tom Bertram", his caption read "TOM BERTRAND", the participant
        # became "Tom Bertrand", and the mention "Tom Bertram" was compared against
        # names only, so it slipped through, resolved to the host via his alias, and
        # gave him a "mentions" edge on his own show. The aliases come from the
        # spec that collects the excluded list (same itemsPath), so the comparison
        # uses exactly the spellings that list's entities are stored under.
        excluded: set[str] = set()
        # 1.1.0 (resolveExcluded): excluded name -> the excluding list's source that
        # carries it, first one wins, and the spec that collects that list.
        excluded_sources: dict[str, dict[str, Any]] = {}
        exclude_owner: dict[str, Any] | None = None
        resolve_excluded = _resolve_excluded(spec)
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
                    exclude_owner = owner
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
                            excluded_sources.setdefault(str(name).strip().casefold(), other)
            excluded_entity_ids = _resolved_entity_ids(lookup, specs, spec, exclude_path)
        else:
            excluded_entity_ids = set()

        # A contested external id goes to the claimant with transcript evidence
        # (1.1.0), opt-in per spec. Without ``claimEvidencePaths`` nothing below runs
        # and the first claimant holds the id, exactly as in 1.2.0.
        evidence_paths = _evidence_paths(spec) if "claimEvidencePaths" in spec else None
        moved_by_evidence: set[str] = set()
        if evidence_paths is not None:
            for external_id, holder, moved in _evidence_holders(
                spec, items, extra, excluded, evidence_paths
            ):
                claims[(key, external_id)] = holder
                if moved:
                    moved_by_evidence.add(external_id)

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
                    # 1.1.0 (resolveExcluded): the dropped name still resolves, to the
                    # entity the excluding list collected, so a per-item edge naming it
                    # (a mention of someone who speaks in another item) is written
                    # instead of ending unresolved. Nothing is created and no asset
                    # edge is added: the source stays dropped, only its name is indexed.
                    if resolve_excluded and exclude_owner is not None:
                        folded = candidate["name"].casefold()
                        owner_source = excluded_sources.get(folded)
                        record = (
                            _owner_record(lookup, exclude_owner, owner_source, extra)
                            if owner_source is not None
                            else None
                        )
                        if record is not None and folded not in bucket:
                            bucket[folded] = record
                            excluded_resolved += 1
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
                    conflict = {
                        "key": key,
                        "external_id": candidate["external_id_value"],
                        "held_by": claimed,
                        "also_claimed_by": candidate["name"],
                    }
                    if evidence_paths is not None:
                        # Only a spec that declared the option says how it was
                        # decided; every other spec writes 1.2.0's entry unchanged.
                        conflict["resolved_by"] = (
                            "transcript_evidence"
                            if candidate["external_id_value"] in moved_by_evidence
                            else "first_claim"
                        )
                    conflicts.append(conflict)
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
                # labels: one person as SPEAKER_00 and SPEAKER_01 would otherwise become two
                # person entities. The handle made them two identities here, and the name
                # search below, which would have converged them, ran a second after the
                # first create and before the Entity Service had indexed it. Reuse the
                # record rather than asking the index. Exact case-folded equality only, the
                # same bar `_verify` sets, so this never merges two different people.
                record = bucket.get(candidate["name"].casefold())
                if record is None and _uses_service(spec):
                    # Resolved by the Entity Service after the item pass (person-
                    # resolution): one call per 25 people, inside the service's name
                    # leases, so parallel programmes cannot both create this person.
                    # A refused handle claim (two names on one handle) cleared the
                    # external id; the observation is then the name in this asset.
                    candidate = {
                        **candidate,
                        "handle": _handle(candidate["external_id_value"], candidate["name"]),
                    }
                    service_queue.setdefault((key, entity_type_id), []).append(candidate)
                    record = {
                        "entity_id": f"{_SERVICE}{key}:{candidate['handle']}",
                        "entity_type_id": entity_type_id,
                        "name": candidate["name"],
                        "matched": False,
                        "unverified": candidate["unverified"],
                        "resolution": {"outcome": "", "resolved": False, "basis": "service"},
                    }
                    created += 1
                elif record is None:
                    choice = _identity(spec, candidate, asset_id)
                    existing = _find_existing(
                        ctx,
                        entity_type_id=entity_type_id,
                        candidate=candidate,
                        page_size=page_size,
                        policy=_policy(spec),
                        corroborate_with=_corroborate_with(spec),
                    )
                    if existing:
                        entity = existing
                        matched += 1
                        was_matched = True
                        resolution = {
                            "outcome": "matched_exact",
                            "resolved": True,
                            "basis": choice.basis,
                            "identityKey": choice.key,
                        }
                    else:
                        # Queued, not written: the id is filled in once the batch has
                        # run. Nothing in this pass needs it (the in-run twin check
                        # reads the bucket, never the service).
                        create_ref = f"create-{len(queued_creates)}"
                        operation = _create_operation(
                            ref=create_ref,
                            entity_type_id=entity_type_id,
                            candidate=candidate,
                            mint_key=choice.key,
                        )
                        queued_creates.append(operation)
                        # Settled once the batch reports created vs existed.
                        resolution = {
                            "outcome": "uncorroborated" if choice.uncorroborated else "created",
                            "resolved": False,
                            "basis": choice.basis,
                            "identityKey": choice.key,
                            "ref": create_ref,
                        }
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
                        "resolution": resolution,
                    }
                # Indexed under BOTH keys so the downstream per-item step can
                # look up by whichever it holds, without re-implementing this
                # node's identity rule. Duplicating a pointer is cheap;
                # duplicating a rule drifts.
                bucket[identity] = record
                bucket.setdefault(candidate["name"].casefold(), record)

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
    # People: resolved by the Entity Service (person-resolution), then substituted for
    # their placeholders the way a create's real id is below.
    service_ids: dict[str, str] = {}
    for (key, entity_type_id), queued in service_queue.items():
        resolved = _resolve_people(
            ctx,
            entity_type_id=entity_type_id,
            asset_id=asset_id,
            run=produced_by_body or None,
            candidates=queued,
        )
        for candidate in queued:
            result = resolved.get(candidate["handle"]) or {}
            placeholder = f"{_SERVICE}{key}:{candidate['handle']}"
            service_ids[placeholder] = str(result.get("entityId") or "")
            service_results[placeholder] = result
            if result.get("outcome") == "matched":
                created -= 1
                matched += 1
    for bucket in lookup.values():
        for record in bucket.values():
            placeholder = str(record.get("entity_id") or "")
            if not placeholder.startswith(_SERVICE):
                continue
            result = service_results.get(placeholder) or {}
            record["entity_id"] = service_ids.get(placeholder, "")
            record["matched"] = result.get("outcome") == "matched"
            resolution = {
                "outcome": "matched_exact"
                if result.get("outcome") == "matched"
                else str(result.get("outcome") or "created"),
                "resolved": bool(result.get("resolved")),
                "basis": "service",
                "rule": str(result.get("rule") or ""),
            }
            if result.get("candidateIds"):
                resolution["candidateIds"] = list(result["candidateIds"])
            if result.get("resolvedFrom"):
                resolution["resolvedFrom"] = result["resolvedFrom"]
            record["resolution"] = resolution
    if service_ids:
        owed_edges = {
            (rel, service_ids.get(eid, eid)): meta for (rel, eid), meta in owed_edges.items()
        }
        owed_entity_edges = {
            (rel, service_ids.get(source, source), target_key, folded): owed
            for (rel, source, target_key, folded), owed in owed_entity_edges.items()
        }

    if queued_creates:
        outcomes = batch().submit(queued_creates, phase="entities")
        real_ids = {o.ref: str(o.result.get("entityId") or "") for o in outcomes}
        by_ref = {o.ref: o.result for o in outcomes}
        for bucket in lookup.values():
            for record in bucket.values():
                pending = str(record.get("entity_id") or "")
                if pending.startswith(_PENDING):
                    record["entity_id"] = real_ids.get(pending[len(_PENDING) :], "")
                _settle(record.get("resolution"), by_ref)

        def _real(entity_id: str) -> str:
            if entity_id.startswith(_PENDING):
                return real_ids.get(entity_id[len(_PENDING) :], "")
            return entity_id

        owed_edges = {(rel, _real(eid)): meta for (rel, eid), meta in owed_edges.items()}
        owed_entity_edges = {
            (rel, _real(source), target_key, folded): owed
            for (rel, source, target_key, folded), owed in owed_entity_edges.items()
        }

    if edges_mode == "skip":
        # Resolve only (1.0.0): the lookup is the product; a later step links.
        owed_edges = {}
        owed_entity_edges = {}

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
            "excluded_resolved": excluded_resolved,
            "handle_conflicts": len(conflicts),
            "conflicts_resolved_by_evidence": sum(
                1 for c in conflicts if c.get("resolved_by") == "transcript_evidence"
            ),
            "asset_edges": asset_edges,
            "asset_edges_existing": asset_edges_existing,
            "entity_edges": entity_edges,
            "entity_edges_existing": entity_edges_existing,
            "entity_edges_unresolved": len(unresolved_entity_edges),
            "keys": {k: len(v) for k, v in lookup.items()},
            "item_count": len(items),
            "asset_id": asset_id,
            "tenant_id": ctx.tenant_id,
            "execution_id": ctx.execution_id,
        },
    )

    merge_reviews = _open_merge_reviews(ctx, config, asset_id, lookup)

    resolution_counts: dict[str, int] = {}
    seen_records: set[int] = set()
    for bucket in lookup.values():
        for record in bucket.values():
            if id(record) in seen_records:
                continue  # one record is indexed under two keys
            seen_records.add(id(record))
            outcome = str((record.get("resolution") or {}).get("outcome") or "")
            if outcome:
                resolution_counts[outcome] = resolution_counts.get(outcome, 0) + 1

    data_out: dict[str, Any] = {
        "lookup": lookup,
        "resolution_counts": resolution_counts,
        "created": created,
        "matched": matched,
        "skipped_unnamed": skipped,
        # Sources dropped because the same name is already carried by
        # another list on the same item. Counted so the exclusion is
        # visible instead of being an unexplained gap in the totals.
        "skipped_excluded": excluded_count,
    }
    if reports_resolved:
        # Excluded names indexed under the excluding list's entity.
        data_out["excluded_resolved"] = excluded_resolved
    if merge_reviews is not None:
        data_out["merge_reviews"] = merge_reviews
    return NodeOutput(
        data={
            **data_out,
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
            "item_count": len(items),
            "asset_id": asset_id,
            # Pass the items through so a following map-items can resolve
            # items_path against THIS node without reaching back upstream.
            "items": items,
        }
    )


#: The built-in review type for "are these two people the same?". Its
#: reviews default to the Identity queue, so merge reviews work with no configuration.
DEFAULT_MERGE_REVIEW_TYPE = "identity_merge"


def _open_merge_reviews(
    ctx: NodeContext, config: dict[str, Any], asset_id: str, lookup: dict[str, Any]
) -> dict[str, int] | None:
    """One ``identity.merge`` review per pair the resolver flagged.

    On by default with the built-in ``identity_merge`` type, whose reviews wait unassigned
    in the Identity queue until a member claims one; ``mergeReviewQueueId`` sends them to
    another queue and ``mergeReviewAssignees`` names reviewers. An explicitly empty
    ``mergeReviewType`` opens none. No step token: nothing waits on the review, and the
    Review Service applies a reviewer's merge itself. A pair already under review is
    counted, and a refusal (an unknown queue or type) is counted and logged, never fatal:
    the people are resolved and the pair is recorded on both, so failing the step would
    retry every resolution for a review configuration problem.
    """
    review_type = str(config.get("mergeReviewType", DEFAULT_MERGE_REVIEW_TYPE) or "").strip()
    if not review_type:
        return None
    pairs: dict[tuple[str, str], str] = {}
    for bucket in lookup.values():
        for record in bucket.values():
            resolution = record.get("resolution") or {}
            if resolution.get("outcome") != "review" or not record.get("entity_id"):
                continue
            for other in resolution.get("candidateIds") or []:
                a, b = sorted((str(record["entity_id"]), str(other)))
                if a != b:
                    pairs.setdefault((a, b), str(record.get("name") or ""))
    if not pairs:
        return None
    counts = {"opened": 0, "already_open": 0, "refused": 0}
    queue_id = str(config.get("mergeReviewQueueId") or "").strip() or None
    assignees = _as_list(config.get("mergeReviewAssignees"))
    for (left, right), name in sorted(pairs.items()):
        body = review_request(
            type_id=review_type,
            title=f"Same person? {name}",
            assets=[{"assetId": asset_id, "role": "primary"}] if asset_id else [],
            queue_id=queue_id,
            assignees=assignees,
            workflow_execution_id=ctx.execution_id,
            pipeline_id=ctx.pipeline_id,
            purpose="identity.merge",
            identityMerge={
                "leftEntityId": left,
                "rightEntityId": right,
                "proposedBy": {"kind": "suggestion_pipeline"},
            },
        )
        # 429 and 5xx raise (NodeThrottledError / NodeTransientError) and the step retries.
        created = create_review(ctx.http, body, tolerate_refusal=True)
        if created.outcome == "created":
            counts["opened"] += 1
        elif created.outcome == "already_open":
            counts["already_open"] += 1
        else:
            counts["refused"] += 1
            logger.warning(
                "resolve-entities: a merge review was refused",
                extra={
                    "status": created.status,
                    "detail": created.message,
                    "left": left,
                    "right": right,
                },
            )
    return counts
