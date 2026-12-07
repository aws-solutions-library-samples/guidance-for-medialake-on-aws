"""Config matrix for the identity feature blocks.

Three blocks — ``faces`` / ``shots`` / ``onnx`` — gating three independently
deployable things. What is tested here is the set of combinations, because the
value of a strict config model is precisely that an incoherent deployment fails at
SYNTH rather than at runtime:

- every documented combination validates,
- every forbidden combination fails, with the named reason,
- the shipped ``base-config.json`` is one of the valid ones,
- the code defaults are the opt-out posture, and
- the shipped environment configs that must NOT inherit it opt out explicitly.

"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from pydantic import ValidationError

from config.defaults import FACES_DEFAULTS, ONNX_DEFAULTS, SHOTS_DEFAULTS, get_code_defaults
from config.models.merged_models import FacesConfig, MergedConfig, OnnxConfig, ShotsConfig

REPO_ROOT = Path(__file__).resolve().parents[3]
BASE_CONFIG = REPO_ROOT / "base-config.json"
ENVIRONMENTS = REPO_ROOT / "config" / "environments"


def _faces(**overrides) -> dict:
    return {**FACES_DEFAULTS, **overrides}


# ---------------------------------------------------------------------------
# FacesConfig — the flag dependency matrix
# ---------------------------------------------------------------------------


#: The explicit opt-out, spelled once. With the gating flags inherited as `true` a
#: PARTIAL opt-out is refused at synth, so every test that wants a face-less
#: deployment states all three — as `prod` does.
OPTED_OUT = {
    "suggestion_enabled": False,
    "enrollment_enabled": False,
    "unattended_identities": False,
}


class TestFacesDefaults:
    def test_the_default_posture_is_opt_out(self):
        """The three consequential flags all default ON — the feature is opt-out.

        Reversed deliberately. Opt-in did not survive contact with the product: the
        shipped `person-identity-pipeline` template only deploys `face-resolve` when
        all three are on and its deploy validator rejects the pipeline otherwise, so
        the default configuration could not run the feature it shipped.

        The consequence is deliberate and worth reading twice: an environment that
        inherits these defaults STORES FACE VECTORS and lets a machine name people
        with no human review. `TestShippedEnvironmentConfigs` is what keeps the
        environments that must not do that from drifting into it.
        """
        faces = FacesConfig()
        assert faces.suggestion_enabled is True
        assert faces.enrollment_enabled is True
        assert faces.unattended_identities is True

    def test_the_feature_itself_and_the_harmless_flags_default_on(self):
        faces = FacesConfig()
        assert faces.enabled is True
        # auto_accept only decides whether a high-confidence match writes through
        # or becomes a pre-filled review; with suggestion off it decides nothing.
        assert faces.auto_accept_matches is True
        assert faces.celebrity_naming_enabled is True

    def test_run_artifact_retention_defaults_to_thirty_days(self):
        """The artifact prefix's own clock, not the bucket's 90-day
        lifecycle. The prefix holds face crops."""
        assert FacesConfig().run_artifact_ttl_days == 30

    @pytest.mark.parametrize("days", [0, -1, 366])
    def test_run_artifact_retention_is_bounded(self, days):
        """Zero would delete evidence the run still needs; unbounded would keep
        biometric derivatives forever, which is the outcome the clock exists to
        prevent."""
        with pytest.raises(ValidationError):
            FacesConfig(run_artifact_ttl_days=days)

    def test_defaults_dict_and_model_agree(self):
        """A drift between defaults.py and the model would mean base-config.json
        and a bare model instance describe different deployments."""
        assert FacesConfig(**FACES_DEFAULTS).model_dump() == FacesConfig().model_dump()
        assert ShotsConfig(**SHOTS_DEFAULTS).model_dump() == ShotsConfig().model_dump()
        assert OnnxConfig(**ONNX_DEFAULTS).model_dump() == OnnxConfig().model_dump()

    def test_unmodelled_keys_are_rejected(self):
        # extra="forbid" is what makes a typo'd flag a synth failure instead of a
        # setting that silently does nothing.
        with pytest.raises(ValidationError):
            FacesConfig(**_faces(unattended_enrollment=True))


class TestWithheldPostureIsNotTheDefault:
    """The two postures that must never share a definition again.

    `FacesConfig()` answers "what does a deployment get when its config says
    nothing?" — permissive, because the feature is opt-out. `FacesConfig.withheld()`
    answers "what does a stack get when a developer forgets to pass the config
    through?" — restrictive, because that is a bug and a bug must not grant biometric
    storage.

    They were the same object until the default flipped: both call sites read
    `props.faces or FacesConfig()`, so reversing the default reversed the failure mode
    of every missed wiring at the same time. These assertions are what make that
    coupling impossible to reintroduce silently.
    """

    def test_withheld_shuts_every_gate(self):
        withheld = FacesConfig.withheld()
        assert withheld.suggestion_enabled is False
        assert withheld.enrollment_enabled is False
        assert withheld.unattended_identities is False

    def test_withheld_keeps_the_feature_deployed(self):
        # `enabled=False` would additionally undeploy the face nodes — a louder change
        # than a fallback should make for a caller that merely forgot a prop.
        assert FacesConfig.withheld().enabled is True

    def test_withheld_is_the_opposite_of_the_default(self):
        default = FacesConfig()
        withheld = FacesConfig.withheld()
        for flag in ("suggestion_enabled", "enrollment_enabled", "unattended_identities"):
            assert getattr(default, flag) is True, flag
            assert getattr(withheld, flag) is False, flag

    def test_withheld_validates(self):
        # A restrictive posture still has to be a LEGAL one — an all-off block that
        # tripped the dependency rules would make the safe fallback unusable.
        FacesConfig(**FacesConfig.withheld().model_dump())


class TestValidFacesCombinations:
    """Every posture the design documents as legal."""

    @pytest.mark.parametrize(
        ("label", "overrides"),
        [
            # `enabled: False` alone is NOT legal any more — the dependents are
            # inherited true, and the validator repairs nothing. Turning the feature
            # off means turning off what it gates, which is the documented opt-out.
            ("feature absent", {"enabled": False, **OPTED_OUT}),
            (
                "feature absent, harmless flags irrelevant",
                {"enabled": False, "auto_accept_matches": False, **OPTED_OUT},
            ),
            ("fully opted out, feature still deployed", OPTED_OUT),
            ("everything on (the default)", {}),
            (
                "suggestion on, nothing stored",
                {
                    "suggestion_enabled": True,
                    "enrollment_enabled": False,
                    "unattended_identities": False,
                },
            ),
            (
                "fully review-gated with storage — the intended default-plus-one",
                {"suggestion_enabled": True, "enrollment_enabled": True},
            ),
            (
                "unattended, fully wired",
                {
                    "suggestion_enabled": True,
                    "enrollment_enabled": True,
                    "unattended_identities": True,
                },
            ),
            (
                "storage on, every match reviewed",
                {
                    "suggestion_enabled": True,
                    "enrollment_enabled": True,
                    "auto_accept_matches": False,
                },
            ),
            ("no public-figure naming", {"celebrity_naming_enabled": False}),
        ],
    )
    def test_combination_validates(self, label, overrides):
        FacesConfig(**_faces(**overrides))


class TestForbiddenFacesCombinations:
    def test_enrollment_without_suggestion_is_refused(self):
        """A stored vector is only useful to something that searches for it.

        Storing biometrics nothing reads carries the cost and the risk with none of
        the benefit — the one combination with a strictly negative return.
        """
        # Every flag stated, none inherited: a forbidden-combination test that leans
        # on defaults stops testing the combination the moment a default moves, which
        # is exactly what happened when the feature became opt-out.
        with pytest.raises(ValidationError) as exc:
            FacesConfig(
                **_faces(
                    suggestion_enabled=False,
                    enrollment_enabled=True,
                    unattended_identities=False,
                )
            )
        assert "suggestion_enabled" in str(exc.value)

    def test_unattended_without_enrollment_is_refused(self):
        """The pathological configuration.

        Match-before-mint is what stops one person becoming one identity per asset,
        and its only cross-asset lookup is a search against the tenant collection —
        which holds vectors only if enrollment stored them. Unattended naming
        against an empty collection matches nothing and mints fresh, at 15-40
        clusters per content hour.
        """
        with pytest.raises(ValidationError) as exc:
            FacesConfig(
                **_faces(
                    suggestion_enabled=True,
                    enrollment_enabled=False,
                    unattended_identities=True,
                )
            )
        message = str(exc.value)
        assert "enrollment_enabled" in message
        assert "unattended_identities" in message

    def test_unattended_with_neither_prerequisite_names_both(self):
        with pytest.raises(ValidationError) as exc:
            FacesConfig(
                **_faces(
                    suggestion_enabled=False,
                    enrollment_enabled=False,
                    unattended_identities=True,
                )
            )
        message = str(exc.value)
        assert "suggestion_enabled" in message
        assert "enrollment_enabled" in message

    @pytest.mark.parametrize(
        "flag", ["suggestion_enabled", "enrollment_enabled", "unattended_identities"]
    )
    def test_dependent_flags_require_the_feature_itself(self, flag):
        # A config that reads "suggestion on" while no face node is deployed is
        # worse than one that fails: it describes a deployment that does not exist.
        with pytest.raises(ValidationError) as exc:
            FacesConfig(**_faces(enabled=False, **{flag: True}))
        assert "faces.enabled" in str(exc.value)

    def test_the_feature_off_message_names_every_offending_flag_at_once(self):
        with pytest.raises(ValidationError) as exc:
            FacesConfig(
                **_faces(
                    enabled=False,
                    suggestion_enabled=True,
                    enrollment_enabled=True,
                    unattended_identities=True,
                )
            )
        message = str(exc.value)
        for flag in ("suggestion_enabled", "enrollment_enabled", "unattended_identities"):
            assert flag in message

    def test_auto_accept_is_not_forced_off_when_the_feature_is_off(self):
        """It decides nothing in that state, so forcing it would be a fake rule.

        Only the three flags that would describe a non-existent deployment are
        constrained; a stale `auto_accept_matches: true` on a disabled feature is
        inert, and refusing it would make an operator edit a line that changes
        nothing.
        """
        FacesConfig(**_faces(enabled=False, auto_accept_matches=True, **OPTED_OUT))
        FacesConfig(**_faces(enabled=False, celebrity_naming_enabled=True, **OPTED_OUT))


# ---------------------------------------------------------------------------
# OnnxConfig / ShotsConfig
# ---------------------------------------------------------------------------


class TestOnnxConfig:
    def test_it_is_a_flag_on_by_default(self):
        assert OnnxConfig().enabled is True

    def test_the_model_list_is_gone(self):
        """ONNX models are runtime models installed through the API."""
        with pytest.raises(ValidationError):
            OnnxConfig(models=["dinov2-vits14-reg-cls"])

    def test_unmodelled_keys_are_rejected(self):
        with pytest.raises(ValidationError):
            OnnxConfig(enabled=True, model=["x"])


class TestShotsRequiresOnnx:
    """A cross-BLOCK dependency, so it lives on MergedConfig.

    ``ShotsConfig`` alone cannot see the runtime, which is exactly why the check is
    where it is rather than duplicated into both models.
    """

    @staticmethod
    def _merged(**overrides) -> dict:
        base = get_code_defaults()
        base["deployment"]["environment"] = "dev"
        base["cognito"] = {
            "initial_user": {
                "first_name": "Test",
                "last_name": "User",
                "email": "test@example.com",
            }
        }
        base.update(overrides)
        return base

    def test_shots_on_with_onnx_on_is_valid(self):
        MergedConfig(**self._merged())

    def test_shots_on_with_onnx_off_fails_synth(self):
        with pytest.raises(ValidationError) as exc:
            MergedConfig(**self._merged(shots={"enabled": True}, onnx={"enabled": False}))
        message = str(exc.value)
        assert "shots.enabled requires onnx.enabled" in message
        # The remedy is named, both ways round — including that turning shots off is
        # cheap, because the face pipeline's built-in dHash fallback is the shipped
        # default anyway.
        assert "dHash" in message

    def test_shots_off_with_onnx_off_is_valid(self):
        MergedConfig(**self._merged(shots={"enabled": False}, onnx={"enabled": False}))

    def test_shots_off_with_onnx_on_is_valid(self):
        # ONNX is a platform capability with consumers beyond shots.
        MergedConfig(**self._merged(shots={"enabled": False}))


# ---------------------------------------------------------------------------
# MergedConfig wiring + the shipped base-config.json
# ---------------------------------------------------------------------------


class TestMergedConfigWiring:
    def test_the_blocks_are_optional_and_default_to_the_shipped_posture(self):
        base = TestShotsRequiresOnnx._merged()
        for key in ("faces", "shots", "onnx"):
            base.pop(key, None)
        config = MergedConfig(**base)
        assert config.faces.model_dump() == FacesConfig().model_dump()
        assert config.shots.model_dump() == ShotsConfig().model_dump()
        assert config.onnx.model_dump() == OnnxConfig().model_dump()

    def test_code_defaults_include_all_three_blocks(self):
        defaults = get_code_defaults()
        assert set(defaults) >= {"faces", "shots", "onnx"}

    def test_the_onnx_block_is_not_shared_between_calls(self):
        """A shared dict would let one environment's override mutate the defaults
        every later environment merges from."""
        first = get_code_defaults()
        first["onnx"]["enabled"] = False
        assert get_code_defaults()["onnx"]["enabled"] is True

    def test_face_defaults_dict_is_not_shared_between_calls(self):
        first = get_code_defaults()
        first["faces"]["enabled"] = False
        assert get_code_defaults()["faces"]["enabled"] is True


class TestPerEnvironmentOverride:
    """Layer 3 (``{env}/base-config/config.json``) overrides these like any other
    section — the merger is a generic deep-merge, so no per-block override model was
    needed and none was added.

    Worth pinning as a test rather than assuming: a *partial* faces block must merge
    onto the defaults rather than replace them. A replacing merge would silently
    reset the flags the environment did not mention, and the direction it resets
    them in (to the model defaults) is restrictive — so an environment that enabled
    enrollment and then overrode one unrelated flag would have storage turned off
    with no error anywhere.
    """

    @staticmethod
    def _merge(shared: dict, environment: dict) -> MergedConfig:
        from config.merger import ConfigMerger

        merged = ConfigMerger().merge_all(
            code_defaults=get_code_defaults(),
            shared_base=shared,
            environment_base=environment,
            pipelines={},
            agents={},
        )
        merged["deployment"]["environment"] = "dev"
        merged["cognito"] = {
            "initial_user": {
                "first_name": "Test",
                "last_name": "User",
                "email": "test@example.com",
            }
        }
        return MergedConfig(**merged)

    def test_a_partial_faces_override_merges_rather_than_replaces(self):
        config = self._merge({}, {"faces": {"auto_accept_matches": False}})
        assert config.faces.auto_accept_matches is False
        # Untouched by the override, so still the shipped values — which are now the
        # opt-out defaults, so this also pins that a partial override does not
        # silently reset the rest of the block.
        assert config.faces.enabled is True
        assert config.faces.celebrity_naming_enabled is True
        assert config.faces.unattended_identities is True

    def test_layers_compose_across_shared_base_and_environment(self):
        config = self._merge(
            {"faces": {"suggestion_enabled": True}},
            {"faces": {"enrollment_enabled": True}},
        )
        assert config.faces.suggestion_enabled is True
        assert config.faces.enrollment_enabled is True

    def test_an_environment_override_can_reach_a_forbidden_combination_and_fails(self):
        """The validator runs on the MERGED result, which is the only place the
        combination exists. An environment enabling unattended naming on top of a
        shared base that never enabled enrollment is exactly how this mistake gets
        made, and it has to fail there rather than at the layer that looked fine."""
        # The shared base opts storage out; the environment then asks for unattended
        # naming on top. Neither layer is wrong alone, and the merged result is.
        with pytest.raises(ValidationError, match="enrollment_enabled"):
            self._merge(
                {"faces": {"enrollment_enabled": False, "unattended_identities": False}},
                {"faces": {"unattended_identities": True}},
            )

    def test_an_environment_can_turn_the_onnx_features_off(self):
        config = self._merge({}, {"onnx": {"enabled": False}, "shots": {"enabled": False}})
        assert config.onnx.enabled is False


class TestShippedBaseConfig:
    """base-config.json is what every environment merges from, so it has to be
    one of the valid combinations — and it has to be the opt-out one."""

    @staticmethod
    def _blocks() -> dict:
        return json.loads(BASE_CONFIG.read_text())

    def test_all_three_blocks_are_present(self):
        blocks = self._blocks()
        assert {"faces", "shots", "onnx"} <= set(blocks)

    def test_the_shipped_faces_block_validates(self):
        FacesConfig(**self._blocks()["faces"])

    def test_the_shipped_blocks_are_opt_out(self):
        """The shipped base enables the whole face path.

        Inheriting it means storing face vectors and letting a machine name people
        unattended, so this assertion is half of a pair: it states what an
        environment gets by saying nothing, and
        `TestShippedEnvironmentConfigs::test_prod_is_opted_out` states that the
        environments which must not get it say something.
        """
        faces = FacesConfig(**self._blocks()["faces"])
        assert faces.suggestion_enabled is True
        assert faces.enrollment_enabled is True
        assert faces.unattended_identities is True

    def test_the_shipped_shots_and_onnx_blocks_are_consistent(self):
        blocks = self._blocks()
        shots = ShotsConfig(**blocks["shots"])
        onnx = OnnxConfig(**blocks["onnx"])
        assert not shots.enabled or onnx.enabled

    def test_the_shipped_blocks_match_the_code_defaults(self):
        """If they diverged, base-config.json would be a silent override of the
        defaults rather than a statement of them, and the two documents would
        describe different deployments while both looking authoritative."""
        blocks = self._blocks()
        assert FacesConfig(**blocks["faces"]).model_dump() == FacesConfig().model_dump()
        assert ShotsConfig(**blocks["shots"]).model_dump() == ShotsConfig().model_dump()
        assert OnnxConfig(**blocks["onnx"]).model_dump() == OnnxConfig().model_dump()


class TestShippedEnvironmentConfigs:
    """The other half of the opt-out default: who opts out, enforced.

    Face recognition is opt-out, so an environment that says nothing about `faces`
    stores face vectors and lets a machine name people with no human review. That is
    a reasonable default for a dev account and is not one somebody should be able to
    give production by deleting four lines, so the opt-out is asserted here rather
    than trusted to a comment.

    `prod` is the case that motivated this: it declared no `faces` block at all, so
    the moment the default flipped it would have inherited the whole path.

    **What this class can and cannot cover.** `.gitignore` excludes `config.json`, so
    an environment's config is tracked only when it is force-added — `dev`, `prod`
    and `euw` are. Those three are asserted here and a missing file FAILS rather than
    skips, because a guard that skips when its subject disappears is indistinguishable
    from one that passes. Any other environment is machine-local and invisible here:
    it inherits the permissive default with no guard in this repo, which is the
    residual risk of making the feature opt-out at all.
    """

    #: Environments whose config is tracked, and therefore whose posture this class
    #: can hold. Adding one here without `git add -f` of its config fails the test.
    TRACKED = ("dev", "prod", "euw")

    @staticmethod
    def _faces_block(environment: str) -> dict | None:
        path = ENVIRONMENTS / environment / "config.json"
        assert path.exists(), (
            f"{path} is missing: {environment}'s config is tracked (force-added past the "
            "config.json ignore rule) so its faces posture can be enforced here"
        )
        return json.loads(path.read_text()).get("faces")

    def test_every_tracked_environment_config_is_in_git(self):
        """The on-disk check above passes on a laptop that has the file and proves
        nothing about CI. Asking git is what makes the guard real."""
        import subprocess

        tracked = subprocess.run(
            ["git", "ls-files", "--error-unmatch"]
            + [str(ENVIRONMENTS / env / "config.json") for env in self.TRACKED],
            capture_output=True,
            text=True,
            check=False,
        )
        assert tracked.returncode == 0, tracked.stderr

    def test_prod_is_opted_out(self):
        """Production stores no biometrics unless somebody decides it should.

        All three flags, because a partial opt-out is refused at synth — an
        `enrollment_enabled: false` on its own leaves the inherited
        `unattended_identities: true` with no prerequisite.
        """
        faces = self._faces_block("prod")
        assert faces is not None, (
            "prod must state its faces posture explicitly: with the opt-out default, "
            "an absent block means storing face vectors in production"
        )
        config = FacesConfig(**{**FACES_DEFAULTS, **faces})
        assert config.suggestion_enabled is False
        assert config.enrollment_enabled is False
        assert config.unattended_identities is False

    def test_euw_keeps_naming_review_gated(self):
        """euw opted INTO storage and deliberately not into unattended naming.

        The flip would have handed it unattended naming for free, which is the one
        change that mints identities with no human in the loop. Storage stays on —
        that was already its decision.

        euw's config is force-tracked for exactly this assertion: while it was a
        machine-local file this test skipped in CI, so the one environment that had
        made a deliberate naming decision was the one the repo could not hold to it.
        """
        faces = self._faces_block("euw")
        assert faces is not None, "euw config present but declares no faces block"
        config = FacesConfig(**{**FACES_DEFAULTS, **faces})
        assert config.enrollment_enabled is True
        assert config.unattended_identities is False

    def test_every_shipped_environment_faces_block_validates(self):
        """A per-environment block is merged over the defaults, and the validator
        runs on the MERGED result — so an environment can only be checked this way,
        not by reading its four lines."""
        for path in sorted(ENVIRONMENTS.glob("*/config.json")):
            faces = json.loads(path.read_text()).get("faces")
            if faces is None:
                continue
            FacesConfig(**{**FACES_DEFAULTS, **faces})
