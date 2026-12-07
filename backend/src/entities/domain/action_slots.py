"""The server-evaluated action set: which authored slots a caller may actually be offered.

Pure Python, no AWS imports.

## The thing this module exists to stop

Before this module, the runtime's whole answer to "may this reader run a workflow" was one
tenant-wide boolean — ``summary.actions.runWorkflow`` — ANDing ``pipelines:execute`` with
"this tenant has at least one live workflow". The renderer then drew **every** header slot
the definition carried, because the definition is what it had.

So a definition binding three workflows, one of which was deleted last week, rendered three
menu items and the third one 404'd. The contract says the opposite in as many words: a workflow
that disappears "flags the view ... never render broken affordances". A tenant-wide boolean
cannot express a per-slot fact, and no amount of care in the renderer can recover one it
was never sent.

This module is the per-slot answer, and now the ONLY one. The coarse boolean was kept for a
while on the argument that the two answered different questions and that dropping the cheap
one would make an empty tenant pay for a definition read. That did not survive contact:
The header menu change deleted its only readers in the same change that added this module, so what the
cheap query bought was nothing at all. It has been removed — see
`api/routes/context_summary.py`.

## The intersection, term by term

The AC names three terms; all three are here, and one of them is deliberately vacuous:

| term | what answers it | posture on "don't know" |
|---|---|---|
| platform authz | ``pipelines:execute`` on the caller's claims | absent claim → WITHHOLD |
| visibility rules | RESERVED in v1 | a non-empty rule block → WITHHOLD |
| workflow existence | the workflow projection's TOMBSTONES | unknown id → OFFER |

The third row is the one that looks wrong and is not, so it is argued in full at
{@link withheld_reason}. The short version: the other two terms fail closed on ignorance
because ignorance there means *we never established the caller may*, while the existence
term's ignorance means *we have no evidence the workflow is gone* — and on an event-fed
projection with no backfill, treating that as evidence would hide every workflow created
before the projection worker deployed.

## Withheld, not disabled — and the reason is recorded, not rendered

A withheld slot is ABSENT from the output. It is never emitted with a flag for the
renderer to grey out, because a disabled control is a sentence ("you may not do this")
and the sentences differ: "your role cannot run workflows", "the author restricted this",
"this workflow was deleted". Two of those three are nobody's business but an admin's, and
the third is a defect the drift plane already reports to the author.

{@link withheld_reason} still names the reason — for the route's structured log, which is
the only place an operator can ask "why did this reader see nothing". A reason that ships
to the browser is a reason an attacker can enumerate.

"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

__all__ = [
    "ACTION_TYPE_WORKFLOW_TRIGGER",
    "EXECUTE_PERMISSION",
    "PLACEMENTS_EVALUATED",
    "PLACEMENT_HEADER",
    "PLACEMENT_RELATIONSHIP_CONTEXTUAL",
    "PLACEMENT_ROW",
    "PLACEMENT_SECTION",
    "PLACEMENT_SELECTION",
    "SECTION_BEARING_PLACEMENTS",
    "WITHHELD_MALFORMED",
    "WITHHELD_NOT_PERMITTED",
    "WITHHELD_NO_WORKFLOW",
    "WITHHELD_ORPHAN_SECTION",
    "WITHHELD_RESERVED_CONFIRMATION",
    "WITHHELD_RESERVED_PARAMETERS",
    "WITHHELD_RESERVED_RULES",
    "WITHHELD_UNKNOWN_ACTION_TYPE",
    "WITHHELD_UNPLACEABLE",
    "WITHHELD_WORKFLOW_DELETED",
    "EvaluatedActionSlot",
    "evaluate_action_slots",
    "referenced_workflow_ids_for_evaluation",
    "slot_id",
    "withheld_reason",
]

# ---------------------------------------------------------------------------
# The authored vocabulary (mirrors view_definition_schema.json's actionSlot)
# ---------------------------------------------------------------------------

PLACEMENT_HEADER = "header"
PLACEMENT_SECTION = "section"
PLACEMENT_ROW = "row"
PLACEMENT_SELECTION = "selection"
#: RESERVED by the contract, and therefore NEVER evaluated. A slot carrying it is
#: withheld with {@link WITHHELD_UNPLACEABLE} rather than skipped silently: the publish
#: gate lets it through (the enum admits it), so the runtime is the only place that can
#: record that nothing will draw it.
PLACEMENT_RELATIONSHIP_CONTEXTUAL = "relationship-contextual"

#: The placements a v1 renderer can actually draw. Order is the order the UX contract
#: lists them, which is also the order they appear on screen top-to-bottom.
PLACEMENTS_EVALUATED = (
    PLACEMENT_HEADER,
    PLACEMENT_SECTION,
    PLACEMENT_ROW,
    PLACEMENT_SELECTION,
)

#: Placements whose slot belongs to a named section. ``header`` is the page's, so it
#: names none. Kept as a set rather than inlined because the semantic validator's rule
#: 016 keys the identical distinction and the two must not drift apart.
SECTION_BEARING_PLACEMENTS = frozenset({PLACEMENT_SECTION, PLACEMENT_ROW, PLACEMENT_SELECTION})

ACTION_TYPE_WORKFLOW_TRIGGER = "workflow-trigger"

#: The platform capability the launch route is gated on at the edge
#: (``("POST", "pipelines/*/executions")`` in ``route_permissions.py``). Spelled here as
#: a constant so the offer and the gate cannot be spelled differently: an offer keyed on
#: a capability the launch route does not check would be an affordance that 403s.
EXECUTE_PERMISSION = "pipelines:execute"

# ---------------------------------------------------------------------------
# Withholding reasons — for the LOG, never for the wire (see the module doc)
# ---------------------------------------------------------------------------

WITHHELD_NOT_PERMITTED = "not-permitted"
WITHHELD_WORKFLOW_DELETED = "workflow-deleted"
WITHHELD_RESERVED_RULES = "reserved-visibility-rules"
WITHHELD_RESERVED_CONFIRMATION = "reserved-confirmation"
WITHHELD_RESERVED_PARAMETERS = "reserved-parameter-form"
WITHHELD_ORPHAN_SECTION = "orphan-section"
WITHHELD_NO_WORKFLOW = "no-workflow-id"
WITHHELD_UNKNOWN_ACTION_TYPE = "unknown-action-type"
WITHHELD_UNPLACEABLE = "unplaceable-placement"
WITHHELD_MALFORMED = "malformed-slot"


def _reserved_is_set(value: Any) -> bool:
    """Whether an author actually put something in a RESERVED field.

    One predicate for all three, so "set" cannot mean three different things. Any non-empty
    container or non-blank string counts; ``None``, ``[]``, ``{}`` and ``""`` do not.

    A value of a shape the contract does not admit — a dict where a list belongs — counts as
    SET, and that is deliberate: a block we cannot even parse is certainly one we are not
    applying.
    """
    if value is None:
        return False
    if isinstance(value, str):
        return bool(value.strip())
    if isinstance(value, (list, tuple, dict, set)):
        return bool(value)
    return True


@dataclass(frozen=True)
class EvaluatedActionSlot:
    """One authored slot the caller MAY be offered, in the shape the wire needs.

    Deliberately NOT the authored slot. Three fields the author wrote are dropped
    (``visibilityRules``, ``confirmation``, ``parameterFormRef``) because they are
    RESERVED and a renderer receiving them would eventually read one; and one field the
    author never wrote is added ({@link slot_id}).

    ``slot_id`` is a RENDER KEY, not a capability token. It exists because React needs a
    stable distinct key per item and a definition may legally bind the same ``workflowId``
    twice with different labels — and because a telemetry line naming "the third header
    slot" is worth more than one naming a workflow id that appears twice. It is
    deliberately derivable from the definition and carries no signature: the launch
    re-evaluates this whole intersection from scratch against the CURRENTLY active
    definition, so a client returning a stale or forged slot id gains nothing.
    """

    slot_id: str
    placement: str
    action_type: str
    workflow_id: str
    label: str | None = None
    section_id: str | None = None

    def to_dict(self) -> dict[str, Any]:
        """Serialize for ``summary.actionSlots``.

        ``label`` and ``sectionId`` are OMITTED when unset rather than nulled, matching
        the context-summary contract's posture everywhere else: an absent key means the
        author bound nothing, and a renderer that must distinguish "no label" from
        "empty label" gets to.
        """
        out: dict[str, Any] = {
            "slotId": self.slot_id,
            "placement": self.placement,
            "actionType": self.action_type,
            "workflowId": self.workflow_id,
        }
        if self.label is not None:
            out["label"] = self.label
        if self.section_id is not None:
            out["sectionId"] = self.section_id
        return out


def slot_id(placement: Any, index: int) -> str:
    """The render key for the slot at ``index`` in ``actions``.

    ``{placement}:{index}`` over the RAW definition index, not over the index within the
    filtered output — so the id of a surviving slot does not move when a sibling is
    withheld. A caller comparing two summaries (a permission change, a workflow deletion)
    can then see that slot 2 disappeared rather than that every id shifted by one.
    """
    return f"{placement}:{index}"


def _action_rows(definition: Any) -> list[Any]:
    """The ``actions`` array VERBATIM, tolerant of any stored body shape.

    This reads bodies that were PUBLISHED, which means bodies of any age — including ones
    written before a contract tightening. A malformed entry produces a withheld slot and a
    census entry, not a 500 on a page open and not a silent drop.

    Non-dict entries are deliberately NOT filtered here. Filtering them would shift every
    later slot's index, so ``slotId`` would stop being the raw ``actions`` index that both
    this module and the context-summary contract promise — and the malformed entry would
    vanish from the census, which is the one place an operator can see it.
    """
    raw = (definition or {}).get("actions") if isinstance(definition, dict) else None
    return list(raw) if isinstance(raw, list) else []


def _section_ids(definition: Any) -> frozenset[str]:
    """Ids of the sections that will RENDER, for the orphan check.

    ``visible: false`` sections are excluded, and that exclusion is the point.

    ``ENTITYVIEW-016`` resolves a slot's owner against EVERY section, which is correct for a
    publish gate: hiding a section is a presentation choice and must not invalidate an
    unrelated action (there is a test for exactly that). But the renderer filters
    ``visible !== false`` out of the composition, so nothing draws a hidden section's
    container — and a slot offered into a container that does not exist is the silent drop
    rules 016 / 017 / 039 all exist to prevent, reproduced by a single visibility toggle.

    So the two layers ask different questions on purpose: publish asks "is this slot
    STRUCTURALLY placeable" (a permanent property of the component), the runtime asks "is
    there something to draw it in on THIS render" (a property of the body as arranged). The
    withheld reason is ``orphan-section`` either way, which is accurate — for this render the
    section is not there — and the census is where an operator sees it.

    ``visible`` is read as "anything but an explicit ``false``", matching the frontend's
    ``visible !== false`` exactly rather than a truthiness test: the contract's default is
    visible, so an omitted flag must render.
    """
    raw = (definition or {}).get("sections") if isinstance(definition, dict) else None
    rows = raw if isinstance(raw, list) else []
    return frozenset(
        str(row["id"])
        for row in rows
        if isinstance(row, dict)
        and isinstance(row.get("id"), str)
        and row["id"]
        and row.get("visible") is not False
    )


def referenced_workflow_ids_for_evaluation(definition: Any) -> frozenset[str]:
    """The workflow ids the tombstone lookup must cover, and no more.

    A separate function from ``view_drift.referenced_workflow_ids`` on purpose, even
    though today they return the same set for the same body. They answer different
    questions and are allowed to diverge: the drift plane asks "which bound ids should I
    ACCUSE", which must include a slot no renderer will ever draw (an author still has to
    fix it), while this asks "which ids am I about to OFFER", which must not pay a point
    read for a slot that is already withheld on placement or action type.

    Sharing one function would have made the cheaper question pay for the broader one, and
    a later narrowing of either would have silently changed the other.
    """
    out: set[str] = set()
    for row in _action_rows(definition):
        if row.get("actionType") != ACTION_TYPE_WORKFLOW_TRIGGER:
            continue
        if row.get("placement") not in PLACEMENTS_EVALUATED:
            continue
        workflow_id = row.get("workflowId")
        if isinstance(workflow_id, str) and workflow_id:
            out.add(workflow_id)
    return frozenset(out)


def withheld_reason(
    action: Any,
    *,
    section_ids: frozenset[str],
    may_execute: bool,
    deleted_workflows: frozenset[str],
) -> str | None:
    """Why this slot is not offered, or ``None`` when it is.

    Order matters, and it is cheapest-and-broadest first: a caller with no
    ``pipelines:execute`` is told nothing about which workflows exist or which sections
    a definition has. That is not an optimisation — a reason string derived from the
    document would be a document read granted to a principal with no claim on it. (The
    reason never leaves the server today, but a function whose branch order depends on
    that staying true is one refactor from leaking.)

    ## Why an UNKNOWN workflow id is offered, when everything else fails closed

    The projection is fed by `media-lake.pipelines` events and has no backfill, because
    the backfill needs an internal "list this tenant's workflow ids" route that does not
    exist (filed; see `workflow_projection.py`). So three states exist — live row,
    tombstone, nothing — and only the first two are evidence.

    Withholding on "nothing" would mean: a tenant whose pipelines all predate this
    worker's deployment sees no workflow actions on any entity page, on every page, until
    somebody edits each pipeline. That is not fail-closed, it is a broken feature with a
    safety-shaped justification.

    Offering on "nothing" risks the opposite: a menu item whose workflow was deleted while
    this plane was not listening. The cost is ONE 404 from the domain that owns the
    truth — the pipelines service re-checks existence, the grant, and DEPLOYED status on
    the launch — and the launch surface says so with its own sentence. A refusal from the
    owner is a worse experience than a hidden button and a much better one than a hidden
    feature.

    ## This term stands ALONE, and there is no longer a second one to lean on

    Two earlier versions of this docstring got this wrong in opposite directions, so both
    are recorded.

    The first leaned on ``summary.actions.runWorkflow`` — a tenant-wide boolean ANDing
    ``pipelines:execute`` with "the projection knows of at least one live workflow", fail-
    closed on ignorance — and argued "coarse gate closed on ignorance, per-slot refutation
    on evidence, the two postures compose". They did not compose: a later change rewired the
    header menu onto THIS evaluation and deleted ``shouldRenderWorkflowMenu`` /
    ``canRunWorkflow``, the boolean's only consumers, so its result never reached this
    function. That paragraph described a safety property the system did not have.

    The second corrected the argument but left the mechanism, filing the residual as
    "either a consumer appears or the key and its read retire together". They retired: the
    key and its ``Limit=1`` per-page-open query are gone.

    Reviving the boolean as a precondition here remains the WRONG repair, and that is why
    it did not come back instead: it would hide every action in a tenant the projection has
    not heard from, which is exactly the broken feature two paragraphs up. So the term
    stands on its own merits — the pipelines domain owns existence and re-checks it at
    launch.
    """
    if not may_execute:
        return WITHHELD_NOT_PERMITTED

    if not isinstance(action, dict):
        # Not a slot at all. Counted rather than skipped, so a body carrying junk is visible
        # to an operator instead of quietly shrinking the offered set.
        return WITHHELD_MALFORMED

    if action.get("actionType") != ACTION_TYPE_WORKFLOW_TRIGGER:
        return WITHHELD_UNKNOWN_ACTION_TYPE

    placement = action.get("placement")
    if placement not in PLACEMENTS_EVALUATED:
        return WITHHELD_UNPLACEABLE

    workflow_id = action.get("workflowId")
    if not isinstance(workflow_id, str) or not workflow_id:
        # A slot with no workflow cannot be launched. The publish gate cannot catch this
        # (``workflowId`` is required by the schema), but a body predating that requirement
        # can still be sitting in an ACTIVE version.
        #
        # Its OWN reason, not the action-type one it shared at first: the census is the only
        # place an operator can ask why a reader saw nothing, and "a future action type rode
        # in" and "this slot names no workflow" are unrelated defects with unrelated remedies.
        return WITHHELD_NO_WORKFLOW

    # RESERVED means "not evaluated", and an author who wrote a restriction is entitled to
    # have it HONOURED or the action withheld — never to have it ignored while the action
    # renders.
    #
    # ALL THREE reserved fields, not just `visibilityRules`. The first cut checked only the
    # rule block, which left the one reserved field whose omission changes what a single
    # CLICK does: an author writing `confirmation` on a slot bound to a destructive pipeline
    # is asking for a second press, and the renderer gives them a `MenuItem` that posts
    # immediately. The builder declines to author any of the three, so this is reachable by
    # template import and by hand-authored bodies — both of which this validator evaluates.
    #
    # `parameterFormRef` is the same class and lower stakes: the pipeline gets NO parameters
    # instead of the wrong ones. Withheld anyway, because "the author asked for something we
    # do not do" is one rule, not three graded ones.
    #
    # An EMPTY value is not a restriction and does not withhold — an editor that round-trips
    # `visibilityRules: []` must not silence every action authored through it.
    if _reserved_is_set(action.get("visibilityRules")):
        return WITHHELD_RESERVED_RULES
    if _reserved_is_set(action.get("confirmation")):
        return WITHHELD_RESERVED_CONFIRMATION
    if _reserved_is_set(action.get("parameterFormRef")):
        return WITHHELD_RESERVED_PARAMETERS

    if placement in SECTION_BEARING_PLACEMENTS:
        section_id = action.get("sectionId")
        if not isinstance(section_id, str) or section_id not in section_ids:
            # ENTITYVIEW-016 refuses this at publish, so reaching it here means the body
            # predates the rule or the section was removed by a later publish that the
            # gate let through. Either way there is no container to draw it in.
            return WITHHELD_ORPHAN_SECTION

    if workflow_id in deleted_workflows:
        return WITHHELD_WORKFLOW_DELETED

    return None


def evaluate_action_slots(
    definition: Any,
    *,
    may_execute: bool,
    deleted_workflows: frozenset[str],
) -> tuple[list[EvaluatedActionSlot], dict[str, int]]:
    """The caller's effective action set, plus a withheld-reason census for the log.

    Returns ``([], {})`` for a definition with no actions — which is the common case and
    the one the AC calls out: "empty slots render nothing". An empty list is emitted
    rather than the key omitted, because ``actionSlots`` present-and-empty says
    "evaluated, nothing to offer" while an absent key would be indistinguishable from a
    deployment that predates this evaluation, and the renderer's fail-closed reading of
    both happens to be the same only by luck.

    The census counts reasons, never slots-by-id: the route logs it, logs are retained,
    and "reader X was refused workflow Y" is a fact about a person's permissions that
    does not need to be durable.
    """
    rows = _action_rows(definition)
    if not rows:
        return [], {}

    section_ids = _section_ids(definition)
    offered: list[EvaluatedActionSlot] = []
    census: dict[str, int] = {}

    for index, action in enumerate(rows):
        reason = withheld_reason(
            action,
            section_ids=section_ids,
            may_execute=may_execute,
            deleted_workflows=deleted_workflows,
        )
        if reason is not None:
            census[reason] = census.get(reason, 0) + 1
            continue

        # Reached only past `withheld_reason`, which returns WITHHELD_MALFORMED for a
        # non-dict — so this cast is safe and the type checker needs to see it stated.
        assert isinstance(action, dict)
        placement = str(action.get("placement"))
        label = action.get("label")
        section_id = action.get("sectionId")
        offered.append(
            EvaluatedActionSlot(
                slot_id=slot_id(placement, index),
                placement=placement,
                action_type=ACTION_TYPE_WORKFLOW_TRIGGER,
                workflow_id=str(action.get("workflowId")),
                label=label if isinstance(label, str) and label else None,
                section_id=(
                    section_id
                    if placement in SECTION_BEARING_PLACEMENTS and isinstance(section_id, str)
                    else None
                ),
            )
        )

    return offered, census
