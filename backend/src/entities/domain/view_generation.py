"""AI-assisted draft generation: the bundle, the loop, and the provenance record.

Pure Python, no AWS imports. The model call is a CALLABLE this module is handed,
so the whole validate → one repair → fallback contract is table-testable without a
network, a provider, or a token.

## The contract this module implements, in one line

**validate → exactly one repair → deterministic-archetype fallback, and the
fallback is always valid.** Every branch of {@link run_generation} ends in a definition
the publish gate accepts, or in the caller's fallback — never in "no draft".

## Why this domain owns the repair loop, and not the models service

`backend/src/models/` already has an output-contract executor with five enforcement modes,
including `post_hoc_validate`, which validates a response against a JSON Schema and retries
ONCE with the violations fed back. That is the same shape as this loop, and reaching it
would mean shipping a seeded PROMPT whose `outputContract` carries the view-definition
schema.

It is deliberately NOT used, for one reason: **its validator is not the authority here.**
The AC says "anything referencing components/fields/relationships outside the
catalog/schema/registry fails the validator" — a JSON-Schema check cannot see the
catalog, the type's field set, or the relationship registry, so a document it passes can
still be refused by the gate. Routing through the models service's contract would put TWO
validators and TWO repair attempts behind one call, with the weaker one going first and
spending the repair. The AC allocates exactly one repair to this domain, so this domain
holds it and the model call is ad-hoc.

The cost of that choice, stated: on a destination with native structured output we forgo
constrained decoding and rely on the prompt instruction plus our own validation. The
mitigation is that our validation is strictly stronger and the fallback is always valid, so
the worst case is a fallback rather than a bad draft.

## Clone-and-adapt is the strategy, not a preference we hope for

Clone-and-adapt is preferred. That is implemented as *what the bundle contains*:
{@link GenerationBundle.exemplars} carries whole, valid, shipped definitions and the
instruction tells the model to start from the closest one and adapt it. A prompt that asked
for a document from nothing and merely mentioned exemplars would be hoping; handing over the
archetype the rules engine would have chosen, and asking for an adaptation of it, is the
strategy.

"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Callable
from dataclasses import dataclass
from dataclasses import field as dataclass_field
from typing import Any

from domain.view_semantics import SEVERITY_BLOCKING, SemanticFinding

__all__ = [
    "CODE_GENERATED_SCOPE_CHOICE",
    "CODE_GENERATED_TYPE_MISMATCH",
    "GENERATION_OUTCOMES",
    "OUTCOME_FELL_BACK_INVALID",
    "OUTCOME_FELL_BACK_UNPARSEABLE",
    "OUTCOME_GENERATED",
    "OUTCOME_MODEL_UNAVAILABLE",
    "OUTCOME_REPAIRED",
    "OUTCOME_STALE_RESTART_EXHAUSTED",
    "MAX_EXEMPLARS",
    "MAX_REPAIRS",
    "MAX_RESTARTS",
    "REPAIR_FINDING_LIMIT",
    "MAX_NOTE_ENTRIES",
    "MAX_NOTE_LENGTH",
    "RATIONALE_DOCUMENT_TARGETS",
    "GenerationAttempt",
    "GenerationBundle",
    "GenerationNotes",
    "GenerationResult",
    "ModelAnswer",
    "build_generation_messages",
    "build_reparse_messages",
    "build_repair_messages",
    "bundle_fingerprint",
    "generation_provenance_record",
    "parse_candidate",
    "parse_notes",
    "request_conformance_findings",
    "run_generation",
    "section_ids_of",
    "split_answer",
]

# ---------------------------------------------------------------------------
# Outcome vocabulary — what actually happened, said out loud
# ---------------------------------------------------------------------------

#: The model's FIRST answer validated. The good case.
OUTCOME_GENERATED = "generated"
#: The first answer was refused and the ONE repair attempt validated.
OUTCOME_REPAIRED = "repaired"
#: Both attempts were refused by the publish gate. The deterministic draft is the result.
OUTCOME_FELL_BACK_INVALID = "fell-back-invalid"
#: No JSON could be recovered from either answer. Distinct from the above on purpose —
#: "the model wrote prose" and "the model wrote a document our rules refuse" are different
#: failures with different remedies (a prompt problem vs a catalog problem).
OUTCOME_FELL_BACK_UNPARSEABLE = "fell-back-unparseable"
#: The model service did not answer. The deterministic draft is the result, and the author
#: is told the model was unavailable rather than told their type produced a poor draft.
OUTCOME_MODEL_UNAVAILABLE = "model-unavailable"
#: The pinned facts moved under every restart we allow. The deterministic draft is the
#: result — planned from the CURRENT facts, so it is never stale itself.
OUTCOME_STALE_RESTART_EXHAUSTED = "stale-restart-exhausted"

GENERATION_OUTCOMES = (
    OUTCOME_GENERATED,
    OUTCOME_REPAIRED,
    OUTCOME_FELL_BACK_INVALID,
    OUTCOME_FELL_BACK_UNPARSEABLE,
    OUTCOME_MODEL_UNAVAILABLE,
    OUTCOME_STALE_RESTART_EXHAUSTED,
)

#: EXACTLY one, and it is a constant so the AC's word is checkable rather than implied.
#: "on validation failure exactly one repair attempt runs".
MAX_REPAIRS = 1

#: How many times a mid-generation schema change may restart the run.
#:
#: One. The AC says a republish "restarts against current", and a restart re-reads the facts
#: — so an author republishing repeatedly could otherwise hold a request open indefinitely.
#: After the allowance is spent the run falls back, which is always valid AND always planned
#: from the current facts, so exhausting the restart never yields a stale draft.
MAX_RESTARTS = 1

#: How many exemplar definitions ride in the bundle.
#:
#: Three: the archetype the rules engine would have chosen, plus two neighbours. Enough for
#: clone-and-adapt to have something to clone; few enough that the bundle stays inside a
#: sane prompt budget. Whole documents, not excerpts — an exemplar with its sections elided
#: teaches the model that eliding sections is acceptable.
MAX_EXEMPLARS = 3

#: How many findings the repair turn names.
#:
#: A repair message listing two hundred findings is a message the model cannot act on, and
#: the findings are ordered by the validator so the first ones are the structural ones. The
#: count is still reported, so the model is told the list was truncated rather than led to
#: believe it is complete.
REPAIR_FINDING_LIMIT = 25

#: How much of an unparseable answer is echoed back on the reparse turn. Bounded because the
#: failure this turn exists for includes a model that wrote pages of prose, and echoing all of
#: it back crowds out the one instruction that matters.
_REPARSE_ECHO_LIMIT = 2000


# ---------------------------------------------------------------------------
# The pinned input bundle
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class GenerationBundle:
    """Everything the model is allowed to know, and nothing else.

    "Pinned" is the load-bearing word. The bundle is assembled ONCE, the prompt is built
    from it, and {@link bundle_fingerprint} is taken over it — so "did the facts move
    while we were generating" is a question about this object rather than about a
    conversation.

    ## The closed catalogs are IN here, and that is what makes the clone-and-adapt promise keepable

    "The model cannot invent components, fields, or relationships" is not enforced by
    asking nicely: the component catalog, the type's field names, and the relationship ids
    are all enumerated in the prompt, and anything outside them is refused by the
    validator afterwards. The enumeration is what makes the refusal rare; the validator is
    what makes it safe.

    ## What is deliberately NOT here

    * **No entity data.** The bundle describes a TYPE, not an instance. A sample entity
      would leak tenant content into a model prompt for no gain — the definition binds
      field NAMES.
    * **No workflow ids.** Action slots need a `workflowId` the model cannot know
      (there is no workflow catalogue anywhere), so the instruction tells
      it to author no actions rather than to guess one that would fail the publish gate.
    * **No `scope`.** The route decides the partition; a model that could choose
      `scope: platform` would be choosing to write into the SYSTEM partition.
    """

    entity_type_id: str
    #: The definition JSON Schema the output must conform to — the bundled definition contract.
    definition_schema: dict[str, Any]
    #: Field name → declared type token, from the type's compiled schema.
    field_types: dict[str, str]
    #: Relationship type id → the facts a section may bind it on.
    relationship_contracts: dict[str, dict[str, Any]]
    #: The type's Presentation Block, as the catalog holds it (title/subtitle/columns…).
    presentation: dict[str, Any]
    #: The component catalog: component name → what it consumes.
    component_catalog: dict[str, dict[str, Any]]
    #: The author's wizard answers, already normalised by `wizard_rules`.
    answers: dict[str, Any]
    #: Whole valid definitions to clone and adapt from, closest first.
    exemplars: tuple[dict[str, Any], ...] = ()
    #: The archetype the deterministic rules would have chosen, and why.
    recommended_archetype: str | None = None
    detected_signals: tuple[str, ...] = ()
    #: Saved-filter predicate names the asset plane can actually query.
    queryable_predicates: tuple[str, ...] = ()

    def to_payload(self) -> dict[str, Any]:
        """The bundle as the prompt sees it — ordered, so the fingerprint is stable.

        Sorted keys throughout, and tuples rather than sets: a fingerprint over a `set`'s
        iteration order would change between runs for identical facts, which would make
        every generation look like a mid-flight republish.
        """
        return {
            "entityTypeId": self.entity_type_id,
            "fields": [
                {"name": name, "type": self.field_types[name]} for name in sorted(self.field_types)
            ],
            "relationshipTypes": [
                dict(self.relationship_contracts[rel_id], id=rel_id)
                for rel_id in sorted(self.relationship_contracts)
            ],
            "presentation": self.presentation,
            "componentCatalog": [
                dict(self.component_catalog[name], component=name)
                for name in sorted(self.component_catalog)
            ],
            "queryablePredicates": list(self.queryable_predicates),
            "answers": self.answers,
            "recommendedArchetype": self.recommended_archetype,
            "detectedSignals": list(self.detected_signals),
        }


def bundle_fingerprint(bundle: GenerationBundle) -> str:
    """A content hash of the FACTS the generation depends on.

    ## Why a fingerprint and not a schema version number

    The AC says "the schema version is pinned in the bundle — a mid-generation republish
    restarts against current". There is no version number to pin: the `ENTITYTYPE#`
    projection row carries `source_schema_id` and no version, and the
    relationship contracts are assembled from artifacts per id. Inventing a version would
    mean a new read on a path that already makes two resolves.

    A fingerprint is also the BETTER pin for the purpose named. A version bump that changed
    a description would restart a generation that depended on none of it; a fingerprint
    restarts exactly when something the model was told has actually changed. The failure
    direction is the safe one: it can only fail to restart when the facts are identical, in
    which case restarting would produce the same prompt.

    Exemplars and answers are EXCLUDED — they are the author's inputs and the platform's
    content, not the tenant facts a republish moves. Including them would make a run
    "stale" because the author's own answers were what they were.
    """
    facts = {
        "entityTypeId": bundle.entity_type_id,
        "fields": sorted(bundle.field_types.items()),
        "relationshipTypes": [
            (rel_id, json.dumps(bundle.relationship_contracts[rel_id], sort_keys=True))
            for rel_id in sorted(bundle.relationship_contracts)
        ],
        "presentation": json.dumps(bundle.presentation, sort_keys=True),
        "queryablePredicates": sorted(bundle.queryable_predicates),
    }
    encoded = json.dumps(facts, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


# ---------------------------------------------------------------------------
# Prompt construction
# ---------------------------------------------------------------------------

_SYSTEM_RULES = """\
You compose Entity View Definitions for the Media Lake platform.

