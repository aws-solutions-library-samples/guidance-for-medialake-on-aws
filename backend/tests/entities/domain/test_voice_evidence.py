"""Stored voiceprints as person evidence — the pure rules."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from domain.evidence import EvidencePointerError, canonical_evidence_key, validate_pointer
from domain.voice_evidence import (
    VOICEPRINT_CAP,
    VoiceSettingsError,
    effective_mode,
    expired_rows,
    needs_purge,
    over_cap_rows,
    validate_settings,
)


def _row(n: int, *, status: str = "active", attached_at: str | None = None) -> dict:
    return {
        "modality": "voice",
        "status": status,
        "evidence_key": f"vec-s3-0010/hour-1%23seg:H2:{n}",
        "attached_at": attached_at or f"2026-11-{(n % 28) + 1:02d}T00:00:00+00:00",
    }


class TestTheSwitch:
    def test_persistent_needs_voice_enrollment(self):
        with pytest.raises(VoiceSettingsError, match="EVIDENCE_VOICE_GATED"):
            validate_settings("persistent", None, enrollment_enabled=False)
        assert validate_settings("persistent", 30, enrollment_enabled=True) == ("persistent", 30)

    @pytest.mark.parametrize("value", ["on", "", "Persistent"])
    def test_only_the_three_modes_are_accepted(self, value):
        with pytest.raises(VoiceSettingsError):
            validate_settings(value, None, enrollment_enabled=True)

    @pytest.mark.parametrize("days", [0, -1, 3651, True, 1.5])
    def test_retention_is_a_bounded_whole_number(self, days):
        with pytest.raises(VoiceSettingsError):
            validate_settings("off", days, enrollment_enabled=True)

    def test_the_flag_narrows_the_effective_mode(self):
        assert effective_mode("persistent", enrollment_enabled=False) == "hour_only"
        assert effective_mode("persistent", enrollment_enabled=True) == "persistent"
        assert effective_mode(None, enrollment_enabled=True) == "off"
        assert effective_mode("garbage", enrollment_enabled=True) == "off"

    def test_leaving_persistent_purges(self):
        assert needs_purge("persistent", "off") is True
        assert needs_purge("persistent", "hour_only") is True
        assert needs_purge("persistent", "persistent") is False
        assert needs_purge("hour_only", "off") is False
        assert needs_purge(None, "off") is False


class TestTheCap:
    def test_the_oldest_beyond_the_cap_are_selected(self):
        rows = [_row(n) for n in range(VOICEPRINT_CAP + 2)]
        over = over_cap_rows(rows)
        assert len(over) == 2
        assert over == sorted(rows, key=lambda r: r["attached_at"])[:2]

    def test_deactivated_rows_do_not_count(self):
        rows = [_row(n) for n in range(VOICEPRINT_CAP)] + [_row(99, status="deactivated")]
        assert over_cap_rows(rows) == []


class TestRetention:
    def test_rows_older_than_the_retention_expire(self):
        now = datetime(2026, 11, 30, tzinfo=UTC)
        old = _row(1, attached_at="2026-10-01T00:00:00+00:00")
        fresh = _row(2, attached_at="2026-11-29T00:00:00+00:00")
        undated = _row(3, attached_at="not a date")
        assert expired_rows([old, fresh, undated], retention_days=30, now=now) == [old]


class TestOpaqueVectorKeys:
    """A voiceprint key is ``{hour}#seg:{H}:{n}``; its ``#`` must be storable."""

    def test_a_vector_key_may_carry_a_hash_and_the_canonical_key_escapes_it(self):
        pointer = {"vector_index_id": "vec-s3-0010", "vector_key": "hour-1#seg:H2:0"}
        assert validate_pointer("voice", pointer)["vector_key"] == "hour-1#seg:H2:0"
        assert canonical_evidence_key("voice", pointer) == "vec-s3-0010/hour-1%23seg:H2:0"
        assert "#" not in canonical_evidence_key("voice", pointer)

    def test_a_percent_is_escaped_too_so_two_keys_never_collide(self):
        a = {"vector_index_id": "vec-s3-0010", "vector_key": "h%23x"}
        b = {"vector_index_id": "vec-s3-0010", "vector_key": "h#x"}
        assert canonical_evidence_key("voice", a) != canonical_evidence_key("voice", b)

    def test_the_index_id_and_other_modalities_still_refuse_a_hash(self):
        with pytest.raises(EvidencePointerError):
            validate_pointer("voice", {"vector_index_id": "vec#s3", "vector_key": "k"})
        with pytest.raises(EvidencePointerError):
            validate_pointer("celebrity", {"provider": "aws", "celebrity_id": "1#J"})

    def test_keys_without_a_hash_are_unchanged(self):
        pointer = {"vector_index_id": "vec-s3-0010", "vector_key": "asset-1:spk_3"}
        assert canonical_evidence_key("voice", pointer) == "vec-s3-0010/asset-1:spk_3"
