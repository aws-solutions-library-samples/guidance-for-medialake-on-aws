"""The tenant face switch, pure rules."""

from __future__ import annotations

import pytest
from domain.face_settings import (
    FACES_HOUR_ONLY,
    FACES_OFF,
    FACES_PERSISTENT,
    FaceSettingsError,
    effective_face_mode,
    mode_allows,
    needs_face_purge,
    validate_face_settings,
    validate_review_team_id,
)


class TestEffectiveMode:
    @pytest.mark.parametrize("stored", [FACES_OFF, FACES_HOUR_ONLY, FACES_PERSISTENT, None, "x"])
    def test_faces_disabled_is_always_off(self, stored):
        assert effective_face_mode(stored, faces_enabled=False, enrollment_enabled=True) == "off"

    def test_persistent_without_enrollment_narrows_to_hour_only(self):
        assert (
            effective_face_mode(FACES_PERSISTENT, faces_enabled=True, enrollment_enabled=False)
            == FACES_HOUR_ONLY
        )

    @pytest.mark.parametrize("stored", [FACES_HOUR_ONLY, FACES_PERSISTENT])
    def test_with_both_flags_the_stored_mode_applies(self, stored):
        assert effective_face_mode(stored, faces_enabled=True, enrollment_enabled=True) == stored

    @pytest.mark.parametrize("stored", [None, ""])
    def test_unset_is_persistent(self, stored):
        assert (
            effective_face_mode(stored, faces_enabled=True, enrollment_enabled=True)
            == FACES_PERSISTENT
        )

    def test_unset_still_follows_the_deployment_flags(self):
        assert effective_face_mode(None, faces_enabled=False, enrollment_enabled=True) == "off"
        assert (
            effective_face_mode(None, faces_enabled=True, enrollment_enabled=False)
            == FACES_HOUR_ONLY
        )

    def test_explicit_off_stays_off(self):
        assert effective_face_mode(FACES_OFF, faces_enabled=True, enrollment_enabled=True) == "off"

    def test_unknown_is_off(self):
        assert effective_face_mode("always", faces_enabled=True, enrollment_enabled=True) == "off"


class TestValidation:
    def test_unknown_mode_is_refused(self):
        with pytest.raises(FaceSettingsError) as exc:
            validate_face_settings("on", None, None, faces_enabled=True, enrollment_enabled=True)
        assert exc.value.field == "faces"

    def test_any_mode_above_off_needs_faces_enabled(self):
        with pytest.raises(FaceSettingsError) as exc:
            validate_face_settings(
                FACES_HOUR_ONLY, None, None, faces_enabled=False, enrollment_enabled=True
            )
        assert exc.value.code == "FACES_DISABLED"

    def test_persistent_needs_enrollment(self):
        with pytest.raises(FaceSettingsError) as exc:
            validate_face_settings(
                FACES_PERSISTENT, None, None, faces_enabled=True, enrollment_enabled=False
            )
        assert exc.value.code == "FACES_PERSISTENT_UNAVAILABLE"

    def test_off_is_always_allowed(self):
        assert validate_face_settings(
            FACES_OFF, None, None, faces_enabled=False, enrollment_enabled=False
        ) == ("off", None, None)

    @pytest.mark.parametrize("days", [0, 3651, True, "14", 1.5])
    def test_retention_bounds(self, days):
        with pytest.raises(FaceSettingsError):
            validate_face_settings(
                FACES_PERSISTENT, days, None, faces_enabled=True, enrollment_enabled=True
            )

    @pytest.mark.parametrize("days", [0, 366, False])
    def test_cluster_retention_bounds(self, days):
        with pytest.raises(FaceSettingsError):
            validate_face_settings(
                FACES_PERSISTENT, None, days, faces_enabled=True, enrollment_enabled=True
            )

    def test_valid_values_are_returned(self):
        assert validate_face_settings(
            FACES_PERSISTENT, 90, 30, faces_enabled=True, enrollment_enabled=True
        ) == ("persistent", 90, 30)

    @pytest.mark.parametrize("team", ["", "a" * 65, "team one", "t#1"])
    def test_review_team_id_format(self, team):
        with pytest.raises(FaceSettingsError):
            validate_review_team_id(team)

    def test_review_team_id_none_and_valid(self):
        assert validate_review_team_id(None) is None
        assert validate_review_team_id("team_ID-1") == "team_ID-1"


class TestModesAndPurge:
    def test_mode_order(self):
        assert mode_allows(FACES_PERSISTENT, FACES_HOUR_ONLY)
        assert mode_allows(FACES_HOUR_ONLY, FACES_HOUR_ONLY)
        assert not mode_allows(FACES_HOUR_ONLY, FACES_PERSISTENT)
        assert not mode_allows(FACES_OFF, FACES_HOUR_ONLY)
        assert not mode_allows("bogus", FACES_OFF)

    @pytest.mark.parametrize(
        ("previous", "requested", "purge"),
        [
            (FACES_PERSISTENT, FACES_OFF, True),
            (FACES_PERSISTENT, FACES_HOUR_ONLY, True),
            (FACES_PERSISTENT, FACES_PERSISTENT, False),
            (FACES_HOUR_ONLY, FACES_OFF, False),
            (None, FACES_PERSISTENT, False),
            (None, FACES_OFF, True),
        ],
    )
    def test_only_leaving_persistent_purges(self, previous, requested, purge):
        assert needs_face_purge(previous, requested) is purge