Rules you must follow, in order of importance:

1. Output ONE JSON object and nothing else. No markdown fences, no prose.
2. The object must validate against the JSON Schema given below.
3. CLONE AND ADAPT. Start from the closest exemplar provided and change it. Do not compose \
a document from nothing.
4. Use ONLY what the bundle enumerates:
   - `component` values must come from the component catalog.
   - every field name in a binding must be one of the listed fields.
   - every relationship type id must be one of the listed relationship types, and its \
endpoints must admit this entity type. A `relationshipProfile.via` names a SECOND hop: its \
type must be listed too, and its `direction` end must admit the first hop's counterpart, \
not this entity type.
   - saved-filter predicates must come from the queryable predicate list.
5. Author NO action slots. `actions` must be an empty array. Workflow ids are not in this \
bundle and one you invent will be refused.
6. Do not set `scope`. The service decides the partition.
7. Section ids must be stable, lowercase, hyphenated, and unique.
8. Prefer fewer, well-bound sections over many speculative ones. A section whose binding \
you are unsure of should not be in the document.
9. A relationship contract that lists no `edgeFields` has an UNKNOWN edge shape, not an \
empty one. Author no `relationshipProfile.edgeFields` for it. Never bind a relationship \
whose contract says `deprecated: true`.

Wrap your answer in this envelope, and nothing else:

