"""resolve-person-portrait — find a reusably-licensed portrait and set it as key art.

Triggered by ``EntityCreated`` (``service-event-trigger`` on ``media-lake.entities``
with ``detail_filter: {"entity_type": ["person"]}``), this node:

1. reads the entity;
2. stops immediately if the slot is already filled (``skipIfArtPresent``);
3. resolves WHICH person this is, against Wikidata (``identity.py``);
4. searches the enabled sources in a fixed order — Wikimedia Commons (the item's
   ``P18``), then Congress.gov, the Smithsonian, the Library of Congress, NASA,
   Europeana, Openverse, DPLA and Flickr (``search.py``, ``providers/``) — putting
   every candidate through the same identity (``matching.py``) and rights
   (``rights.py``) gates, and checking an aggregator's licence claim against the
   original page (``verify.py``);
5. fetches a scaled copy of the first survivor and strips its EXIF/XMP
   (``imagebytes.py``); and
6. writes it with ``PUT /v1/entities/{id}/key-art/{slot}`` and ``createdByRunId``,
   which is what makes this an unattended write on the RUN's verified authority
   rather than on a standing grant.

## The bound that makes this safe to run unattended

This node publishes a photograph of a real human being onto their own profile. The
reason that is acceptable automatically is not the gates below — it is that the API
refuses to let a pipeline overwrite a person's choice. ``write_key_art`` returns
409 ``ENTITY_ART_HUMAN_CHOICE`` when the existing art has ``origin: human``, so a
pipeline can only ever fill an EMPTY slot. The worst case is therefore a wrong
portrait on an entity nobody had given one to, which a human then corrects
permanently — not a pipeline fighting a curator.

That 409 is consequently treated as a NORMAL outcome, not a failure. A run that
finds a human already chose is a run that did its job.

## What it refuses

Every gate reports a named reason and writes nothing:

``no_query``/``no_candidates``/``not_human``/``name_mismatch``/``ambiguous`` from the
identity gate; ``no_image`` when no source yielded anything; ``name_not_in_title``/
``named_after``/``not_a_portrait``/``group_image``/``before_birth``/``after_death``/
``uncorroborated`` from the per-result match gate; ``license_unknown``/
``license_refused``/``restricted``/``credit_incomplete`` from the rights gate;
``image_format``/``image_metadata``/``image_too_large``/``image_too_small`` from the
byte policy; ``already_present`` and ``human_choice`` from the precedence rules.

Like ``resolve-entity-location``, a refusal does NOT fail the run: "no usable
portrait exists for this person" is a normal result of a fuzzy lookup, and failing
would make a pipeline red for data reasons. It fails only when something is
actually broken — no entity, an unreachable source, or a rejected write.

## What it does NOT establish

A licence covers the photograph, never the subject. Personality, publicity and
privacy rights belong to the person and survive any licence the photographer chose.
See ``rights.py``; the template's manifest says the same thing where a deployer
will read it before installing.

"""

from __future__ import annotations

import base64
import logging
import os
import sys
from dataclasses import replace
from typing import Any
from urllib.parse import quote

# Add src to path for sibling module imports
sys.path.insert(0, os.path.dirname(__file__))

# Add node_middleware layer to path if not already available
_layer_path = os.path.join(
    os.path.dirname(__file__),
    "..",
    "..",
    "..",
    "..",
    "..",
    "layers",
    "node-middleware-python",
    "python",
)
if os.path.isdir(_layer_path) and _layer_path not in sys.path:
    sys.path.insert(0, os.path.abspath(_layer_path))

from identity import (  # noqa: E402
    REASON_NO_QUERY,
    IdentityDecision,
    candidates_from_search,
    choose_person,
    wikidata_id_from_external_ids,
)
from matching import Subject  # noqa: E402
from node_middleware import (  # noqa: E402
    ExternalHttp,
    NodeContext,
    NodeInput,
    NodeOutput,
    node_handler,
)
from providers import PROVIDER_ORDER, all_providers  # noqa: E402
from rights import DEFAULT_ALLOWED_LICENSES  # noqa: E402
from search import SearchOutcome, find_portrait  # noqa: E402
from wikisource import WikiClient, WikiTransportError  # noqa: E402

