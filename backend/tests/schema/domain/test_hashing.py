"""The one canonical hash every schema-service digest goes through."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from domain.hashing import canonical_hash, canonical_json


class TestCanonicalJson:
    def test_keys_are_sorted_and_separators_compact(self):
        assert canonical_json({"b": 1, "a": [1, 2]}) == '{"a":[1,2],"b":1}'

    def test_a_dynamodb_number_encodes_like_a_python_one(self):
        """A re-read record holds Decimals; it must hash like the freshly built one."""
        assert canonical_json({"n": Decimal("3"), "f": Decimal("0.5")}) == canonical_json(
            {"n": 3, "f": 0.5}
        )

    def test_other_non_json_values_encode_as_their_string(self):
        at = datetime(2026, 1, 2, tzinfo=UTC)
        assert canonical_json({"at": at}) == f'{{"at":"{at}"}}'


class TestCanonicalHash:
    def test_key_order_does_not_change_the_hash(self):
        assert canonical_hash({"a": 1, "b": 2}) == canonical_hash({"b": 2, "a": 1})

    def test_decimal_and_int_hash_the_same(self):
        assert canonical_hash([Decimal("1")]) == canonical_hash([1])

    def test_the_prefix_separates_otherwise_identical_documents(self):
        """A capability hash carries the tenant so two tenants never share an ETag."""
        assert canonical_hash({}, prefix="t1\n") != canonical_hash({}, prefix="t2\n")

    def test_it_is_a_sha256_hex_digest(self):
        digest = canonical_hash({"a": 1})
        assert len(digest) == 64
        int(digest, 16)
