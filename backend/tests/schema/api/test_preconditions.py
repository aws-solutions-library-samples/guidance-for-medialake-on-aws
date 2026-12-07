"""`If-Match` enforcement, with 428 and 412 kept distinct.

The AC: *"`If-Match` is enforced on every mutating profile, mount and block-config
operation — missing is `SCHEMA-061` (428), stale is `SCHEMA-060` (412)."*

**The distinction is the substance of the story, not a detail of it.** Both are "precondition
problem", which is exactly why the shortcut of returning 412 for both is tempting — and it
breaks a client permanently:

* **428** means the client never sent a precondition. Nothing changed underneath it. The
  remedy is *read first, then retry with the ETag*.
* **412** means the client did everything right and lost a race. Something **did** change.
  The remedy is *re-read, re-decide, and possibly do not retry at all* — the change may have
  made the edit wrong.

Answer 412 to a missing header and you tell a caller it lost a race it never entered. A
client that retries on 412 — the reasonable thing to do — then retries forever, never
learning it must send the header. That is a livelock produced by one status code.

**Why the guard is required and not optional.** The mount table is what is being protected,
and a lost update there is silent: two admins editing one profile concurrently both succeed,
the second discards the first's mount, and the only symptom is a compiled artifact missing a
block — which reads as a schema modelling mistake and gets diagnosed as one. An optional
precondition means the guard is present exactly when the client remembers to be careful,
which is not a guarantee.

Covers SCHEMA-060 and SCHEMA-061.
"""

from __future__ import annotations

import pytest
from api.preconditions import (
    ANY_ETAG,
    assert_if_match,
    compute_etag,
    etag_matches,
    read_if_match,
)
from domain.errors import PreconditionRequiredError, StalePreconditionError

_CURRENT = compute_etag({"mounts": ["a", "b"], "revision": 3})


# ---------------------------------------------------------------------------
# The two codes, and why they must differ
# ---------------------------------------------------------------------------


class TestMissingIsFourTwentyEightAndStaleIsFourTwelve:
    def test_a_missing_header_is_428(self):
        with pytest.raises(PreconditionRequiredError) as excinfo:
            assert_if_match({}, _CURRENT)
        assert excinfo.value.status_code == 428
        assert excinfo.value.error_code == "SCHEMA-061"

    def test_a_stale_value_is_412(self):
        with pytest.raises(StalePreconditionError) as excinfo:
            assert_if_match({"If-Match": '"stale00000000000000000000000000"'}, _CURRENT)
        assert excinfo.value.status_code == 412
        assert excinfo.value.error_code == "SCHEMA-060"

    def test_the_two_are_not_the_same_exception(self):
        """Pinned as a type relationship, not just two status numbers. If one ever became a
        subclass of the other, a caller's `except` would start catching both and the
        distinction would vanish at the only place it is acted on."""
        assert not issubclass(PreconditionRequiredError, StalePreconditionError)
        assert not issubclass(StalePreconditionError, PreconditionRequiredError)

    def test_the_missing_case_tells_the_client_to_read_first(self):
        """The remedy has to be in the message, because 428 is rare enough that a client
        author will not know it from the number alone."""
        with pytest.raises(PreconditionRequiredError) as excinfo:
            assert_if_match(None, _CURRENT)
        message = str(excinfo.value)
        assert "Read the resource" in message
        assert "retry with" in message

    def test_the_stale_case_says_re_read_before_retrying(self):
        """Deliberately NOT "retry". A 412 means the resource changed, so the edit that was
        correct a moment ago may no longer be the one the caller wants — an unconditional
        retry would apply a decision made against data that is gone."""
        with pytest.raises(StalePreconditionError) as excinfo:
            assert_if_match({"if-match": '"nope0000000000000000000000000000"'}, _CURRENT)
        message = str(excinfo.value)
        assert "re-read" in message
        assert "still the one you want" in message

    def test_the_stale_message_carries_both_values(self):
        """An operator reading a 412 in a log needs to know which version the client held
        and which the server had; neither alone identifies the race."""
        supplied = '"aaaa0000000000000000000000000000"'
        with pytest.raises(StalePreconditionError) as excinfo:
            assert_if_match({"If-Match": supplied}, _CURRENT)
        assert supplied in str(excinfo.value)
        assert _CURRENT in str(excinfo.value)


class TestAMatchingValuePasses:
    def test_the_exact_etag_passes_and_is_returned(self):
        assert assert_if_match({"If-Match": _CURRENT}, _CURRENT) == _CURRENT

    def test_header_name_casing_does_not_matter(self):
        """HTTP header names are case-insensitive and API Gateway does not normalise them.
        If the lookup were case-sensitive the guard would be bypassable by lowercasing —
        the request would arrive with no *recognised* precondition and get a 428, which is
        at least a refusal; but a lookup that only matched lowercase would let an
        `If-Match`-sending client through unchecked."""
        for name in ("If-Match", "if-match", "IF-MATCH", "If-match"):
            assert assert_if_match({name: _CURRENT}, _CURRENT) == _CURRENT

    def test_an_unquoted_value_still_matches(self):
        """The comparison is about identity. Rejecting a correct-but-unquoted validator
        would fail a request that named the right version, which is a worse answer than
        accepting it."""
        assert assert_if_match({"If-Match": _CURRENT.strip('"')}, _CURRENT)

    def test_the_list_form_matches_on_any_member(self):
        """RFC 9110 permits `If-Match: "a", "b"` and a proxy may legitimately produce it. A
        parser that treated the whole string as one opaque validator would 412 a client
        that named the right version among others."""
        header = f'"other0000000000000000000000000", {_CURRENT}'
        assert assert_if_match({"If-Match": header}, _CURRENT)

    def test_star_matches_anything(self):
        """`*` is what RFC 9110 defines it to mean: "this must exist, but I do not care
        which version". Honoured rather than refused, because making a standard header a
        special case is its own kind of surprise — but it is a WEAKER guarantee than an
        ETag: it prevents a create-by-accident, not a lost update."""
        assert assert_if_match({"If-Match": ANY_ETAG}, _CURRENT) == ANY_ETAG
        assert etag_matches(ANY_ETAG, "anything at all")