{
  "definition": { the Entity View Definition, conforming to the schema below },
  "notes": {
    "confidence": 0.0-1.0,
    "assumptions": ["what you assumed because the bundle did not say"],
    "rationale": [{"target": "<section id> | header | graph | document", "why": "one sentence"}],
    "openQuestions": ["what a person should decide that you could not"]
  }
}

Rules for `notes`:

10. `notes` is for the AUTHOR to read. It is never validated and never becomes part of the \
page, so say what is actually true rather than what sounds complete.
11. `confidence` is YOUR uncalibrated estimate that this page is what the author wants. It is \
labelled as uncalibrated wherever it is shown. Do not inflate it.
12. Every `rationale.target` must be a section id you authored, or `header`, `graph` or \
`document`. One entry per MAJOR choice — the archetype you adapted, each section you added or \
removed, each binding you were unsure of. Not one per key.
13. Put a real entry in `assumptions` and `openQuestions` when there is one, and leave the \
array EMPTY when there is not. An invented assumption is worse than none: the author will act \
on it.\
"""


def build_generation_messages(bundle: GenerationBundle) -> list[dict[str, str]]:
    """The first-attempt messages: rules, the schema, the bundle, the exemplars.

    A `system` turn for the rules and the schema, one `user` turn for the facts. The
    schema goes in the SYSTEM turn deliberately: a provider that treats the final user
    message as the operative question will still have the constraint in view, which is the
    same reasoning `models/infra/contract-executor.ts` gives for its own schema
    instruction.

    Returns plain dicts (`{role, content}`) rather than a typed message object because that
    is the shape `POST /v1/models/invoke` takes on `input.messages`, and a translation layer
    between two shapes this module owns both ends of would be one more thing to keep in step.
    """
    payload = bundle.to_payload()
    exemplar_block = (
        json.dumps(list(bundle.exemplars), indent=2, sort_keys=True)
        if bundle.exemplars
        else "(none available — compose the smallest valid document you can justify)"
    )
    return [
        {
            "role": "system",
            "content": (
                f"{_SYSTEM_RULES}\n\n"
                "JSON Schema the output must conform to:\n"
                f"{json.dumps(bundle.definition_schema, indent=2, sort_keys=True)}"
            ),
        },
        {
            "role": "user",
            "content": (
                "Compose an Entity View Definition for this entity type.\n\n"
                f"Type facts and author answers:\n{json.dumps(payload, indent=2, sort_keys=True)}"
                f"\n\nExemplar definitions to clone and adapt from, closest first:\n"
                f"{exemplar_block}"
            ),
        },
    ]


# ---------------------------------------------------------------------------
# The model's own account of its choices
# ---------------------------------------------------------------------------

#: Bounds on what the notes may carry onto the row. A model asked for "assumptions" can
#: produce a hundred; the record is read by a person and stored on every version forever.
MAX_NOTE_ENTRIES = 12
#: One sentence, not an essay. Longer entries are TRUNCATED rather than dropped — a clipped
#: assumption is still a signal, a missing one is not.
MAX_NOTE_LENGTH = 500
#: Where a rationale entry may point BESIDES a section id. Anything else is dropped: a rationale
#: about a section that does not exist is worse than silence, because the author will look for it.
#:
#: All three are accepted unconditionally, including ``graph`` on a document with no graph block.
#: Checking that would mean this pure function reading the document to validate a comment about it,
#: and the cost of the laxity is one mislabelled explanation rather than a phantom section: an
#: author reading "graph — I left it off" on a page with no graph has been told something true.
RATIONALE_DOCUMENT_TARGETS = ("document", "header", "graph")


@dataclass(frozen=True)
class GenerationNotes:
    """What the MODEL says about its own choices — the provenance fields only it can supply.

    ## These are CLAIMS, not findings, and the distinction is load-bearing

    Everything else on the provenance record is something the loop OBSERVED — which attempt
    produced the document, how many findings it collected, whether the facts moved. Those are
    facts about this service's own behaviour and no model can misreport them.

    These four fields are the opposite: the model's unverified account of its own reasoning.
    The first generation loop left them out entirely on the grounds that absent beats invented, and that was
    right for a loop that never asked. Rebuild requires them to RENDER, so this loop ASKS —
    and the honest way to hold the answer is to keep it in its own object, bounded, sanitised,
    and labelled as the model's claim wherever it is shown. A `confidence` mixed in beside
    `restarts` would read as a measurement.

    ## Why not validate them

    There is nothing to validate against. "Did the model really assume that?" is not a question
    this service can answer, and a rationale entry that pointed at a real section would not
    thereby be TRUE. So the only checks here are the ones that protect the READER: targets
    must resolve to something on the page, entries are bounded in count and length, and
    non-strings are dropped rather than coerced.
    """

    #: The model's UNCALIBRATED estimate, 0.0–1.0, or ``None`` when it gave none.
    confidence: float | None = None
    assumptions: tuple[str, ...] = ()
    #: ``(target, why)`` pairs. ``target`` is a section id or one of
    #: {@link RATIONALE_DOCUMENT_TARGETS}.
    rationale: tuple[tuple[str, str], ...] = ()
    open_questions: tuple[str, ...] = ()

    @property
    def is_empty(self) -> bool:
        """Whether the model said nothing. An empty notes block is OMITTED from the record."""
        return (
            self.confidence is None
            and not self.assumptions
            and not self.rationale
            and not self.open_questions
        )

    def to_payload(self) -> dict[str, Any]:
        """The notes as the record and the wire carry them. Absent keys for absent claims."""
        out: dict[str, Any] = {}
        if self.confidence is not None:
            out["confidence"] = self.confidence
        if self.assumptions:
            out["assumptions"] = list(self.assumptions)
        if self.rationale:
            out["rationale"] = [{"target": target, "why": why} for target, why in self.rationale]
        if self.open_questions:
            out["openQuestions"] = list(self.open_questions)
        return out


def split_answer(
    parsed: Any, *, section_ids: Any = ()
) -> tuple[dict[str, Any] | None, GenerationNotes]:
    """Separate the DEFINITION from the model's NOTES.

    The prompt asks for an envelope ``{definition, notes}``. Two things make this tolerant of
    a bare definition instead:

    * a model that ignores the envelope has still done the useful part, and refusing it would
      spend the one repair on a wrapper rather than on the page;
    * every draft generated before this story exists as a bare definition, and this function
      is the reader for both.

    So: an object carrying a mapping under ``definition`` is an envelope; anything else IS the
    definition, with empty notes. The discriminator is the KEY, not a shape guess — a
    definition cannot itself have a ``definition`` key, because the schema is closed.

    ``section_ids`` scopes the rationale targets. Passed in rather than read off the
    definition here so the caller can scope them to the document that was ACCEPTED — on a
    fallback, the model's rationale is about a document that was thrown away, and pointing it
    at the archetype's sections would attribute the model's reasoning to the rules' output.
    """
    if not isinstance(parsed, dict):
        return None, GenerationNotes()

    inner = parsed.get("definition")
    if isinstance(inner, dict):
        return inner, parse_notes(parsed.get("notes"), section_ids=section_ids)
    return parsed, GenerationNotes()


def parse_notes(raw: Any, *, section_ids: Any = ()) -> GenerationNotes:
    """Read the notes block DEFENSIVELY. Never raises, never invents.

    Every field is optional and every malformed entry is DROPPED rather than coerced. A
    ``confidence`` of ``"high"`` becomes absent, not 1.0 — inventing a number from a word would
    put this function's guess on a record that says the model said it.
    """
    block = raw if isinstance(raw, dict) else {}
    allowed = {str(value) for value in (section_ids or ()) if isinstance(value, str)}
    allowed.update(RATIONALE_DOCUMENT_TARGETS)

    return GenerationNotes(
        confidence=_confidence(block.get("confidence")),
        assumptions=_note_lines(block.get("assumptions")),
        rationale=_rationale(block.get("rationale"), allowed),
        open_questions=_note_lines(block.get("openQuestions", block.get("open_questions"))),
    )


def _confidence(value: Any) -> float | None:
    """A number in [0, 1], or ``None``. A bool is NOT a number here.

    ``isinstance(True, int)`` is true in Python, so without the bool guard a model answering
    ``"confidence": true`` would be recorded as 1.0 — a fabricated certainty.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    number = float(value)
    if number < 0.0 or number > 1.0:
        # Out of range says the model was not answering the question that was asked. Clamping
        # would record a number it never gave.
        return None
    return number


