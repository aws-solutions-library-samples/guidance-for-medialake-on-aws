"""GET /entity-views/<entity_type_id>/template-diff — drift against the source release.

The side panel's "your view vs the current default" section. Answers three
things in one read, because they are one question an admin asks once:

1. **currency** — is the source template still what I imported?
2. **the diff** — if a newer release exists, what would taking it change?
3. **the decision** — may I re-adopt, and if not, what is in the way?

## Why the diff is computed here and not in the client

The client would need the release body, the tenant's active definition, the section
matching rule and the leaf-walk — that is the whole of {@link domain.view_diff} shipped
twice, in two languages, drifting independently. Worse, it would need catalog credentials
to fetch a release body. So the server reads both sides and returns entries in the
editor's own vocabulary; the client renders and never derives.

## The comparand is ACTIVE, not DRAFT

"My customized view" is what consumers are being served, and that is the ACTIVE row's
embedded snapshot. A draft is unpublished work whose diff against upstream would describe
a state nobody has. The DRAFT is used only when there is no ACTIVE at all — a type whose
view has never been published, where the draft IS the tenant's only version of it and a
diff against it is the only diff available.

The draft is not ignored, though: its mere existence blocks re-adopt, because the import
engine's create call would collide with it (``ENTITYVIEW-004``), be classified
``already_created``, and then publish the TENANT'S DRAFT as though it were the release.
See {@link domain.view_update_availability.READOPT_REASON_DRAFT_IN_PROGRESS}.

## Re-adopt is not performed here

The response carries the coordinates AND the variable values; the client calls the Templates
import route with the USER's own token. That is deliberate: the import job freezes the
caller's permissions and re-authorizes every destination write as them, so a relay through
this route would have to fabricate a service actor holding ``entity-views:create``/``publish``
— the exact pattern the hydration module documents as removed. Re-adopt must
also go THROUGH the engine rather than being a local copy, because Templates owns the
lineage record that drives currency: a local write would leave lineage pinned to the old
version and this surface would report "update available" forever.

## The decision is refined against the release BODY, and that is why the body is read first

``readopt_decision`` knows what Templates knows. The WRITE path additionally refuses
platform-scope creates from anyone but the deploy installer, and refuses an import whose
required variables were not supplied — both AFTER a job has been submitted. So the body is
read before the offer is made and {@link domain.view_readopt.refine_decision} narrows the
decision against it. One read serves both the offer and the diff, and the diff compares the
tenant's document against the body with the SAME substitutions the import will apply.

"""

import rbac
from domain.view_definitions import SYSTEM_PARTITION_TENANT_ID
from domain.view_diff import diff_definitions
from domain.view_readopt import refine_decision, resolve_release
from domain.view_update_availability import (
    READOPT_REASON_DRAFT_IN_PROGRESS,
    UNKNOWN_UPDATE_AVAILABILITY,
    readopt_decision,
)
from handler import app, tracer
from infra.templates_gateway import TemplatesGateway
from infra.views_repository import ViewsRepository
from routes.definition_gate import partition_for_request

from shared_utilities import json_response

_repository = ViewsRepository()
_templates = TemplatesGateway()