class TestWeakValidatorsAreRefused:
    @pytest.mark.parametrize("value", ['W/"abc"', 'w/"abc"', 'W/"' + _CURRENT.strip('"') + '"'])
    def test_a_weak_validator_is_428_not_silently_strengthened(self, value):
        """`W/"…"` asserts *semantic equivalence*, which is precisely the wrong comparison
        for a lost-update guard: two mount tables that are "equivalent" by some client's
        notion are still two different tables. Stripping the `W/` and comparing anyway would
        accept a precondition the client did not actually make.

        428 rather than 412 because this is a malformed request, not a lost race — the same
        category as sending nothing.
        """
        with pytest.raises(PreconditionRequiredError) as excinfo:
            assert_if_match({"If-Match": value}, _CURRENT)
        assert excinfo.value.status_code == 428
        assert "STRONG" in str(excinfo.value)

    def test_the_weak_form_is_refused_even_when_it_names_the_right_version(self):
        """The clearest statement of the rule: the value is right and the assertion is
        wrong. Accepting it because the hash happens to match would mean the guard's
        strength depended on the client's choice of prefix."""
        weak = "W/" + _CURRENT
        with pytest.raises(PreconditionRequiredError):
            assert_if_match({"If-Match": weak}, _CURRENT)


class TestAnEmptyHeaderIsAbsentNotUnmatchable:
    @pytest.mark.parametrize("value", ["", "   ", "\t"])
    def test_an_empty_value_is_428(self, value):
        """`If-Match:` with nothing after it is an absent precondition expressed clumsily.
        Treating it as present-but-unmatchable would answer 412 — telling the client it lost
        a race — where 428 is the honest reply."""
        with pytest.raises(PreconditionRequiredError):
            assert_if_match({"If-Match": value}, _CURRENT)

    def test_read_if_match_reports_none_for_an_empty_value(self):
        assert read_if_match({"If-Match": "  "}) is None

    def test_read_if_match_reports_none_when_absent(self):
        assert read_if_match({}) is None
        assert read_if_match(None) is None

    def test_read_if_match_strips_surrounding_whitespace(self):
        assert read_if_match({"If-Match": f"  {_CURRENT} "}) == _CURRENT


# ---------------------------------------------------------------------------
# The ETag itself
# ---------------------------------------------------------------------------


class TestTheEtagIsDeterministic:
    def test_key_order_does_not_change_the_etag(self):
        """The load-bearing property. A hash over unsorted JSON changes between two servers
        holding identical records, which turns every concurrent edit into a spurious 412 —
        and a guard that fires on correct requests gets disabled, which is strictly worse
        than not having it."""
        assert compute_etag({"a": 1, "b": 2}) == compute_etag({"b": 2, "a": 1})

    def test_a_changed_value_moves_the_etag(self):
        assert compute_etag({"revision": 3}) != compute_etag({"revision": 4})

    def test_a_nested_change_moves_the_etag(self):
        """Whole-record coverage: an ETag over only the top level would let a mount edit
        pass unnoticed, which is the exact update this guard exists to catch."""
        assert compute_etag({"mounts": [{"path": "a"}]}) != compute_etag(
            {"mounts": [{"path": "b"}]}
        )

    def test_list_order_moves_the_etag(self):
        """Mount order is meaningful — it decides compilation order — so two orderings are
        two different resources and must not share a validator."""
        assert compute_etag({"mounts": ["a", "b"]}) != compute_etag({"mounts": ["b", "a"]})

    def test_the_etag_is_quoted(self):
        """An unquoted validator is not a valid `If-Match` value, and some clients echo back
        exactly what they were given."""
        etag = compute_etag({"x": 1})
        assert etag.startswith('"') and etag.endswith('"')

    def test_non_serialisable_values_do_not_explode(self):
        """Records come straight off DynamoDB, so their numbers are `Decimal`. A plain
        `json.dumps` raises `TypeError` on those and 502s the whole route — which is how the
        namespace-config ETag broke once already."""
        from decimal import Decimal

        assert compute_etag({"major": Decimal("3")})

    def test_the_etag_length_matches_the_existing_config_etag(self):
        """32 hex characters plus quotes, the same shape the namespace-config ETag uses, so
        the two read identically in a log and nobody has to know which route produced which.
        """
        assert len(compute_etag({"x": 1})) == 34


class TestEtagMatchesIsUsedRatherThanStringEquality:
    def test_a_direct_comparison_would_reject_the_list_form(self):
        """The reason the helper exists. `supplied == current` is the obvious implementation
        and it 412s a client that sent a valid multi-validator header."""
        header = f'{_CURRENT}, "other000000000000000000000000000"'
        assert header != _CURRENT
        assert etag_matches(header, _CURRENT)

    def test_a_non_matching_list_is_still_a_mismatch(self):
        """The negative half — otherwise "match any member" would degrade into "match
        anything with a comma in it"."""
        header = '"a0000000000000000000000000000000", "b0000000000000000000000000000000"'
        assert not etag_matches(header, _CURRENT)