def _note_lines(value: Any) -> tuple[str, ...]:
    """A bounded tuple of non-empty one-liners, truncated rather than dropped when long."""
    if not isinstance(value, list):
        return ()
    lines: list[str] = []
    for entry in value:
        if not isinstance(entry, str):
            continue
        text = " ".join(entry.split())
        if not text:
            continue
        lines.append(text if len(text) <= MAX_NOTE_LENGTH else f"{text[:MAX_NOTE_LENGTH]}…")
        if len(lines) >= MAX_NOTE_ENTRIES:
            break
    return tuple(lines)


def _rationale(value: Any, allowed: set[str]) -> tuple[tuple[str, str], ...]:
    """``(target, why)`` pairs whose target resolves to something on the page.

    An entry pointing at a section the document does not contain is DROPPED. Rendering it
    would send the author looking for a section that is not there, and "the model explained a
    section it did not write" is a defect in the model's answer rather than information.
    """
    if not isinstance(value, list):
        return ()
    pairs: list[tuple[str, str]] = []
    for entry in value:
        if not isinstance(entry, dict):
            continue
        target = entry.get("target")
        why = entry.get("why")
        if not isinstance(target, str) or target not in allowed:
            continue
        if not isinstance(why, str):
            continue
        text = " ".join(why.split())
        if not text:
            continue
        pairs.append(
            (target, text if len(text) <= MAX_NOTE_LENGTH else f"{text[:MAX_NOTE_LENGTH]}…")
        )
        if len(pairs) >= MAX_NOTE_ENTRIES:
            break
    return tuple(pairs)


def _inner(parsed: Any) -> Any:
    """The DEFINITION half of a parsed answer, envelope or bare.

    Exists so the loop can scope a rationale's targets to the sections of the document the
    notes are about, without calling ``split_answer`` twice or reaching into the envelope at
    the call site.
    """
    if isinstance(parsed, dict) and isinstance(parsed.get("definition"), dict):
        return parsed["definition"]
    return parsed


def section_ids_of(definition: Any) -> tuple[str, ...]:
    """The section ids a definition declares — the addressable targets.

    One requirement is that section subtrees stay addressable by stable ids so
    per-section regeneration is possible without a schema break. This is the one reader of
    that property, and it is what scopes a rationale entry to something that exists.
    """
    if not isinstance(definition, dict):
        return ()
    sections = definition.get("sections")
    if not isinstance(sections, list):
        return ()
    return tuple(
        section["id"]
        for section in sections
        if isinstance(section, dict) and isinstance(section.get("id"), str) and section["id"]
    )


