"""The content-hash **guarantee**, not the acquisition mechanism.

The acquisition path already ships (`GetObjectAttributes` + an async CRC64NVME
worker) and this story does not rebuild it. What was missing is that **all five
failure paths end in the same observable state** — an asset with no hash — and none
of them says which. An absence cannot be alarmed on, cannot be deliberately
retried, and cannot be told apart from an asset registered two seconds ago.

So the tests below are about *statedness*: that hashless is a stated outcome with a
cause, that permanent and transient failures are separated (recording a transient
one as terminal abandons an object a retry would have hashed), that a hash is an
`(algorithm, value)` pair, and that two hashless assets later resolving to one
digest have a defined answer.
"""

from __future__ import annotations

import pytest
from domain.content_hash import (
    NATIVE_ALGORITHM,
    PERMANENT_REASONS,
    TRANSIENT_REASONS,
    ContentHash,
    HashFailureReason,
    HashState,
    LateClaimOutcome,
    adjudicate_late_claim,
    hashes_match,
    ingest_is_complete,
    is_permanent,
    terminal_reason_for,
)


class TestEveryFailureIsClassified:
    def test_every_reason_is_in_exactly_one_classification_set(self) -> None:
        """An unclassified reason defaults to whichever branch a caller wrote first.

        That is how a transient failure becomes a permanently abandoned object.
        """
        all_reasons = set(HashFailureReason)
        assert all_reasons == PERMANENT_REASONS | TRANSIENT_REASONS
        assert not (PERMANENT_REASONS & TRANSIENT_REASONS)

    @pytest.mark.parametrize("reason", sorted(PERMANENT_REASONS))
    def test_a_permanent_reason_yields_a_terminal_state(self, reason) -> None:
        assert is_permanent(reason) is True
        assert terminal_reason_for(reason) is not None

    @pytest.mark.parametrize("reason", sorted(TRANSIENT_REASONS))
    def test_a_transient_reason_yields_no_terminal_state(self, reason) -> None:
        """It must redrive. Marking it terminal abandons a retriable object."""
        assert is_permanent(reason) is False
        assert terminal_reason_for(reason) is None

    def test_the_cross_account_case_is_not_attemptable_rather_than_unavailable(self) -> None:
        """The remedy differs: one needs infrastructure, the other needs a code fix.

        Collapsing them would leave an operator reading `unavailable` unable to tell
        whether to fix a worker or provision a queue.
        """
        assert (
            terminal_reason_for(HashFailureReason.CROSS_ACCOUNT_NO_QUEUE)
            is HashState.NOT_ATTEMPTABLE
        )
        assert terminal_reason_for(HashFailureReason.CRT_UNAVAILABLE) is HashState.UNAVAILABLE

    def test_the_five_named_gaps_all_have_a_reason(self) -> None:
        """One per code path named in the story, so none is left as a bare absence."""
        for reason in (
            HashFailureReason.CROSS_ACCOUNT_NO_QUEUE,
            HashFailureReason.ENQUEUE_FAILED,
            HashFailureReason.CRT_UNAVAILABLE,
            HashFailureReason.ATTACH_REJECTED,
            HashFailureReason.CONSUMER_URL_UNCONFIGURED,
        ):
            assert reason in HashFailureReason


class TestTerminalIngestStates:
    def test_pending_is_not_complete(self) -> None:
        """The whole point: "in flight" must be distinguishable from "never arriving"."""
        assert ingest_is_complete(HashState.PENDING) is False

    @pytest.mark.parametrize(
        "state", [HashState.PRESENT, HashState.UNAVAILABLE, HashState.NOT_ATTEMPTABLE]
    )
    def test_every_other_state_is_complete(self, state) -> None:
        """A consumer waiting for a hash must be able to learn to stop waiting."""
        assert ingest_is_complete(state) is True

    def test_the_two_terminal_failures_are_distinct_states(self) -> None:
        assert HashState.UNAVAILABLE != HashState.NOT_ATTEMPTABLE


