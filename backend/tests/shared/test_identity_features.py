"""The runtime reader for identity feature flags.

Two properties carry the safety of the whole mechanism, and both are the kind that
a reasonable-looking refactor breaks silently:

1. **Absent reads as false.** Every flag gates either biometric storage or
   unattended naming, so a Lambda that missed the wiring must fall to the
   restrictive answer.
2. **Only the literal ``"true"`` is true.** A narrow vocabulary means a typo reads
   as off — again the safe direction.

"""

import pytest

from shared_utilities.identity_features import (
    ENV_FACES_AUTO_ACCEPT_MATCHES,
    ENV_FACES_CELEBRITY_NAMING_ENABLED,
    ENV_FACES_ENABLED,
    ENV_FACES_ENROLLMENT_ENABLED,
    ENV_FACES_SUGGESTION_ENABLED,
    ENV_FACES_UNATTENDED_IDENTITIES,
    ENV_ONNX_ENABLED,
    ENV_SHOTS_ENABLED,
    ENV_VOICES_ENROLLMENT_ENABLED,
    IDENTITY_FEATURE_ENV_VARS,
    feature_enabled,
    is_enabled,
)

ALL_FLAGS = (
    ENV_FACES_ENABLED,
    ENV_FACES_SUGGESTION_ENABLED,
    ENV_FACES_AUTO_ACCEPT_MATCHES,
    ENV_FACES_ENROLLMENT_ENABLED,
    ENV_FACES_UNATTENDED_IDENTITIES,
    ENV_FACES_CELEBRITY_NAMING_ENABLED,
    ENV_VOICES_ENROLLMENT_ENABLED,
    ENV_SHOTS_ENABLED,
    ENV_ONNX_ENABLED,
)


class TestIsEnabled:
    @pytest.mark.parametrize("raw", ["true", "TRUE", "True", " true ", "\ttrue\n"])
    def test_case_and_whitespace_are_tolerated(self, raw):
        # Those are transport accidents (a YAML quirk, a trailing newline), not
        # typos, so tolerating them costs nothing.
        assert is_enabled(raw) is True

    @pytest.mark.parametrize("raw", ["false", "False", "0", "1", "yes", "on", "y", "enabled", ""])
    def test_nothing_else_counts_as_true(self, raw):
        # "1"/"yes"/"on" being refused is intended, not an oversight: the writer
        # side emits exactly "true"/"false", so anything else is a hand-edit.
        assert is_enabled(raw) is False

    def test_none_is_false(self):
        assert is_enabled(None) is False


class TestFeatureEnabled:
    @pytest.mark.parametrize("flag", ALL_FLAGS)
    def test_an_unset_flag_is_false(self, flag, monkeypatch):
        monkeypatch.delenv(flag, raising=False)
        assert feature_enabled(flag) is False

    @pytest.mark.parametrize("flag", ALL_FLAGS)
    def test_a_set_flag_is_read(self, flag, monkeypatch):
        monkeypatch.setenv(flag, "true")
        assert feature_enabled(flag) is True
        monkeypatch.setenv(flag, "false")
        assert feature_enabled(flag) is False

    def test_the_default_applies_only_when_unset_not_when_empty(self, monkeypatch):
        """An explicitly empty value is a decision the deployment made — treating it
        as "unset" would let ``FACES_ENROLLMENT_ENABLED=""`` inherit a permissive
        default from a caller that passed one."""
        monkeypatch.setenv(ENV_FACES_ENABLED, "")
        assert feature_enabled(ENV_FACES_ENABLED, default=True) is False
        monkeypatch.delenv(ENV_FACES_ENABLED, raising=False)
        assert feature_enabled(ENV_FACES_ENABLED, default=True) is True

    def test_str_bool_does_not_read_as_true(self, monkeypatch):
        """The failure this guards.

        ``str(True)`` is ``"True"`` — which DOES read as true here because case is
        folded, so the risk is the reverse: a reader that compared without folding
        would see every enabled flag as disabled. Asserting it explicitly pins the
        contract the CDK-side writer relies on.
        """
        monkeypatch.setenv(ENV_FACES_ENABLED, str(True))
        assert feature_enabled(ENV_FACES_ENABLED) is True
        monkeypatch.setenv(ENV_FACES_ENABLED, str(False))
        assert feature_enabled(ENV_FACES_ENABLED) is False


