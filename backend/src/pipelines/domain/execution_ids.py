"""Execution ids — one format for every way a run can start.

An execution id is also the Step Functions execution NAME, so it is what a
reader sees in the SFN console, in CloudWatch, in a step row's sort key and in
an asset's metadata provenance. Three paths used to mint it three ways:

    event-triggered  {pipelineId}-{sha256(payload)[:16]}   deterministic dedup
    manual           manual-{uuid}
    re-run           rerun-{uuid}

The first was self-describing — the pipeline is right there in the id. The
other two were opaque: a reader holding ``manual-01J…`` could not tell which
pipeline ran without a lookup, and anything that grouped or grepped ids by
pipeline prefix silently missed every manual and re-run execution.

Now every id starts with the pipeline id. The trigger KIND stays visible in the
middle so ``manual`` and ``rerun`` still say how a run began:

    event-triggered  {pipelineId}-{hash16}
    manual           {pipelineId}-manual-{rand16}
    re-run           {pipelineId}-rerun-{rand16}

The tail is 16 hex characters in every form — the event form's is a payload
hash, the others' are random — so the three read alike. Length: a 36-char
pipeline uuid + ``-manual-`` + 16 is 60 characters, 20 inside Step Functions'
80-character execution-name limit. (A full uuid tail landed on exactly 80 and
was caught in dev: correct by luck, and one character of prefix from failing.)

The id is a convenience for humans and logs, not a source of truth. Readers
resolving a run to its pipeline take ``pipelineId`` from the execution record;
parsing the id would work for these three formats and break on the next.
"""

from __future__ import annotations

import hashlib
import json
import secrets
from typing import Any

#: Trigger kinds that appear in the id. The event-triggered form carries none
#: because its tail is a payload hash rather than a fresh id.
MANUAL = "manual"
RERUN = "rerun"


def event_execution_id(pipeline_id: str, event_payload: dict[str, Any]) -> str:
    """Deterministic id for an event-triggered run: ``{pipelineId}-{hash16}``.

    Canonicalised with sorted keys so key order does not change the hash.
    Step Functions rejects duplicate names within 90 days, which is what turns
    this into at-most-once semantics for a replayed event.
    """
    canonical = json.dumps(event_payload, sort_keys=True, separators=(",", ":"))
    payload_hash = hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:16]
    return f"{pipeline_id}-{payload_hash}"


#: Hex characters in a random tail; 64 bits, the same width as the event hash.
_TAIL_HEX = 16


def _random_tail() -> str:
    return secrets.token_hex(_TAIL_HEX // 2)


def manual_execution_id(pipeline_id: str) -> str:
    """Id for a run a person started by hand: ``{pipelineId}-manual-{rand16}``."""
    return f"{pipeline_id}-{MANUAL}-{_random_tail()}"


def rerun_execution_id(pipeline_id: str) -> str:
    """Id for a re-run of an earlier execution: ``{pipelineId}-rerun-{rand16}``."""
    return f"{pipeline_id}-{RERUN}-{_random_tail()}"


def trigger_kind(execution_id: str) -> str | None:
    """``"manual"`` / ``"rerun"`` when the id carries a kind, else ``None``.

    For display and filtering only — never for deriving the pipeline.
    """
    for kind in (MANUAL, RERUN):
        if f"-{kind}-" in execution_id or execution_id.startswith(f"{kind}-"):
            return kind
    return None