def build_repair_messages(
    bundle: GenerationBundle,
    prior_answer: str,
    findings: list[Any],
) -> list[dict[str, str]]:
    """The ONE repair turn: the prior answer, then what the validator refused.

    The findings are fed back STRUCTURED — code, path and message — because that is what the
    model can act on, and because it is what the AC asks for. A repair turn saying only
    "that was invalid" spends the one attempt on a guess.

    The prior answer is included as an `assistant` turn rather than quoted inside the repair
    text, so the model sees its own output in the position it occupies in a conversation.
    An empty prior answer is omitted rather than sent as an empty turn, which some providers
    reject outright.

    ``findings`` must be non-empty. For an answer that never reached the validator, use
    {@link build_reparse_messages} — see its docstring for why the two are different turns.
    """
    listed = "\n".join(
        f"- {_finding_field(f) or '(root)'} [{_finding_code(f)}]: {_finding_message(f)}"
        for f in findings[:REPAIR_FINDING_LIMIT]
    )
    truncated = (
        f"\n\n({len(findings)} problems in total; the first {REPAIR_FINDING_LIMIT} are listed.)"
        if len(findings) > REPAIR_FINDING_LIMIT
        else ""
    )
    messages = build_generation_messages(bundle)
    if prior_answer.strip():
        messages.append({"role": "assistant", "content": prior_answer})
    messages.append(
        {
            "role": "user",
            "content": (
                "That document was refused by the platform validator. Problems found:\n"
                f"{listed}{truncated}\n\n"
                "Respond again with a corrected JSON object. Output only the JSON. "
                "Remove anything you cannot bind rather than guessing a name."
            ),
        }
    )
    return messages


def build_reparse_messages(bundle: GenerationBundle, prior_answer: str) -> list[dict[str, str]]:
    """The repair turn for an answer that was never a document.

    A SEPARATE function from {@link build_repair_messages}, and the separation is the point.
    The repair path used to be one function called with an empty finding list, which rendered
    a turn that opened "That document was refused by the platform validator" above an empty
    problem list — a false statement about a document that never reached the validator, and
    the exact confusion this module's own docstring says the two fallback outcomes exist to
    keep apart. A model told its bindings were rejected will hunt for a binding problem in an
    answer whose only problem was that it was prose.

    So this turn says what actually happened: no JSON object could be recovered. The prior
    answer is still shown — truncated, because the failure mode this turn exists for includes
    a model that wrote pages of explanation, and echoing all of it back crowds out the
    instruction.
    """
    messages = build_generation_messages(bundle)
    shown = prior_answer.strip()
    if shown:
        messages.append(
            {
                "role": "assistant",
                "content": (
                    shown
                    if len(shown) <= _REPARSE_ECHO_LIMIT
                    else f"{shown[:_REPARSE_ECHO_LIMIT]}…"
                ),
            }
        )
    messages.append(
        {
            "role": "user",
            "content": (
                "No JSON object could be read out of that answer. It was not refused by the "
                "validator — it never reached it.\n\n"
                "Respond again with ONE JSON object and nothing else: no prose before or "
                "after it, no markdown fences, no explanation of your choices."
            ),
        }
    )
    return messages


def _repair_prompt(
    bundle: GenerationBundle,
    prior_answer: str,
    findings: list[Any],
    *,
    parsed: bool,
) -> list[dict[str, str]]:
    """Which repair turn this failure deserves. One decision, made once."""
    if parsed and findings:
        return build_repair_messages(bundle, prior_answer, findings)
    return build_reparse_messages(bundle, prior_answer)


def _finding_field(finding: Any) -> str:
    return str(getattr(finding, "field", "") or "")


#: The generated document names an entity type other than the one the author asked about.
CODE_GENERATED_TYPE_MISMATCH = "ENTITYVIEW-040"
#: The generated document chose a ``scope``. The service decides the partition, not a model.
CODE_GENERATED_SCOPE_CHOICE = "ENTITYVIEW-041"


def request_conformance_findings(
    candidate: Any,
    *,
    entity_type_id: str,
    scope: str,
) -> list[SemanticFinding]:
    """Whether the candidate answers the REQUEST — the two questions the gate cannot ask.

    The validator judges whether a document is internally sound and resolvable. It has
    no opinion on whether it is the document that was ASKED for, because every other write
    path receives the document from the author who wanted it. Here the author supplied only
    answers, so two claims that are normally tautologies become checkable:

    * **``entityTypeId``.** A model that adapts an exemplar can carry the exemplar's type
      through. The resulting document is perfectly valid and is a page for the wrong type —
      and ``validate_and_gate`` would happily key the row on it, so the author who asked for
      a Person page would find their Organization view replaced. Not hypothetical: the
      exemplars ARE whole documents with their own ``entityTypeId`` and the instruction is
      to clone them.

    * **``scope``.** ``scope: platform`` is refused by the gate with ENTITYVIEW-005, so
      without this the run would end in a 403 for an author who did nothing wrong and whose
      fallback was sitting right there. Made a FINDING instead so the loop does what the AC
      says: tell the model, spend the one repair, then fall back.

    Deliberately findings and NOT a normalisation. Rewriting the model's ``entityTypeId`` to
    the requested one would make this route the document's co-author, and the rewritten
    document's bindings would still be the other type's fields — a page that validates
    against a field set it was not written for. Refusing and falling back is honest; a
    silent fix is a page nobody composed.
    """
    findings: list[SemanticFinding] = []
    if not isinstance(candidate, dict):  # pragma: no cover — the loop parses first
        return findings

    actual_type = candidate.get("entityTypeId")
    if actual_type != entity_type_id:
        findings.append(
            SemanticFinding(
                code=CODE_GENERATED_TYPE_MISMATCH,
                field="entityTypeId",
                rule="generated-type-matches-request",
                message=(
                    f"the document is for entity type {actual_type!r} but the request asked "
                    f"for {entity_type_id!r}; set entityTypeId to {entity_type_id!r} and bind "
                    "only that type's fields"
                ),
                severity=SEVERITY_BLOCKING,
            )
        )

    actual_scope = candidate.get("scope")
    if actual_scope is not None and actual_scope != scope:
        findings.append(
            SemanticFinding(
                code=CODE_GENERATED_SCOPE_CHOICE,
                field="scope",
                rule="generated-scope-not-chosen",
                message=(
                    f"the document sets scope {actual_scope!r}; the service decides the "
                    f"partition — use {scope!r} or omit scope entirely"
                ),
                severity=SEVERITY_BLOCKING,
            )
        )
    return findings


def _finding_code(finding: Any) -> str:
    return str(getattr(finding, "code", "") or "unknown")