class TestFlagInventory:
    def test_the_exported_tuple_is_the_complete_set(self):
        # Exported so a parity test can compare against the CDK-side writer on the
        # whole set rather than on a sample.
        assert set(IDENTITY_FEATURE_ENV_VARS) == set(ALL_FLAGS)
        assert len(IDENTITY_FEATURE_ENV_VARS) == len(set(IDENTITY_FEATURE_ENV_VARS))

    def test_every_name_is_screaming_snake_case(self):
        for flag in IDENTITY_FEATURE_ENV_VARS:
            assert flag == flag.upper()
            assert " " not in flag

    def test_the_reader_is_re_exported_from_the_package_root(self):
        # Handlers import from `shared_utilities` directly; a name missing from the
        # package __init__ would only fail at deploy.
        import shared_utilities

        assert shared_utilities.feature_enabled is feature_enabled
        for flag in IDENTITY_FEATURE_ENV_VARS:
            assert flag in shared_utilities.IDENTITY_FEATURE_ENV_VARS


# ---------------------------------------------------------------------------
# Rekognition action sets + the face-node gate
# ---------------------------------------------------------------------------


class TestRekognitionActionSets:
    """These live in the shared layer because they are declared twice for real
    reasons — the inline grant on each per-pipeline role (runtime IAM) and the
    permissions-boundary ceiling (synth-time CDK) — and a drift between them
    silently caps the grant, with an AccessDenied that points at neither file."""

    def test_the_union_is_exactly_the_three_groups(self):
        from shared_utilities.identity_features import (
            REKOGNITION_DETECTION_ACTIONS,
            REKOGNITION_PIPELINE_ACTIONS,
            REKOGNITION_TENANT_COLLECTION_READ_ACTIONS,
            REKOGNITION_TRANSIENT_COLLECTION_ACTIONS,
        )

        assert (
            set(
                REKOGNITION_DETECTION_ACTIONS
                + REKOGNITION_TRANSIENT_COLLECTION_ACTIONS
                + REKOGNITION_TENANT_COLLECTION_READ_ACTIONS
            )
            == REKOGNITION_PIPELINE_ACTIONS
        )

    def test_index_faces_is_only_in_the_transient_group(self):
        """The one IAM boundary that is real today. IndexFaces on a tenant
        collection would make persistent biometric writes reachable from a
        pipeline role, bypassing the face-attach route entirely."""
        from shared_utilities.identity_features import (
            REKOGNITION_DETECTION_ACTIONS,
            REKOGNITION_TENANT_COLLECTION_READ_ACTIONS,
            REKOGNITION_TRANSIENT_COLLECTION_ACTIONS,
        )

        assert "rekognition:IndexFaces" in REKOGNITION_TRANSIENT_COLLECTION_ACTIONS
        assert "rekognition:IndexFaces" not in REKOGNITION_TENANT_COLLECTION_READ_ACTIONS
        assert "rekognition:IndexFaces" not in REKOGNITION_DETECTION_ACTIONS

    def test_no_group_grants_delete_faces(self):
        """Erasure belongs to the erasure worker's own CDK-defined role."""
        from shared_utilities.identity_features import REKOGNITION_PIPELINE_ACTIONS

        assert "rekognition:DeleteFaces" not in REKOGNITION_PIPELINE_ACTIONS

    def test_the_transient_group_can_search_by_image(self):
        """`face-cluster` clusters by indexing each single-face crop into the transient
        collection and then searching THAT collection with an IMAGE — `_search` calls
        `search_faces_by_image`, never a face id.

        The action was granted only on the tenant pattern (`-t-*`), so a real run died
        with `AccessDeniedException ... SearchFacesByImage on resource:
        collection/{prefix}-{env}-transient-…` after face detection had already
        completed. Nothing static caught it: `SearchFacesByImage` was present in the
        union, so the permissions boundary allowed it, and only the inline statement's
        resource scope was wrong.
        """
        from shared_utilities.identity_features import (
            REKOGNITION_TRANSIENT_COLLECTION_ACTIONS,
        )

        assert "rekognition:SearchFacesByImage" in REKOGNITION_TRANSIENT_COLLECTION_ACTIONS

    def test_every_search_action_the_face_nodes_call_is_granted_somewhere(self):
        """Guards the class of defect rather than the instance: an action a node calls
        but no group grants is an AccessDenied that only a live run finds."""
        from shared_utilities.identity_features import REKOGNITION_PIPELINE_ACTIONS

        for action in ("rekognition:SearchFacesByImage", "rekognition:IndexFaces"):
            assert action in REKOGNITION_PIPELINE_ACTIONS

    def test_adding_the_image_search_did_not_widen_the_boundary(self):
        """It was already in the union via the tenant read set, so the permissions
        boundary is unchanged — and the isolation that matters still holds: a pipeline
        role writes faces only to the transient namespace."""
        from shared_utilities.identity_features import (
            REKOGNITION_TENANT_COLLECTION_READ_ACTIONS,
            REKOGNITION_TRANSIENT_COLLECTION_ACTIONS,
        )

        assert "rekognition:SearchFacesByImage" in REKOGNITION_TENANT_COLLECTION_READ_ACTIONS
        assert "rekognition:IndexFaces" in REKOGNITION_TRANSIENT_COLLECTION_ACTIONS
        assert "rekognition:IndexFaces" not in REKOGNITION_TENANT_COLLECTION_READ_ACTIONS

    def test_the_detection_group_holds_only_collectionless_apis(self):
        """It is the only group scoped to ``*`` — because these APIs take an image
        and no collection — so anything else landing here would become unscoped."""
        from shared_utilities.identity_features import REKOGNITION_DETECTION_ACTIONS

        assert set(REKOGNITION_DETECTION_ACTIONS) == {
            "rekognition:DetectFaces",
            "rekognition:DetectLabels",
            "rekognition:RecognizeCelebrities",
        }

    def test_tenant_collection_group_is_read_only(self):
        from shared_utilities.identity_features import (
            REKOGNITION_TENANT_COLLECTION_READ_ACTIONS,
        )

        for action in REKOGNITION_TENANT_COLLECTION_READ_ACTIONS:
            assert action.split(":")[1].startswith(("Search", "Describe", "List", "Get")), action