__all__ = ["handler"]

logger = logging.getLogger(__name__)

JOURNAL_APPLIED = "RESOLVE_PERSON_PORTRAIT_APPLIED"
JOURNAL_SKIPPED = "RESOLVE_PERSON_PORTRAIT_SKIPPED"

#: Default slot. Poster is the 2:3 shape an entity card and detail header use.
DEFAULT_SLOT = "poster"

REASON_ALREADY_PRESENT = "already_present"
REASON_HUMAN_CHOICE = "human_choice"

#: Wall-clock budget for the whole provider search, in seconds. The node's Lambda
#: timeout is 240 s; this leaves room for the entity reads and the key-art write,
#: which must never be the thing that runs out of time.
DEFAULT_SEARCH_BUDGET_SECONDS = 150
MAX_SEARCH_BUDGET_SECONDS = 200


def _entities_base_url() -> str:
    """Entity Service base URL — the same resolution order the location node uses."""
    base = os.environ.get("ENTITY_SERVICE_URL", "") or os.environ.get("ASSET_SERVICE_URL", "")
    if not base:
        raise RuntimeError(
            "resolve-person-portrait requires ENTITY_SERVICE_URL or ASSET_SERVICE_URL "
            "in the environment."
        )
    return base.rstrip("/")


def _walk(data: Any, source_path: str | None) -> Any:
    """Dot-path walk into ``data``; returns the raw value or ``None``."""
    if not source_path:
        return None
    node = data
    for part in source_path.split("."):
        if not isinstance(node, dict):
            return None
        node = node.get(part)
    return node


def _entity_id(config: dict[str, Any], data: dict[str, Any]) -> str:
    """The entity to portray: explicit config, a configured path, or the trigger."""
    for candidate in (
        str(config.get("entityId") or "").strip(),
        str(_walk(data, config.get("entityIdSourcePath")) or "").strip(),
        str(data.get("entity_id") or "").strip(),
        str(data.get("entityId") or "").strip(),
    ):
        if candidate:
            return candidate
    raise ValueError(
        "resolve-person-portrait could not determine the entity id. Provide "
        "config.entityId, config.entityIdSourcePath, or trigger it from an entity event."
    )


def _journal(ctx: NodeContext, event: str, **fields: Any) -> None:
    """Structured journal line, the way every other node emits one."""
    (ctx.logger or logger).info(
        event,
        extra={
            "journal_event": event,
            "tenant_id": ctx.tenant_id,
            "pipeline_id": ctx.pipeline_id,
            "execution_id": ctx.execution_id,
            "correlation_id": ctx.correlation_id,
            **fields,
        },
    )


def _skipped(
    ctx: NodeContext,
    entity_id: str,
    reason: str,
    *,
    identity: IdentityDecision | None = None,
    rights: Any = None,
    image: Any = None,
    detail: dict[str, Any] | None = None,
) -> NodeOutput:
    """A run that wrote nothing. Not a failure — see the module doc.

    Everything examined is carried on the output so a later "route to review" edge
    has the evidence without re-querying anything, and so an operator can tell
    ``ambiguous`` (two real people) from ``name_mismatch`` (wrong person) without
    reading logs.
    """
    _journal(ctx, JOURNAL_SKIPPED, entity_id=entity_id, reason=reason)
    logger.info("resolve-person-portrait: no write (%s) for %s", reason, entity_id)
    payload: dict[str, Any] = {
        "entity_id": entity_id,
        "applied": False,
        "reason": reason,
    }
    if identity is not None:
        payload["identity"] = identity.as_report()
    if rights is not None:
        payload["rights"] = rights.as_report()
    if image is not None:
        payload["image"] = image.as_report()
    if detail:
        payload.update(detail)
    return NodeOutput(data=payload)