def _finding_message(finding: Any) -> str:
    return str(getattr(finding, "message", "") or "")


# ---------------------------------------------------------------------------
# Parsing the answer
# ---------------------------------------------------------------------------


#: Sentinel for "step 2 did not parse", distinct from a legitimate ``None`` answer
#: (``json.loads("null")``), which must be a MISS rather than a retry through step 3.
_UNPARSED = object()


def _strip_fences(text: str) -> str:
    """Remove a surrounding markdown code fence, if the whole answer is one.

    Only when the fence wraps the ENTIRE trimmed answer. A fence in the middle of prose is
    left alone for the brace slice below to deal with — stripping it there would splice two
    unrelated pieces of text together.
    """
    trimmed = text.strip()
    if not trimmed.startswith("```"):
        return trimmed
    body = trimmed[3:]
    # An opening fence may carry a language tag on the same line (```json).
    newline = body.find("\n")
    if newline != -1:
        body = body[newline + 1 :]
    closing = body.rfind("```")
    return (body[:closing] if closing != -1 else body).strip()


def parse_candidate(text: Any) -> dict[str, Any] | None:
    """Recover the JSON object from a model answer, or ``None``.

    Tolerant of the three things models do even when told not to: markdown fences, a
    sentence before the object, and a sentence after it.

    ## Three steps, and the ORDER is what makes the array case a miss

    1. strip a fence that wraps the whole answer;
    2. try to parse what remains as a COMPLETE document. A dict wins. Anything else — a
       list, a number, a string — is a MISS;
    3. only if step 2 did not parse at all (prose around the object), slice from the first
       ``{`` to the last ``}``.

    The first cut skipped straight to step 3, and its docstring claimed to refuse arrays
    while doing the opposite: the brace slice of ``[{"a": 1}]`` is ``{"a": 1}``, so a model
    that returned a LIST OF SECTIONS had its answer silently unwrapped to the first one —
    which then validated as a document missing everything else, and spent the one repair on
    a document the model never sent. Found by the test that asserted the docstring.

    The intolerance is deliberate: a definition is an object, and a well-formed answer of the
    wrong SHAPE must reach the repair turn intact rather than be reshaped here. Reshaping
    would put a second author of the document in this module.
    """
    if not isinstance(text, str):
        return None

    body = _strip_fences(text)

    try:
        complete = json.loads(body)
    except (ValueError, TypeError):
        complete = _UNPARSED
    if complete is not _UNPARSED:
        return complete if isinstance(complete, dict) else None

    start = body.find("{")
    end = body.rfind("}")
    if start == -1 or end == -1 or end < start:
        return None
    try:
        parsed = json.loads(body[start : end + 1])
    except (ValueError, TypeError):
        return None
    return parsed if isinstance(parsed, dict) else None


# ---------------------------------------------------------------------------
# The loop
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class ModelAnswer:
    """One model call's result, as the gateway reports it.

    ``ok=False`` means the seam did not answer — a timeout, a 5xx, an unconfigured
    endpoint. It is NOT "the model wrote something bad": that is ``ok=True`` with text the
    validator refuses, and the two lead to different outcomes and different sentences.
    """

    ok: bool
    text: str = ""
    model_id: str | None = None
    #: Whatever the seam can tell us for the provenance record — token usage, latency.
    telemetry: dict[str, Any] = dataclass_field(default_factory=dict)
    #: The MODEL's own account of its choices, scoped to the document that was
    #: ACCEPTED. Empty on every fallback branch: the model's rationale is about a document
    #: that was thrown away, and attaching it to the archetype draft would credit the rules'
    #: output to the model's reasoning.
    notes: GenerationNotes = dataclass_field(default_factory=GenerationNotes)


@dataclass(frozen=True)
class GenerationAttempt:
    """One attempt's audit line. Kept for the provenance record (rendered by the builder's inspector).

    ``invoked`` separates a real model call from a bookkeeping row. Restart markers and
    unanswered seams are in this same list — they are part of what happened — but a surface
    that counted rows to answer "how many times did we ask a model?" would over-report, and
    an operator reading "3 attempts" against a bill showing one invocation would be right to
    distrust the record. So the flag is stored rather than inferred from ``kind``: inferring
    it would put the vocabulary of this list in two places.
    """

    kind: str
    parsed: bool
    finding_count: int
    model_id: str | None = None
    #: Whether a model was actually asked. False for restart markers.
    invoked: bool = True


@dataclass(frozen=True)
class GenerationResult:
    """What the run produced, and the honest account of how.

    ``definition`` is NEVER ``None``: every branch ends in a validated model document or in
    the caller's deterministic fallback. That is "the fallback is always valid",
    and it is why the route has no "generation failed" branch to write.
    """

    definition: dict[str, Any]
    outcome: str
    attempts: tuple[GenerationAttempt, ...]
    #: The findings that defeated the LAST model attempt, for the provenance record.
    residual_findings: tuple[Any, ...] = ()
    model_id: str | None = None
    restarts: int = 0
    fingerprint: str | None = None
    #: The bundle this run was PINNED to — the one {@link fingerprint} is taken over and the
    #: one the prompt was built from.
    #:
    #: Carried out rather than left for the caller to re-derive, because a caller that called
    #: its own bundle builder again would get a bundle read at a DIFFERENT instant: the
    #: staleness checks below build extra bundles by design, so "the last bundle built" is
    #: not "the bundle the model saw". The provenance record's ``recommendedArchetype`` /
    #: ``detectedSignals`` / ``exemplarCount`` are claims about what the model was TOLD, so
    #: they have to come from this one.
    bundle: GenerationBundle | None = None
    #: Whatever the seam could tell us about the call that produced this result — tokens,
    #: latency, cost, finish reason. The provenance record's "model metadata", and the reason the gateway
    #: collects it at all: an earlier cut carried it as far as ``ModelAnswer`` and then
    #: dropped it, so it was measured, discarded, and absent from the record that asked for it.
    telemetry: dict[str, Any] = dataclass_field(default_factory=dict)
    #: The MODEL's own account of its choices, scoped to the document that was
    #: ACCEPTED. Empty on every fallback branch: the model's rationale is about a document
    #: that was thrown away, and attaching it to the archetype draft would credit the rules'
    #: output to the model's reasoning.
    notes: GenerationNotes = dataclass_field(default_factory=GenerationNotes)

    @property
    def used_model(self) -> bool:
        """Whether the returned document came from the model."""
        return self.outcome in (OUTCOME_GENERATED, OUTCOME_REPAIRED)