class TestPipelineNeedsRekognition:
    @pytest.mark.parametrize(
        "node_type",
        ["face-plan", "face-detect", "face-cluster", "face-name", "face-suggest", "face-resolve"],
    )
    def test_every_face_node_qualifies(self, node_type):
        from shared_utilities.identity_features import pipeline_needs_rekognition

        assert pipeline_needs_rekognition({node_type, "s3-copy"}) is True

    @pytest.mark.parametrize("node_type", ["faceless", "facet-extract", "interface-agent", "face"])
    def test_the_hyphen_is_part_of_the_marker(self, node_type):
        # "faceless" would qualify under a bare "face" prefix check.
        from shared_utilities.identity_features import pipeline_needs_rekognition

        assert pipeline_needs_rekognition({node_type}) is False

    @pytest.mark.parametrize("node_types", [None, set(), [], {}])
    def test_unknown_or_empty_withholds(self, node_types):
        """A caller that cannot name the pipeline's nodes has not established that
        it needs face APIs. Granting on "unknown" would make the gate decorative."""
        from shared_utilities.identity_features import pipeline_needs_rekognition

        assert pipeline_needs_rekognition(node_types) is False

    def test_accepts_any_iterable_of_names(self):
        from shared_utilities.identity_features import pipeline_needs_rekognition

        assert pipeline_needs_rekognition(["s3-copy", "face-suggest"]) is True
        assert pipeline_needs_rekognition(("s3-copy",)) is False
