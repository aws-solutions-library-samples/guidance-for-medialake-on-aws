"""Deploy-time identity gates — pure domain.

A pipeline may only select a review mode the deployment permits. The reason these
run at DEPLOY and not at execution is the headline of the module and of this file:
at execution time the refusal arrives after somebody has already been named.

"""

import pytest
from domain.identity_gates import (
    IDENTITY_AUTO_ACCEPT_CEILING,
    IDENTITY_AUTO_ACCEPT_FLOOR,
    REVIEW_MODE_CONFIDENCE,
    REVIEW_MODE_OFF,
    REVIEW_MODE_REQUIRED,
    REVIEW_MODES,
    IdentityGateViolation,
    review_mode_requires_unattended,
    validate_identity_gates,
)


class TestVocabulary:
    def test_exactly_three_review_modes(self):
        assert {REVIEW_MODE_REQUIRED, REVIEW_MODE_CONFIDENCE, REVIEW_MODE_OFF} == REVIEW_MODES

    def test_required_is_the_only_attended_mode(self):
        assert review_mode_requires_unattended(REVIEW_MODE_REQUIRED) is False
        assert review_mode_requires_unattended(REVIEW_MODE_CONFIDENCE) is True
        assert review_mode_requires_unattended(REVIEW_MODE_OFF) is True

    def test_the_auto_accept_floor_is_95_not_a_0_to_1_confidence(self):
        # Rekognition similarity is 0-100. A 0..1 floor here would accept 0.99,
        # which as a similarity is "1% alike".
        assert IDENTITY_AUTO_ACCEPT_FLOOR == 95.0
        assert IDENTITY_AUTO_ACCEPT_CEILING == 100.0


class TestNoIdentitySettings:
    """Most pipelines make no identity claims, and this is not a check they have to
    satisfy — it is a check on pipelines that claim to name people."""

    @pytest.mark.parametrize("settings", [None, {}])
    def test_absent_settings_pass_in_a_review_gated_deployment(self, settings):
        validate_identity_gates(settings, unattended_identities_permitted=False)

    def test_a_block_with_neither_key_passes(self):
        validate_identity_gates({"something_else": 1}, unattended_identities_permitted=False)


class TestReviewModeGate:
    def test_required_is_permitted_in_a_review_gated_deployment(self):
        validate_identity_gates(
            {"review_mode": REVIEW_MODE_REQUIRED}, unattended_identities_permitted=False
        )

    @pytest.mark.parametrize("mode", [REVIEW_MODE_CONFIDENCE, REVIEW_MODE_OFF])
    def test_unattended_modes_are_refused_in_a_review_gated_deployment(self, mode):
        with pytest.raises(IdentityGateViolation) as exc:
            validate_identity_gates({"review_mode": mode}, unattended_identities_permitted=False)
        assert exc.value.code == "PIPE_IDENTITY_UNATTENDED_FORBIDDEN"
        assert exc.value.setting == "review_mode"
        # The message names the remedy in BOTH directions, including that enabling
        # the flag also requires the two prerequisites — otherwise an operator
        # flips one flag, hits the config validator, and has to guess again.
        assert "faces.unattended_identities" in exc.value.message
        assert "faces.enrollment_enabled" in exc.value.message

    @pytest.mark.parametrize(
        "mode", [REVIEW_MODE_CONFIDENCE, REVIEW_MODE_OFF, REVIEW_MODE_REQUIRED]
    )
    def test_every_mode_is_permitted_when_the_deployment_allows_unattended(self, mode):
        validate_identity_gates({"review_mode": mode}, unattended_identities_permitted=True)

    @pytest.mark.parametrize("bad", ["Required", "none", "manual", "", "off ", "REQUIRED"])
    def test_an_unrecognized_mode_is_refused_rather_than_defaulted(self, bad):
        # The plausible default is the permissive one, so a typo must fail rather
        # than silently select it. Note that whitespace IS stripped ("off " is a
        # valid `off`) but case is NOT folded — the vocabulary is lower-case and a
        # capitalized value is a hand-edit worth surfacing.
        if bad.strip() in REVIEW_MODES:
            validate_identity_gates({"review_mode": bad}, unattended_identities_permitted=True)
            return
        with pytest.raises(IdentityGateViolation) as exc:
            validate_identity_gates({"review_mode": bad}, unattended_identities_permitted=True)
        assert exc.value.code == "PIPE_IDENTITY_REVIEW_MODE_INVALID"

    def test_an_invalid_mode_is_refused_before_the_deployment_gate(self):
        """Order matters for the message: telling an operator that 'manual' needs
        `unattended_identities` would send them to the wrong file."""
        with pytest.raises(IdentityGateViolation) as exc:
            validate_identity_gates(
                {"review_mode": "manual"}, unattended_identities_permitted=False
            )
        assert exc.value.code == "PIPE_IDENTITY_REVIEW_MODE_INVALID"

    def test_camel_case_keys_are_accepted(self):
        # Template variable sets are authored in either convention.
        with pytest.raises(IdentityGateViolation):
            validate_identity_gates(
                {"reviewMode": REVIEW_MODE_OFF}, unattended_identities_permitted=False
            )

    def test_snake_case_wins_when_both_are_present(self):
        validate_identity_gates(
            {"review_mode": REVIEW_MODE_REQUIRED, "reviewMode": REVIEW_MODE_OFF},
            unattended_identities_permitted=False,
        )


