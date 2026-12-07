"""The purge step list and its ordering rules.

Erasure and Trash purge are the same saga; only the reason recorded differs.

Erasure is a **step-checkpointed state machine**, not one call, and this module is
the declaration of what the steps are and why they run in this order. Keeping the
order here rather than inline in the handler makes two things reviewable: which
steps are reachable from an entity id alone, and which orderings are load-bearing
rather than incidental.

**Every step is reachable from the entity id with a named key path**.
Anything requiring a scan would be a step that silently misses rows, and a
silently-incomplete erasure still writes a completion record — which is worse than
failing, because the record is what an auditor trusts.

The one ordering rule that matters: **enumerate before you delete.** The rollup
ledger is what tells erasure which assets to redact and which runs produced
artifacts, so deleting rollups before using them would strand both. Hence
``ENUMERATE`` runs first and ``ROLLUPS`` runs after everything that reads them.
"""

from __future__ import annotations

from typing import Final

#: Read the ledger and the face rows to learn what exists. Reads only — the whole
#: plan for the remaining steps is derived here, so a resumed erasure re-derives it
#: rather than trusting a stale plan.
ENUMERATE: Final[str] = "enumerate"

#: Stored biometric vectors. First destructive step, deliberately: it is the one
#: with the strongest obligation attached and the one whose absence a later step
#: cannot compensate for.
FACES: Final[str] = "faces"

#: Face crops in object storage — the attached-face crops and the review crops
#: published to the derived bucket under the same entity prefix.
CROPS: Final[str] = "crops"

#: Curated presentation art — the poster a human chose for this identity, in the
#: Display bucket, plus its provenance rows.
#:
#: **Deletes rather than supersedes**, unlike every other path that retires art.
#: Replacing or merging art TAGS the old object and lets a 30-day lifecycle rule
#: reclaim it, so a mistake stays recoverable. An erasure makes the opposite
#: promise, so it deletes by PREFIX — which also catches objects tagged earlier
#: and still sitting inside their retention window. Row-driven deletion would miss
#: exactly those, and they are pictures of the person being erased.
ART: Final[str] = "art"

#: Stored voiceprints: delete every speaker-index vector
#: the identity's ``voice`` evidence rows name, then those rows. Runs BEFORE
#: ``EVIDENCE`` because the rows are the only path to the vectors: deleting the rows
#: first would leave vectors no later step can find. Only bound voiceprints are ever
#: stored, so the rows reach every persistent vector of the person.
VOICE: Final[str] = "voice"

#: Evidence bindings — the ``EVIDENCE#`` rows and
#: their ``EVPTR#`` reverse pointers. Rows only; the ``VOICE`` step before it has
#: already deleted the voice vectors (and their rows), the same split as the FACES
#: step deleting vectors because this worker owns that client. Reads only its own
#: prefix — not the ledger — so it joins the walk without touching the
#: LEDGER_READERS invariant.
EVIDENCE: Final[str] = "evidence"

#: Clear ``personId`` from every identity-bearing lane, on every asset the ledger
#: names, across every version. A rewrite, not a row delete: the face WAS detected
#: and the appearance is a true fact about the asset. What must not survive is the
#: binding to a person.
LANES: Final[str] = "lanes"

#: Identity review evidence, per asset (see ``clients.redact_review_evidence`` for
#: why per asset). Reviews survive as decisions; their evidence does not.
REVIEWS: Final[str] = "reviews"

#: Run artifacts for every run that ever contributed — enumerated from the ledger.
#: ON REQUEST, not on expiry: the sweeper's retention pass is a cost backstop, and
#: an erasure that leaves crops sitting in a run prefix until their TTL elapses has
#: not erased anything.
ARTIFACTS: Final[str] = "artifacts"

#: Keep-distinct constraints naming the entity, both directions. A "keep these two
#: distinct" decision is a record ABOUT an erased person and cannot outlive them.
CONSTRAINTS: Final[str] = "constraints"

#: Aggregates, the ledger, and the reverse views. Runs LATE because the ledger is
#: the enumeration source for lanes and artifacts.
ROLLUPS: Final[str] = "rollups"

#: Relationship instances on both sides (each ``REL#`` copy, in both endpoint partitions).
RELATIONSHIPS: Final[str] = "relationships"

#: The ``MERGED#`` redirect row this entity left on its survivor, if it was merged.
#: The survivor keeps its own history; only the pointer to this entity goes.
MERGED: Final[str] = "merged"

#: Every remaining row of the entity's partition except ``CORE`` (metadata and its
#: versions, core snapshots, Activity, run copies, rows that landed during the
#: purge). Pages of at most 90 keys, repeated until the partition is empty.
PARTITION: Final[str] = "partition"

#: Search, graph, embedding and Activity documents, via ``EntityDeleted`` and
#: ``EntityPurged`` (``EntityPurging`` was published when the job started). After
#: PARTITION, so no Activity row is left to be indexed behind the deletion. Publishing
#: is a request; :data:`VERIFY` is what confirms it happened.
PROJECTIONS: Final[str] = "projections"

#: Ask the projection verifier (inside the VPC) whether the search document, the
#: embedding vector, the graph vertex or any Activity document of the entity remains.
#: If one does, the removal events are published again and the step FAILS, so the job
#: resumer retries it through the checkpoint; ``CORE`` is not deleted until every
#: projection is confirmed gone. Without this step a lost or dead-lettered
#: event would leave a projection of an erased person behind a completion record that
#: says otherwise.
VERIFY: Final[str] = "verify"

#: ``CORE`` itself, last, so a reader sees ``purging`` until nothing else is left.
CORE: Final[str] = "core"

#: The completion record and the erasure event. Written last so its presence means
#: what it says.
COMPLETE: Final[str] = "complete"

#: Execution order. The list IS the contract — the handler walks it and skips what
#: the checkpoint says is done.
ORDER: Final[tuple[str, ...]] = (
    ENUMERATE,
    FACES,
    CROPS,
    ART,
    VOICE,
    EVIDENCE,
    LANES,
    REVIEWS,
    ARTIFACTS,
    CONSTRAINTS,
    ROLLUPS,
    RELATIONSHIPS,
    MERGED,
    PARTITION,
    PROJECTIONS,
    VERIFY,
    CORE,
    COMPLETE,
)

#: Steps that must run before ``ROLLUPS`` because they read the ledger it deletes.
#: Asserted by a test rather than left as a comment: the ordering is the only thing
#: standing between "erasure redacted 37 assets" and "erasure redacted 0 assets and
#: reported success".
LEDGER_READERS: Final[frozenset[str]] = frozenset({ENUMERATE, LANES, REVIEWS, ARTIFACTS})


def remaining_steps(completed: list[str] | None) -> list[str]:
    """The steps still to run, in order.

    Resumption is positional, not set-based: a step is skipped only if the
    checkpoint says it completed. Every step is idempotent anyway, so re-running one
    is safe — the checkpoint is an optimisation and a progress report, not a
    correctness mechanism.
    """
    done = set(completed or [])
    return [step for step in ORDER if step not in done]


def is_complete(completed: list[str] | None) -> bool:
    return COMPLETE in set(completed or [])