class TestAlgorithmFencing:
    def test_matching_requires_the_same_algorithm(self) -> None:
        """Equal values under two algorithms is a coincidence, not a match."""
        crc = ContentHash(algorithm="CRC64NVME", value="Y3JjNjQ=")
        md5 = ContentHash(algorithm="MD5", value="Y3JjNjQ=")
        assert hashes_match(crc, md5) is False

    def test_the_same_algorithm_and_value_match(self) -> None:
        one = ContentHash(algorithm="CRC64NVME", value="Y3JjNjQ=")
        two = ContentHash(algorithm="CRC64NVME", value="Y3JjNjQ=")
        assert hashes_match(one, two) is True

    def test_the_algorithm_comparison_is_case_insensitive(self) -> None:
        """Connectors report `crc64nvme` and `CRC64NVME`; both name one algorithm."""
        assert hashes_match(
            ContentHash(algorithm="crc64nvme", value="abc"),
            ContentHash(algorithm="CRC64NVME", value="abc"),
        )

    def test_the_digest_comparison_is_case_SENSITIVE(self) -> None:
        """base64 is case-significant, so folding case would merge distinct digests."""
        assert not hashes_match(
            ContentHash(algorithm="CRC64NVME", value="abc"),
            ContentHash(algorithm="CRC64NVME", value="ABC"),
        )

    def test_an_absent_hash_never_matches(self) -> None:
        present = ContentHash(algorithm="CRC64NVME", value="abc")
        assert hashes_match(None, present) is False
        assert hashes_match(present, None) is False
        assert hashes_match(None, None) is False

    def test_a_non_native_algorithm_is_accepted_but_flagged(self) -> None:
        """A store reporting MD5 has a real digest; refusing it discards information."""
        assert ContentHash(algorithm="MD5", value="x").is_native is False
        assert ContentHash(algorithm=NATIVE_ALGORITHM, value="x").is_native is True


class TestTwoHashlessAssetsResolvingToOneDigest:
    """The case `hashclaim_pk` cannot adjudicate today.

    Both objects register hashless, so neither claims anything at the moment the
    claim would have mattered, and both mint. Later both computes finish with the
    same digest and the second arrives to find a claim it has no rule for.
    """

    def test_an_uncontested_digest_attaches_and_claims(self) -> None:
        assert (
            adjudicate_late_claim(claim_holder_asset_id=None, claiming_asset_id="a-1")
            is LateClaimOutcome.ATTACH_AND_CLAIM
        )

    def test_a_replayed_compute_is_idempotent(self) -> None:
        """The worker is at-least-once; a replay must not become a duplicate link."""
        assert (
            adjudicate_late_claim(claim_holder_asset_id="a-1", claiming_asset_id="a-1")
            is LateClaimOutcome.ALREADY_CLAIMED_BY_SELF
        )

    def test_a_contested_digest_attaches_and_links_rather_than_refusing(self) -> None:
        """Refusing would leave a permanently hashless asset whose content is known.

        Nothing would ever retry, because the compute succeeded.
        """
        assert (
            adjudicate_late_claim(claim_holder_asset_id="a-1", claiming_asset_id="a-2")
            is LateClaimOutcome.ATTACH_AND_LINK_DUPLICATE
        )

    def test_the_claim_is_never_stolen(self) -> None:
        """Stealing would leave the FIRST asset unclaimed.

        A third registration of the same content would then mint again — the guard
        weakened by the very event it exists to detect. Asserted as the absence of a
        steal outcome, because an enum member is what would make it possible.
        """
        assert not any("steal" in outcome.value for outcome in LateClaimOutcome)
        assert not any("reassign" in outcome.value for outcome in LateClaimOutcome)

    def test_every_outcome_attaches_the_digest(self) -> None:
        """No outcome drops a true fact about the object."""
        for outcome in LateClaimOutcome:
            assert outcome.value.startswith(("attach", "already_claimed"))


class TestRegistrationStaysOffTheSynchronousPath:
    def test_this_module_has_no_hashing_function(self) -> None:
        """The guarantee is a state machine, not a second acquisition path.

        A `compute_hash` here would be a synchronous multi-GB read one import away
        from the registration route, which is the thing the design was careful to avoid.
        """
        import domain.content_hash as module

        for banned in ("compute_hash", "compute", "stream", "read_object", "hash_object"):
            assert banned not in module.__all__