def _art_present(ctx: NodeContext, base: str, entity_id: str, slot: str) -> bool:
    """Whether ``slot`` already holds art.

    A 404 means no art, which is the normal starting state and not an error. Any
    other non-2xx is left to the write to surface — this is an optimisation to
    avoid a pointless external fetch, so it must not be the thing that fails a run.

    The response key is ``slots``. That is worth a comment because this read wants
    to be called ``art``: the PUT's response nests the written row under ``art``,
    and an earlier version of this function read ``art`` here too. It was wrong in
    a way no test caught — the unit test's fixture had been written to match the
    code rather than the route — and the effect was invisible rather than loud:
    ``_art_present`` always returned False, so ``skipIfArtPresent`` never
    short-circuited and every replayed ``EntityCreated`` re-ran the whole Wikimedia
    lookup and re-uploaded the bytes. Correct output, silently wasted external
    calls against a rate-limited third party. Found by reading the live response.
    """
    response = ctx.http.get(f"{base}/v1/entities/{quote(entity_id, safe='')}/key-art")
    if response.status_code == 404:
        return False
    if not 200 <= response.status_code < 300:
        logger.warning(
            "resolve-person-portrait: key-art read returned %s; continuing",
            response.status_code,
        )
        return False
    slots = ((response.json() or {}).get("data") or {}).get("slots") or {}
    if isinstance(slots, dict):
        entry = slots.get(slot)
        return isinstance(entry, dict) and bool(entry.get("mediaPath"))
    return False


def _resolve_identity(
    client: WikiClient,
    entity: dict[str, Any],
    config: dict[str, Any],
) -> IdentityDecision:
    """Which Wikidata item this entity is.

    A stated ``wikidata:Q…`` external id short-circuits the search entirely: a
    curator has already answered the question, and an inferred answer must not be
    allowed to disagree with a stated one.
    """
    name = str(entity.get("name") or "").strip()
    # camelCase FIRST: the entity API returns `externalIds` (AGENTS.md — business
    # fields are snake_case, API JSON is camelCase). Reading only the snake_case
    # spelling is what made the stated-identity path dead on arrival. The
    # snake_case fallback is kept because `EntityCreated` uses it, so a caller
    # passing the raw event through as `inputs.data` still resolves.
    stated = wikidata_id_from_external_ids(
        entity.get("externalIds")
        if entity.get("externalIds") is not None
        else entity.get("external_ids")
    )

    if stated:
        claims = client.claims_for([stated])
        label, aliases = client.labels_for(stated)
        candidates = candidates_from_search(
            [{"id": stated, "label": label, "aliases": list(aliases)}], claims
        )
        # The name gate is skipped for a stated id — that is the point of stating
        # one — but the HUMAN and has-an-image gates still apply, because a
        # mis-scoped id pointing at a building must not yield a portrait.
        decision = choose_person(label or name or stated, candidates, require_name_agreement=False)
        return IdentityDecision(
            chosen=decision.chosen,
            reason=decision.reason,
            considered=decision.considered,
            stated=True,
        )

    if not name:
        return IdentityDecision(reason=REASON_NO_QUERY)

    limit = int(config.get("searchLimit") or 5)
    hits = client.search_people(name, limit=limit)
    qids = [str(h.get("id")) for h in hits if isinstance(h, dict) and h.get("id")]
    claims = client.claims_for(qids)
    candidates = candidates_from_search(hits, claims)

    # Aliases from the search hit are only the matched string. For the one
    # candidate that is a human, fetch its full alias set so a legitimate
    # alternative rendering of the name is not read as a mismatch.
    humans = [c for c in candidates if c.is_human]
    if len(humans) == 1:
        label, aliases = client.labels_for(humans[0].qid)
        # `replace`, not a field-by-field rebuild: the rebuild this replaced listed the
        # fields that existed when it was written, so adding birth/death years and
        # authority ids to PersonCandidate would have silently erased them here for
        # the one candidate the fallbacks actually search for.
        candidates = [
            c
            if c.qid != humans[0].qid
            else replace(
                c,
                label=label or c.label,
                aliases=tuple(dict.fromkeys(c.aliases + aliases)),
            )
            for c in candidates
        ]

    require_agreement = config.get("requireNameAgreement", True) is not False
    return choose_person(name, candidates, require_name_agreement=require_agreement)