class TestAutoAcceptFloor:
    @pytest.mark.parametrize("value", [95.0, 97.5, 99.0, 100.0, 95, 100])
    def test_values_in_range_are_accepted(self, value):
        validate_identity_gates(
            {"identity_auto_accept": value}, unattended_identities_permitted=True
        )

    @pytest.mark.parametrize("value", [94.9, 85.0, 0.99, 0, -1])
    def test_below_the_floor_is_refused(self, value):
        # Lowering the accept band converts "a reviewer looks at it" into "the
        # machine decided", per match and silently. That is why the floor exists
        # and why it is not adjustable downward.
        with pytest.raises(IdentityGateViolation) as exc:
            validate_identity_gates(
                {"identity_auto_accept": value}, unattended_identities_permitted=True
            )
        assert exc.value.code == "PIPE_IDENTITY_AUTO_ACCEPT_INVALID"
        assert exc.value.setting == "identity_auto_accept"

    @pytest.mark.parametrize("value", [100.1, 101, 1000])
    def test_above_100_is_refused(self, value):
        # Not a stricter policy: a value no match can reach, which would disable
        # auto-acceptance while reading as though it were configured.
        with pytest.raises(IdentityGateViolation):
            validate_identity_gates(
                {"identity_auto_accept": value}, unattended_identities_permitted=True
            )

    @pytest.mark.parametrize("value", ["high", None_ := object(), [99]])
    def test_a_non_numeric_threshold_is_refused(self, value):
        with pytest.raises(IdentityGateViolation) as exc:
            validate_identity_gates(
                {"identity_auto_accept": value}, unattended_identities_permitted=True
            )
        assert exc.value.code == "PIPE_IDENTITY_AUTO_ACCEPT_INVALID"

    def test_a_numeric_string_is_accepted(self):
        # Template variables arrive as strings often enough that refusing "99.0"
        # would be a papercut with no safety benefit — the value is still bounded.
        validate_identity_gates(
            {"identity_auto_accept": "99.0"}, unattended_identities_permitted=True
        )

    def test_the_floor_applies_even_in_a_review_gated_deployment(self):
        """`review_mode: required` means nothing auto-accepts, so the threshold is
        inert — but a pipeline carrying an out-of-range value would start
        auto-accepting the moment somebody widened the deployment flag, and the
        change that broke it would look unrelated."""
        with pytest.raises(IdentityGateViolation):
            validate_identity_gates(
                {"review_mode": REVIEW_MODE_REQUIRED, "identity_auto_accept": 50.0},
                unattended_identities_permitted=False,
            )

    def test_camel_case_threshold_key_is_accepted(self):
        with pytest.raises(IdentityGateViolation):
            validate_identity_gates(
                {"identityAutoAccept": 10.0}, unattended_identities_permitted=True
            )