@app.get("/entity-views/<entity_type_id>/template-diff")
@tracer.capture_method
def template_diff(entity_type_id: str):
    """Return currency, the drift diff, and the re-adopt decision for one type."""
    ctx = rbac.require_any_permission(*rbac.READ_PERMISSIONS)
    # The caller's OWN partition, always — `?scope=platform` is deliberately NOT
    # honoured here (this route calls `partition_for_request` with no selector
    # rather than `readable_partition_for_request`, which reads the query param).
    # Currency and lineage are stored per tenant, so pairing the SYSTEM partition's
    # document with this tenant's lineage would diff two unrelated things and report
    # `comparand: "active"` without saying whose. A platform seed's own drift against
    # its release is a deploy concern, and the deploy re-imports it.
    partition_tenant_id = partition_for_request(ctx.tenant_id, None)

    active = _repository.get_active(partition_tenant_id, entity_type_id)
    draft = _repository.get_draft(partition_tenant_id, entity_type_id)
    has_draft = draft is not None

    currency = _currency_for(entity_type_id, tenant_id=ctx.tenant_id)
    decision = readopt_decision(currency, has_draft=has_draft)

    # The release body is read whenever a newer release is NAMED — which is when
    # re-adopt is available, or when the only thing blocking it is the tenant's own
    # draft (showing the diff there is the point: it tells the admin whether
    # resolving their draft is worth it).
    #
    # ONE read, two consumers, and that is load-bearing: the body decides both what
    # the diff compares against and whether the import could land at all, so a
    # decision made without it would offer a re-adopt the write path refuses.
    diff = None
    if decision.available or decision.reason_key == _DRAFT_IN_PROGRESS:
        resolution = resolve_release(
            _templates.release_body(
                plane=currency.plane or "",
                entry_id=currency.entry_id or "",
                version=currency.newest_version or "",
                tenant_id=ctx.tenant_id,
            ),
            entity_type_id=entity_type_id,
        )
        decision = refine_decision(decision, resolution)
        mine = (active or draft or {}).get("definition")
        if resolution is not None and isinstance(mine, dict):
            diff = diff_definitions(mine, resolution.body)

    body = {
        "entity_type_id": entity_type_id,
        "comparand": _comparand(active, draft),
        "currency": currency.to_dict(),
        "re_adopt": decision.to_dict(),
        "has_draft": has_draft,
    }
    if diff is not None:
        # Absent, not empty: an unreadable release must not render as "nothing would
        # change". The two are different answers and the client branches on presence.
        body["diff"] = diff.to_dict()
    # `variables` holds TEMPLATE VARIABLE NAMES, and the Templates engine matches them
    # verbatim: `entity_type_id` camelCased to `entityTypeId` is an undeclared variable,
    # so the import the client submits from this payload would fail substitution on the
    # one field this route resolved for it. Caught by a test asserting the exact dict —
    # the same camel-boundary class that has bitten this feature before.
    return json_response(body, preserve_keys={"variables"})


#: Imported by value so the branch above reads as a named state rather than a string.
_DRAFT_IN_PROGRESS = READOPT_REASON_DRAFT_IN_PROGRESS


def _currency_for(entity_type_id: str, *, tenant_id: str):
    """This type's currency, or the unknown singleton.

    A single-entry bulk call rather than a per-resource lineage read: the bulk route is
    the one that composes lineage WITH availability and version eligibility, and the
    single lineage route answers only the first of the three.

    The SYSTEM partition is skipped rather than asked, for the reason ``list_overview``
    records: lineage is stored per tenant so SYSTEM has none by construction, and the
    authorizer refuses a service call naming SYSTEM as its tenant. Asking
    would spend a call to be told nothing.
    """
    if tenant_id == SYSTEM_PARTITION_TENANT_ID:
        return UNKNOWN_UPDATE_AVAILABILITY
    answers = _templates.currency([entity_type_id], tenant_id=tenant_id)
    return answers.get(entity_type_id, UNKNOWN_UPDATE_AVAILABILITY)


def _comparand(active, draft) -> str:
    """Which of the tenant's documents the diff compared — named, never inferred.

    The client renders "compared against your published view" or "…your draft", and it
    cannot derive which from ``hasDraft``: a type with both compares the ACTIVE one.
    """
    if active is not None:
        return "active"
    if draft is not None:
        return "draft"
    return "none"


# The response body is handed to `json_response` in snake_case and converted at the
# boundary like every other route's. Nothing here needs `preserve_keys`: a diff entry's
# authored content lives in its VALUES (`path`, `label`, `theirs`, `mine`), never in a
# key, and every key in the diff — `kind`, `change`, `counts.added`, … — is a single
# lowercase word the converter passes through unchanged. That is a property of the
# vocabulary, so it is asserted by a test rather than left as an observation.