def _enabled_providers(config: dict[str, Any]) -> list[Any]:
    """The providers to try, in the FIXED order, filtered by ``providers`` config.

    Order is not configurable, only membership: the order encodes how much each
    source's rights and identity can be trusted (see :mod:`providers`), and letting a
    pipeline promote an unverified aggregator above a first-party archive would
    quietly change which evidence wins. An unknown id in config is ignored rather
    than failing the run — a pipeline saved against a newer node must still run.
    """
    registry = all_providers()
    configured = config.get("providers")
    if isinstance(configured, list) and configured:
        wanted = {str(p).strip() for p in configured}
        return [registry[p] for p in PROVIDER_ORDER if p in wanted]
    return [registry[p] for p in PROVIDER_ORDER]


def _search_budget(config: dict[str, Any]) -> float:
    raw = config.get("searchBudgetSeconds")
    try:
        value = float(raw) if raw not in (None, "") else DEFAULT_SEARCH_BUDGET_SECONDS
    except (TypeError, ValueError):
        value = DEFAULT_SEARCH_BUDGET_SECONDS
    return max(20.0, min(value, MAX_SEARCH_BUDGET_SECONDS))


#: Sent to every image source. Several (Openverse, Wikimedia-hosted originals) ask for
#: a descriptive agent with a contact.
USER_AGENT = (
    "MediaLake-PersonPortrait/1.0 "
    "(+https://github.com/aws-solutions-library-samples/guidance-for-media-lake-on-aws)"
)


def _make_fetcher(ctx: NodeContext, config: dict[str, Any], budget: float) -> ExternalHttp:
    """The one client every fallback provider shares, carrying the run's search budget.

    The middleware's ``ctx.external_http``: SSRF-safe, unsigned, and the only client a
    provider's API key may be sent through (to that provider's declared hosts only).
    ``with_options`` can only shorten the invocation's own deadline.
    """
    return ctx.external_http.with_options(
        user_agent=USER_AGENT,
        timeout=float(config.get("requestTimeout") or 15.0),
        budget=budget,
    )


def _refusal(
    ctx: NodeContext, entity_id: str, identity: IdentityDecision, outcome: SearchOutcome
) -> NodeOutput:
    """Nothing usable anywhere. Reported with every provider's account."""
    first_rights = next((a.first_rights for a in outcome.attempts if a.first_rights), None)
    first_image = next((a.first_image for a in outcome.attempts if a.first_image), None)
    return _skipped(
        ctx,
        entity_id,
        outcome.first_reason(),
        identity=identity,
        detail={
            "attempts": [a.as_report() for a in outcome.attempts],
            **({"rights": first_rights} if first_rights else {}),
            **({"image": first_image} if first_image else {}),
        },
    )