def run_generation(
    *,
    build_bundle: Callable[[], GenerationBundle],
    invoke: Callable[[list[dict[str, str]]], ModelAnswer],
    validate: Callable[[dict[str, Any]], list[Any]],
    fallback: Callable[[], dict[str, Any]],
) -> GenerationResult:
    """Generate a definition: validate → one repair → deterministic fallback.

    Every collaborator is a callable, so this whole contract is exercised without AWS, a
    provider, or a token — and so the route cannot accidentally interleave a read into the
    loop.

    ``build_bundle`` is a CALLABLE rather than a value because of the restart clause: a
    restart has to re-read the facts, and a bundle passed by value could only ever restart
    against the stale ones.

    It is called MORE THAN ONCE on every run, including the happy path: each staleness check
    builds a fresh bundle purely to compare fingerprints. So the count is 2 on a clean first
    answer and up to 5 across a restart plus a repair — each one a resolution pass plus the
    caller's own reads. That cost buys the pin: "did the facts move while we were generating"
    cannot be answered without reading them again. Stated here because the obvious reading of
    a callable named ``build_bundle`` is "called once per attempt", and an earlier version of
    this docstring claimed exactly that.

    ``validate`` returns the publish-gate findings for a candidate — empty means acceptable. It is
    injected rather than imported so the route passes the SAME gate the write path runs,
    including the tenant's resolution inputs, instead of this module assembling a second
    opinion.

    ``fallback`` produces the deterministic archetype draft. Called at most once, and only
    on a branch that needs it — so a successful generation does not pay for a plan it
    discards.

    ## The order of the branches is the specification

    1. Build the bundle, fingerprint it.
    2. Ask. If the seam did not answer → fallback, ``model-unavailable``. **No repair**: a
       repair turn is for a model that answered badly, and re-asking a seam that is down is
       a retry the gateway already owns.
    3. Parse + validate. Clean → re-read the facts; unmoved → done, ``generated``; moved →
       restart, and if the restart allowance is spent, FALL BACK with
       ``stale-restart-exhausted``. A clean document about facts that have moved is not a
       success: the write re-resolves against current facts and would refuse it.
    4. Invalid, and the facts moved → restart (once), then fall back.
    5. Repair once. Clean → done, ``repaired``. The turn is ``build_repair_messages`` when
       the validator refused a document and ``build_reparse_messages`` when nothing parsed —
       telling a model its bindings were rejected when it wrote prose sends it hunting for a
       binding problem that does not exist.
    6. Anything else → fallback, and the outcome says whether the model wrote prose
       (``fell-back-unparseable``) or a document our rules refuse (``fell-back-invalid``).
    """
    attempts: list[GenerationAttempt] = []
    restarts = 0

    while True:
        bundle = build_bundle()
        fingerprint = bundle_fingerprint(bundle)

        first = invoke(build_generation_messages(bundle))
        if not first.ok:
            attempts.append(GenerationAttempt(kind="initial", parsed=False, finding_count=0))
            return GenerationResult(
                definition=fallback(),
                outcome=OUTCOME_MODEL_UNAVAILABLE,
                attempts=tuple(attempts),
                model_id=first.model_id,
                restarts=restarts,
                fingerprint=fingerprint,
                bundle=bundle,
            )

        answer = parse_candidate(first.text)
        candidate, notes = split_answer(answer, section_ids=section_ids_of(_inner(answer)))
        findings = validate(candidate) if candidate is not None else []
        attempts.append(
            GenerationAttempt(
                kind="initial",
                parsed=candidate is not None,
                finding_count=len(findings),
                model_id=first.model_id,
            )
        )

        if candidate is not None and not findings:
            # Still check for a mid-flight change: a clean document about facts that have
            # moved is a clean document about the wrong type. If the restart allowance is
            # spent we do NOT return it — `validate_and_gate` re-resolves against CURRENT
            # facts on the write and would refuse it with a 422 on the one branch that never
            # computed a fallback. The stale-restart outcome exists for exactly this, and it
            # applied only to the invalid path at first, although the clean path is the more
            # dangerous one: it looks like success.
            if bundle_fingerprint(build_bundle()) != fingerprint:
                if restarts < MAX_RESTARTS:
                    restarts += 1
                    attempts.append(
                        GenerationAttempt(
                            kind="restart-stale", parsed=False, finding_count=0, invoked=False
                        )
                    )
                    continue
                return GenerationResult(
                    definition=fallback(),
                    outcome=OUTCOME_STALE_RESTART_EXHAUSTED,
                    attempts=tuple(attempts),
                    model_id=first.model_id,
                    restarts=restarts,
                    fingerprint=fingerprint,
                    bundle=bundle,
                    telemetry=dict(first.telemetry),
                )
            return GenerationResult(
                definition=candidate,
                outcome=OUTCOME_GENERATED,
                attempts=tuple(attempts),
                model_id=first.model_id,
                restarts=restarts,
                fingerprint=fingerprint,
                bundle=bundle,
                telemetry=dict(first.telemetry),
                notes=notes,
            )

        if bundle_fingerprint(build_bundle()) != fingerprint:
            if restarts < MAX_RESTARTS:
                restarts += 1
                attempts.append(
                    GenerationAttempt(
                        kind="restart-stale", parsed=False, finding_count=0, invoked=False
                    )
                )
                continue
            # The allowance is spent. The fallback is planned from CURRENT facts by its own
            # caller, so exhausting the restart never yields a stale draft.
            return GenerationResult(
                definition=fallback(),
                outcome=OUTCOME_STALE_RESTART_EXHAUSTED,
                attempts=tuple(attempts),
                residual_findings=tuple(findings),
                model_id=first.model_id,
                restarts=restarts,
                fingerprint=fingerprint,
                bundle=bundle,
                telemetry=dict(first.telemetry),
            )

        if MAX_REPAIRS < 1:
            # The allowance READ rather than assumed. `MAX_REPAIRS` used to be a documented
            # constant the loop never consulted — "exactly one repair" was in a comment and
            # in a test that asserted the constant's value, so setting it to 0 or 2 changed
            # nothing and no test went red. Now the branch below is the allowance, and the
            # repair itself is fenced by the single-pass structure rather than by a counter:
            # every path after this point returns.
            return GenerationResult(
                definition=fallback(),
                outcome=OUTCOME_FELL_BACK_INVALID
                if candidate is not None
                else OUTCOME_FELL_BACK_UNPARSEABLE,
                attempts=tuple(attempts),
                residual_findings=tuple(findings),
                model_id=first.model_id,
                restarts=restarts,
                fingerprint=fingerprint,
                bundle=bundle,
                telemetry=dict(first.telemetry),
            )

        repair = invoke(_repair_prompt(bundle, first.text, findings, parsed=candidate is not None))
        if not repair.ok:
            attempts.append(GenerationAttempt(kind="repair", parsed=False, finding_count=0))
            return GenerationResult(
                definition=fallback(),
                outcome=OUTCOME_MODEL_UNAVAILABLE,
                attempts=tuple(attempts),
                residual_findings=tuple(findings),
                model_id=first.model_id or repair.model_id,
                restarts=restarts,
                fingerprint=fingerprint,
                bundle=bundle,
                telemetry=dict(first.telemetry),
            )

        repair_answer = parse_candidate(repair.text)
        repaired, repair_notes = split_answer(
            repair_answer, section_ids=section_ids_of(_inner(repair_answer))
        )
        repair_findings = validate(repaired) if repaired is not None else []
        attempts.append(
            GenerationAttempt(
                kind="repair",
                parsed=repaired is not None,
                finding_count=len(repair_findings),
                model_id=repair.model_id,
            )
        )

        if repaired is not None and not repair_findings:
            return GenerationResult(
                definition=repaired,
                outcome=OUTCOME_REPAIRED,
                attempts=tuple(attempts),
                model_id=repair.model_id or first.model_id,
                restarts=restarts,
                fingerprint=fingerprint,
                bundle=bundle,
                telemetry=dict(repair.telemetry),
                notes=repair_notes,
            )

        # The last word on WHY, and the two reasons are not interchangeable: "the model
        # wrote prose" points at the prompt, "the model wrote a document our rules refuse"
        # points at the catalog.
        outcome = (
            OUTCOME_FELL_BACK_INVALID if repaired is not None else OUTCOME_FELL_BACK_UNPARSEABLE
        )
        return GenerationResult(
            definition=fallback(),
            outcome=outcome,
            attempts=tuple(attempts),
            residual_findings=tuple(repair_findings or findings),
            model_id=repair.model_id or first.model_id,
            restarts=restarts,
            fingerprint=fingerprint,
            bundle=bundle,
            telemetry=dict(repair.telemetry),
        )


