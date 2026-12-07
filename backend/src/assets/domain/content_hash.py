"""The asset content-hash **guarantee**.

The acquisition mechanism already ships and this module does not rebuild it. The
active S3 connector reads the native CRC64NVME with **`GetObjectAttributes`** and,
when absent, enqueues an async worker that streams the object, computes CRC64NVME
with the AWS CRT and **re-registers** it. Queue, HEAVY worker and IAM are all
provisioned.

`GetObjectAttributes`, never `HeadObject`: for a **multipart** object `HeadObject`
returns only the *part* checksum, so a `HeadObject`-based digest does not identify
the object. An earlier design specified `HeadObject` and would have shipped exactly
that bug; a later decision corrected it.

What is missing is the **guarantee**, and every gap is a named code path:

======================================= ==========================================
Gap                                     Consequence today
======================================= ==========================================
Cross-account connectors get no          The object is hashless forever, with no
compute queue                           record saying so
The enqueue is **best-effort**          A dropped enqueue is indistinguishable
                                        from an object that never needed one
A missing **AWS CRT** skips the digest   The worker reports success for work it
                                        did not do
An Asset Service **4xx is dropped**      The digest exists in a log line and
permanently                              nowhere else
An **unconfigured base URL** lets        Compute finishes, attaches nothing, and
compute finish without attaching         returns ``computed``
======================================= ==========================================

Every one of those ends with the same observable state — an asset with no hash —
and none of them says *which*. So this module's job is to make "hashless" a
**stated** state with a reason, rather than an absence:

* :class:`HashState` — where an asset is in acquisition, including the two terminal
  failures, so "we tried and cannot" is distinguishable from "we have not tried".
* :func:`terminal_reason_for` — which failures are permanent (retrying cannot help)
  and which are transient (retrying is the correct response).
* :func:`hashes_match` — an `(algorithm, value)` pair, never a bare value, because
  comparing across algorithms silently stops matching.
* :func:`adjudicate_late_claim` — what happens when **two hashless assets** later
  resolve to the same digest, which `hashclaim_pk` cannot decide today because
  neither claimed anything at registration.

Registration still copies only an optional checksum and is **never** on the
synchronous hashing path — already true in code, because the connector deliberately
registers hashless and re-registers later.

"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

__all__ = [
    "PERMANENT_REASONS",
    "TRANSIENT_REASONS",
    "ContentHash",
    "HashFailureReason",
    "HashState",
    "LateClaimOutcome",
    "adjudicate_late_claim",
    "hashes_match",
    "ingest_is_complete",
    "is_permanent",
    "terminal_reason_for",
]

#: The only algorithm the platform computes. Others are **accepted** when a caller
#: supplies one — a connector for a store that reports MD5 has a real digest and
#: refusing it would discard information — but never compared across algorithms.
NATIVE_ALGORITHM = "CRC64NVME"


class HashState(StrEnum):
    """Where an asset is in content-hash acquisition.

    Modelled explicitly because every failure path currently ends in the same
    *absence*: an asset with no hash. An absence cannot be alarmed on, cannot be
    retried deliberately, and cannot be told apart from an asset registered two
    seconds ago.
    """

    #: Supplied by the caller at registration, or read natively from the store.
    PRESENT = "present"
    #: No hash yet, and an async compute has been enqueued. **Ingest is not
    #: complete in this state**, which is the point: a consumer waiting for dedup
    #: can tell the difference between "in flight" and "will never arrive".
    PENDING = "pending"
    #: Terminal. Hashing was attempted and cannot succeed — see
    #: :class:`HashFailureReason`. Retrying will not help; something must change.
    UNAVAILABLE = "unavailable"
    #: Terminal. Hashing was never attempted and cannot be, because no compute path
    #: exists for this object (the cross-account case). Distinct from
    #: ``UNAVAILABLE`` because the fix is different: this needs infrastructure,
    #: that needs a code or configuration change.
    NOT_ATTEMPTABLE = "not_attemptable"


class HashFailureReason(StrEnum):
    """Why acquisition failed, named per the code path that produces it."""

    #: The AWS CRT is not present in the worker, so no digest can be computed.
    #: Permanent: a retry runs the same code.
    CRT_UNAVAILABLE = "crt_unavailable"
    #: The Asset Service base URL is unconfigured, so a computed digest has
    #: nowhere to be attached. Permanent **and** the most misleading of the five:
    #: the worker currently reports ``computed`` for it.
    CONSUMER_URL_UNCONFIGURED = "consumer_url_unconfigured"
    #: The Asset Service rejected the re-register with a 4xx. Permanent — the same
    #: body will be rejected again — and currently dropped with only a log line.
    ATTACH_REJECTED = "attach_rejected"
    #: The connector's bucket is in another account and no compute queue is
    #: provisioned for it. Permanent until infrastructure changes.
    CROSS_ACCOUNT_NO_QUEUE = "cross_account_no_queue"
    #: The enqueue itself failed. Transient: the object still needs a hash and a
    #: re-enqueue is exactly the right response.
    ENQUEUE_FAILED = "enqueue_failed"
    #: S3 was unreadable while streaming. Transient.
    SOURCE_UNREADABLE = "source_unreadable"


#: Failures where retrying cannot help. These must surface as a terminal state with
#: the reason recorded, not as a silent absence — otherwise the only way to notice
#: is for somebody to ask why dedup never matched.
PERMANENT_REASONS: frozenset[HashFailureReason] = frozenset(
    {
        HashFailureReason.CRT_UNAVAILABLE,
        HashFailureReason.CONSUMER_URL_UNCONFIGURED,
        HashFailureReason.ATTACH_REJECTED,
        HashFailureReason.CROSS_ACCOUNT_NO_QUEUE,
    }
)

#: Failures where retrying IS the correct response, so they must redrive rather
#: than be recorded as terminal. Recording one of these as terminal would abandon
#: an object that a retry would have hashed.
TRANSIENT_REASONS: frozenset[HashFailureReason] = frozenset(
    {
        HashFailureReason.ENQUEUE_FAILED,
        HashFailureReason.SOURCE_UNREADABLE,
    }
)


def is_permanent(reason: HashFailureReason) -> bool:
    """Whether ``reason`` means a retry cannot help.

    Every reason is in exactly one of the two sets, asserted by a test — an
    unclassified reason would default to whichever branch the caller wrote first,
    which is how a transient failure becomes a permanently abandoned object.
    """
    return reason in PERMANENT_REASONS


def terminal_reason_for(reason: HashFailureReason) -> HashState | None:
    """The terminal :class:`HashState` for ``reason``, or ``None`` if it is transient.

    ``CROSS_ACCOUNT_NO_QUEUE`` maps to ``NOT_ATTEMPTABLE`` rather than
    ``UNAVAILABLE`` because the remedy differs: nothing was attempted and nothing
    can be until a queue exists. Collapsing the two would mean an operator reading
    ``unavailable`` cannot tell whether to fix a worker or provision infrastructure.
    """
    if reason in TRANSIENT_REASONS:
        return None
    if reason is HashFailureReason.CROSS_ACCOUNT_NO_QUEUE:
        return HashState.NOT_ATTEMPTABLE
    return HashState.UNAVAILABLE


def ingest_is_complete(state: HashState) -> bool:
    """Whether ingest has reached a terminal point for hashing purposes.

    ``PENDING`` is **not** complete — that is the whole reason the state exists. The
    two terminal failures *are* complete: ingest is over and the asset has no hash,
    which is a finished (if unhappy) outcome rather than an ongoing one. A consumer
    waiting for a hash must stop waiting, and can only know to stop if the state
    says so.
    """
    return state is not HashState.PENDING


@dataclass(frozen=True)
class ContentHash:
    """A digest and the algorithm that produced it.

    Always a pair. A bare value is unusable: two stores reporting different
    algorithms produce different digests for identical bytes, so comparing values
    alone silently stops matching — dedup quietly stops deduplicating, which is
    invisible because the failure mode is "no match found".
    """

    algorithm: str
    value: str

    @property
    def is_native(self) -> bool:
        """Whether this is the algorithm the platform computes itself."""
        return self.algorithm.upper() == NATIVE_ALGORITHM


def hashes_match(left: ContentHash | None, right: ContentHash | None) -> bool:
    """Whether two hashes identify the same content.

    ``False`` when either is absent, and ``False`` across algorithms **even if the
    values are equal** — an equal value under two different algorithms is a
    coincidence, not a match, and treating it as one would merge unrelated assets.
    Comparison is case-insensitive on the algorithm only; digest values are compared
    exactly, because base64 is case-significant.
    """
    if left is None or right is None:
        return False
    if left.algorithm.upper() != right.algorithm.upper():
        return False
    return left.value == right.value


class LateClaimOutcome(StrEnum):
    """What to do when a digest arrives for an already-registered asset."""

    #: No prior claim on this digest: attach it and take the claim.
    ATTACH_AND_CLAIM = "attach_and_claim"
    #: This asset already holds the claim — a replayed compute. Attach idempotently.
    ALREADY_CLAIMED_BY_SELF = "already_claimed_by_self"
    #: Another asset holds the claim, so these two hashless registrations turn out
    #: to be the same content. Attach the digest and record the duplicate
    #: relationship; do NOT steal the claim.
    ATTACH_AND_LINK_DUPLICATE = "attach_and_link_duplicate"


def adjudicate_late_claim(
    *,
    claim_holder_asset_id: str | None,
    claiming_asset_id: str,
) -> LateClaimOutcome:
    """Decide what a late digest does when another asset may already hold its claim.

    This is the case `hashclaim_pk` **cannot** adjudicate today: two objects
    register hashless (no native checksum, compute queued), so neither claims
    anything at registration, and the claim is uncontested at the moment it would
    have mattered. Both mint. Later both computes finish with the *same* digest, and
    the second one arrives to find a claim it has no rule for.

    The decision is **attach and link, never steal and never refuse**:

    * **Never refuse.** The digest is a true fact about the object; dropping it
      would leave a permanently hashless asset whose content is known, and nothing
      would ever retry because the compute succeeded.
    * **Never steal.** The claim is the within-connector concurrent-duplicate guard.
      Moving it to the second asset would make the *first* asset unclaimed, so a
      third registration of the same content would mint again — the guard would
      have been weakened by the very event it exists to detect.
    * **Link.** Two assets with one digest is precisely the duplicate relationship
      the dedup path already models (``DUPLICATE_OF``, which stays
      ``single_instance``), so the outcome routes into existing machinery rather
      than inventing a state.
    """
    if claim_holder_asset_id is None:
        return LateClaimOutcome.ATTACH_AND_CLAIM
    if claim_holder_asset_id == claiming_asset_id:
        return LateClaimOutcome.ALREADY_CLAIMED_BY_SELF
    return LateClaimOutcome.ATTACH_AND_LINK_DUPLICATE