@node_handler
def handler(ctx: NodeContext, inputs: NodeInput) -> NodeOutput:
    """Find a licensed portrait for a person entity and set it as their key art."""
    config = dict(ctx.config or {})
    data = inputs.data if isinstance(inputs.data, dict) else {}
    base = _entities_base_url()

    entity_id = _entity_id(config, data)
    slot = str(config.get("slot") or DEFAULT_SLOT).strip() or DEFAULT_SLOT
    skip_if_present = config.get("skipIfArtPresent", True) is not False
    thumb_width = max(200, min(int(config.get("thumbWidth") or 800), 4096))
    max_results = max(1, min(int(config.get("maxResultsPerProvider") or 20), 50))
    allowed = config.get("allowedLicenses")
    allowed_licenses = (
        tuple(str(c).strip().casefold() for c in allowed if str(c).strip())
        if isinstance(allowed, list) and allowed
        else DEFAULT_ALLOWED_LICENSES
    )

    entity_response = ctx.http.get(f"{base}/v1/entities/{quote(entity_id, safe='')}")
    if entity_response.status_code == 404:
        raise RuntimeError(f"resolve-person-portrait: entity '{entity_id}' not found.")
    if not 200 <= entity_response.status_code < 300:
        raise RuntimeError(
            f"resolve-person-portrait: reading entity '{entity_id}' returned "
            f"{entity_response.status_code}."
        )
    entity = (entity_response.json() or {}).get("data") or {}

    # Before any external call: an entity that already has art needs nothing, and
    # the trigger is at-least-once so replays land here constantly.
    if skip_if_present and _art_present(ctx, base, entity_id, slot):
        return _skipped(ctx, entity_id, REASON_ALREADY_PRESENT)

    budget = _search_budget(config)
    wiki = WikiClient(timeout=float(config.get("requestTimeout") or 15.0))

    try:
        identity = _resolve_identity(wiki, entity, config)
    except WikiTransportError as exc:
        # An unreachable source is an environment fault, not "no portrait exists".
        raise RuntimeError(f"resolve-person-portrait: {exc}") from exc

    # No fallback ever runs on an unresolved name: a text search for a name Wikidata
    # could not pin to exactly one human is the riskiest query this node could make.
    if not identity.resolved or identity.chosen is None:
        return _skipped(ctx, entity_id, identity.reason, identity=identity)

    chosen = identity.chosen
    subject = Subject.from_candidate(chosen)
    outcome = find_portrait(
        subject,
        _enabled_providers(config),
        fetcher=_make_fetcher(ctx, config, budget),
        wiki=wiki,
        credentials=ctx.credentials,
        allowed_licenses=allowed_licenses,
        image_filename=chosen.image_filename,
        thumb_width=thumb_width,
        max_results=max_results,
    )

    if outcome.found is None:
        if outcome.incomplete:
            # A source was down, or a provider broke. Failing lets the pipeline's
            # retry run it again; succeeding with "nothing found" would be a lie.
            raise RuntimeError(
                "resolve-person-portrait: search incomplete — "
                + "; ".join(outcome.failing_providers())
            )
        return _refusal(ctx, entity_id, identity, outcome)

    found = outcome.found
    attribution = found.rights.attribution.with_provenance(subjectId=subject.subject_id)
    body = {
        "imageBase64": base64.b64encode(found.image).decode("ascii"),
        "attribution": attribution.as_body(),
        # The claim that this is an unattended write. The route VERIFIES the run
        # against the pipelines domain and only then writes on the pipeline's
        # authority, so naming a run here grants nothing by itself.
        "createdByRunId": ctx.node_run_id,
    }
    write = ctx.http.put(
        f"{base}/v1/entities/{quote(entity_id, safe='')}/key-art/{quote(slot, safe='')}",
        json=body,
    )
    attempts = [a.as_report() for a in outcome.attempts]

    if write.status_code == 409:
        # A person already chose. The API's human-precedence rule, working as
        # designed — a normal outcome, and the bound that makes this node safe.
        return _skipped(
            ctx,
            entity_id,
            REASON_HUMAN_CHOICE,
            identity=identity,
            rights=found.rights,
            image=found.check,
            detail={"attempts": attempts},
        )
    if not 200 <= write.status_code < 300:
        # The node was confident and the platform said no: a missing grant, a type
        # with no key-art field, a validation error. Swallowing it would leave the
        # pipeline green with nothing written.
        raise RuntimeError(
            f"resolve-person-portrait: writing the key art returned "
            f"{write.status_code}: {str(write.text)[:200]}"
        )

    written = ((write.json() or {}).get("data") or {}).get("art") or {}
    candidate = found.candidate
    _journal(
        ctx,
        JOURNAL_APPLIED,
        entity_id=entity_id,
        slot=slot,
        qid=chosen.qid,
        provider=candidate.provider,
        license_code=found.rights.license_code,
        stated_identity=identity.stated,
    )
    logger.info(
        "resolve-person-portrait: set %s art for %s from %s via %s (%s)",
        slot,
        entity_id,
        chosen.qid,
        candidate.provider,
        found.rights.license_code,
    )
    return NodeOutput(
        data={
            "entity_id": entity_id,
            "applied": True,
            "reason": "applied",
            "slot": slot,
            "identity": {
                "qid": chosen.qid,
                "label": chosen.label,
                "stated": identity.stated,
            },
            "source": {
                "provider": candidate.provider,
                "assetId": candidate.provider_asset_id,
                "title": candidate.title,
                "file": candidate.provider_asset_id.removeprefix("File:"),
                "sourcePageUrl": candidate.source_page_url,
                "licenseCode": found.rights.license_code,
                "verification": found.verification.method,
            },
            "match": found.match.as_report(),
            "image": found.check.as_report(),
            "attempts": attempts,
            "art": written,
        }
    )
