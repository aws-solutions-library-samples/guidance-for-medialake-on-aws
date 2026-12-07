"""Prompt/model attribution (``generated_by``) — one closed shape for every plane.

A metadata value an AI produced carries, alongside its run provenance, WHICH
prompt (and version) asked for it and WHICH model answered. The asset
whole-namespace plane, the segment plane and the entity plane all store that
block, and the lineage projector reads it off their events. Keeping one
normaliser here is what keeps the three from drifting — the asset plane used to
own a private copy that the other two never adopted, so segments and entities
simply did not record attribution at all.

The stored shape is snake_case and closed: only the keys in
:data:`GENERATED_BY_FIELDS`, only scalars. A node cannot smuggle payload into a
provenance field, and a reader sees the same shape on every version row. The
wire shape is the camelCase mirror (:func:`project_generated_by`).

Pure: no AWS imports, safe in any domain layer.
"""

from __future__ import annotations

import re
from typing import Any

#: Every attribution field a version may record, in stored (snake_case) spelling.
GENERATED_BY_FIELDS: tuple[str, ...] = (
    "prompt_id",
    "prompt_version",
    "prompt_alias",
    "provider_id",
    "model_id",
    "enforcement_mode",
    # The Models Service's id for the call — the one field that joins a stored
    # value to the exact compiled prompt that was sent.
    "invocation_id",
    # How far upstream of the WRITING node the attributed call ran (0 = the writer
    # itself, 1 = its direct input, …) and which step made it. Present when the
    # writer resolved attribution across hops, so a reader can say "via
    # analyze_collect, 2 steps upstream" rather than implying the writer itself
    # called the model.
    "hops",
    "source_step",
    "source_node_run_id",
)

_INT_FIELDS = frozenset({"prompt_version", "hops"})

#: Smallest legal value per integer field (contract: prompt_version >= 1, hops >= 0).
_INT_MINIMUM = {"prompt_version": 1, "hops": 0}

#: Longest identifier kept. Attribution fields are ids and slugs; the block is
#: copied onto a lane version AND every one of its (up to 1,000-per-call) rows,
#: so an unbounded string from a writer would multiply into item-size pressure.
MAX_FIELD_LENGTH = 256


def _camel(key: str) -> str:
    return re.sub(r"_([a-z])", lambda m: m.group(1).upper(), key)


def normalize_generated_by(raw: Any) -> dict[str, Any]:
    """Normalise a wire or stored attribution block to the closed stored shape.

    Accepts camelCase or snake_case keys. Unknown keys, nested structures and
    empty values are dropped; an unparseable integer field is dropped rather than
    failing the write — attribution is additive and never a reason to refuse a
    value. Returns ``{}`` for anything that is not a mapping.
    """
    if not isinstance(raw, dict):
        return {}
    out: dict[str, Any] = {}
    for key in GENERATED_BY_FIELDS:
        value = raw.get(key, raw.get(_camel(key)))
        if value is None or value == "" or isinstance(value, dict | list | tuple | set):
            continue
        if key in _INT_FIELDS:
            if isinstance(value, bool):
                continue
            try:
                number = int(value)
            except (TypeError, ValueError):
                continue
            if number < _INT_MINIMUM[key]:
                continue
            out[key] = number
        else:
            text = str(value)
            if len(text) > MAX_FIELD_LENGTH:
                # An over-long id is not the id; dropping it is more honest
                # than storing a truncated value that names something else.
                continue
            out[key] = text
    return out


def run_attribution(raw: Any, run_id: str | None) -> dict[str, Any]:
    """The attribution a write may RECORD: normalised, and only for a run.

    A prompt attribution is a claim about what a pipeline run did. A write with no
    run id is a person or an API key, and a body-supplied block would let them
    label their own edit as a model's output — so it is dropped here, for every
    plane, rather than trusted by each route. The event contracts encode the same
    rule (``generated_by`` requires ``created_by_run_id``).
    """
    if not run_id:
        return {}
    return normalize_generated_by(raw)


def project_generated_by(stored: Any) -> dict[str, Any] | None:
    """The camelCase wire projection of a stored block, or ``None`` when empty."""
    normalized = normalize_generated_by(stored)
    if not normalized:
        return None
    return {_camel(key): value for key, value in normalized.items()}


def event_generated_by(stored: Any) -> dict[str, Any] | None:
    """The snake_case block to carry on a ``*MetadataUpdated`` event.

    Identifiers only — never values — which is the event contract's rule. This is
    exactly the stored shape; the function exists so every emitter spells it the
    same way and an empty block is omitted rather than sent as ``{}``.
    """
    normalized = normalize_generated_by(stored)
    return normalized or None


def model_id_of(generated_by: Any, fallback: str | None = None) -> str | None:
    """The model id an attribution block names, else ``fallback``."""
    normalized = normalize_generated_by(generated_by)
    return normalized.get("model_id") or fallback