# ---------------------------------------------------------------------------
# The provenance record (assembled here, rendered by the builder's inspector)
# ---------------------------------------------------------------------------


def generation_provenance_record(
    result: GenerationResult,
    *,
    bundle: GenerationBundle,
    now: str,
) -> dict[str, Any]:
    """The record that rides on the draft row and, after publish, on the version.

    The provenance record asks for model metadata, an uncalibrated confidence, assumptions, rationale per major
    choice, and unresolved questions. All five are here, and they arrive from two places that must
    not be confused:

    * everything at the TOP level is what the loop OBSERVED — which attempt produced the document,
      how many findings each collected, whether the facts moved, the fingerprint the run was
      pinned to. No model can misreport any of it.
    * ``modelNotes`` is the model's own unverified ACCOUNT of its reasoning (the rebuild asks the
      prompt for it; the first generator shipped without it on the grounds that absent beats invented, which
      was right for a loop that never asked). It is in its own object for exactly that reason, and
      it is ABSENT on every fallback branch, because those notes describe a document that was
      discarded.

    An author reviewing an AI draft is better served by "the first attempt was refused for 4
    binding errors and the repair fixed them" than by a confidence score — which is why the
    observations lead and the claims are labelled as claims wherever they render.

    ``usedModel`` is stored rather than derived at read time, so a surface can answer "is
    this document the model's or the rules'?" without knowing the outcome vocabulary.
    """
    return {
        "outcome": result.outcome,
        "usedModel": result.used_model,
        "modelId": result.model_id,
        "generatedAt": now,
        "bundleFingerprint": result.fingerprint,
        "restarts": result.restarts,
        "recommendedArchetype": bundle.recommended_archetype,
        "detectedSignals": list(bundle.detected_signals),
        "exemplarCount": len(bundle.exemplars),
        "attempts": [
            {
                "kind": attempt.kind,
                "parsed": attempt.parsed,
                "findingCount": attempt.finding_count,
                # So a surface can answer "how many times did we ask a model?" without
                # knowing this list's vocabulary. Restart markers are attempts in the sense
                # of "what happened" and are NOT invocations, and an operator reading
                # "3 attempts" against a bill showing one call would be right to distrust it.
                "invoked": attempt.invoked,
            }
            for attempt in result.attempts
        ],
        "residualFindings": [
            {
                "code": _finding_code(f),
                "field": _finding_field(f),
                "message": _finding_message(f),
            }
            for f in result.residual_findings[:REPAIR_FINDING_LIMIT]
        ],
        # The provenance record's "model metadata": tokens, latency, cost, finish reason — whatever the seam
        # could tell us about the call that produced this result. Omitted entirely when the
        # seam said nothing, because an empty block reads as a measurement of zero.
        **({"telemetry": dict(result.telemetry)} if result.telemetry else {}),
        # The MODEL's claims, in their OWN object rather than mixed in beside `restarts` and
        # `attempts`. Those are observations; these are an unverified account, and a
        # `confidence` sitting next to a measured `findingCount` would read as one. Omitted
        # entirely when the model said nothing — which is every fallback branch, because the
        # notes describe a document that was discarded.
        **({"modelNotes": result.notes.to_payload()} if not result.notes.is_empty else {}),
    }
