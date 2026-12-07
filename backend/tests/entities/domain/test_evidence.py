"""Evidence pointer shapes and canonical keys.

Two properties carry the feature and both are silent when broken:

- **Canonical-key stability.** ``EEVIDENCE#`` and ``EVPTR#`` sort keys embed the
  canonical key. Two writers producing different keys for the same pointer store
  the same fact twice — no error, just a duplicate identity binding that the
  uniqueness transaction can no longer see.
- **``#``-injection refusal.** Every identity sort key is ``#``-delimited; a
  pointer value carrying one could forge another row's key.

"""

from __future__ import annotations

import sys
from pathlib import Path

_entities_src = str(Path(__file__).resolve().parents[2].parent / "src" / "entities")
if _entities_src not in sys.path:
    sys.path.insert(0, _entities_src)

import pytest  # noqa: E402
from domain.evidence import (  # noqa: E402
    EVIDENCE_MODALITIES,
    GENERIC_ATTACH_MODALITIES,
    POINTER_FIELDS,
    EvidencePointerError,
    canonical_evidence_key,
    validate_pointer,
)


class TestVocabulary:
    def test_the_modality_set_is_exactly_the_designed_three(self):
        """Adding a modality is a design event (write path + erasure + reverse
        lookup), so growth must be deliberate — this test is the tripwire."""
        assert {"face", "voice", "celebrity", "knowledge_base"} == EVIDENCE_MODALITIES

    def test_every_modality_declares_pointer_fields(self):
        assert set(POINTER_FIELDS) == EVIDENCE_MODALITIES

    def test_face_is_not_generically_attachable(self):
        """The faces route holds the IndexFaces obligations; a second write path
        for the same modality is drift by construction."""
        assert "face" not in GENERIC_ATTACH_MODALITIES
        assert GENERIC_ATTACH_MODALITIES < EVIDENCE_MODALITIES

    def test_face_pointer_speaks_the_eface_identifiers(self):
        """The existing face surface must be describable by this grammar without
        migration: EFACE# rows are keyed on (collection, face id)."""
        assert POINTER_FIELDS["face"] == ("collection_id", "face_id")


class TestValidatePointer:
    def test_unknown_modality_is_refused_by_name(self):
        with pytest.raises(EvidencePointerError, match="unknown evidence modality"):
            validate_pointer("gait", {"anything": "x"})

    def test_missing_field_is_refused(self):
        with pytest.raises(EvidencePointerError, match="celebrity_id"):
            validate_pointer("celebrity", {"provider": "aws-rekognition"})

    def test_empty_field_is_refused(self):
        with pytest.raises(EvidencePointerError, match="non-empty"):
            validate_pointer("celebrity", {"provider": "aws-rekognition", "celebrity_id": ""})

    def test_non_string_field_is_refused(self):
        with pytest.raises(EvidencePointerError, match="non-empty string"):
            validate_pointer("celebrity", {"provider": "aws-rekognition", "celebrity_id": 42})

    def test_unknown_field_is_refused_not_dropped(self):
        """``extra="forbid"`` for the same reason the request models forbid it: a
        typo silently dropped is a caller's mistake stored as truth."""
        with pytest.raises(EvidencePointerError, match="unknown pointer field"):
            validate_pointer(
                "voice",
                {"vector_index_id": "i", "vector_key": "k", "vector_keys": ["k2"]},
            )

    def test_hash_in_a_value_is_refused(self):
        with pytest.raises(EvidencePointerError, match="#"):
            validate_pointer(
                "celebrity",
                {"provider": "aws-rekognition", "celebrity_id": "a#EVPTR#b"},
            )

    def test_a_valid_pointer_round_trips_normalized(self):
        pointer = {"provider": "aws-rekognition", "celebrity_id": "1PhotoId9"}
        assert validate_pointer("celebrity", pointer) == pointer


class TestCanonicalKey:
    def test_equal_pointers_key_equal_rows(self):
        a = canonical_evidence_key("voice", {"vector_index_id": "idx-1", "vector_key": "t/k1"})
        b = canonical_evidence_key("voice", {"vector_key": "t/k1", "vector_index_id": "idx-1"})
        assert a == b == "idx-1/t/k1"

    def test_the_key_is_field_order_not_dict_order(self):
        assert (
            canonical_evidence_key("celebrity", {"celebrity_id": "c9", "provider": "p"}) == "p/c9"
        )

    def test_the_key_never_contains_a_hash(self):
        for modality, fields in POINTER_FIELDS.items():
            key = canonical_evidence_key(modality, {f: f"v-{f}" for f in fields})
            assert "#" not in key

    def test_distinct_pointers_key_distinct_rows(self):
        one = canonical_evidence_key("celebrity", {"provider": "p", "celebrity_id": "a"})
        other = canonical_evidence_key("celebrity", {"provider": "p", "celebrity_id": "b"})
        assert one != other
