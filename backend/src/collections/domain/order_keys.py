"""Fractional order keys — pure, no AWS imports.

An item's position is a string; lexicographic byte order is the collection order. A reorder
writes ONE key between its two neighbours, so nothing is renumbered and two users reordering at
once cannot collide on a position. Keys are base-62 over ``0-9A-Za-z``, an alphabet already in
ASCII order, so a plain string comparison (DynamoDB, OpenSearch ``keyword``, Python) agrees.

The scheme is the integer-part-plus-fraction one used by the public-domain "fractional
indexing" algorithm: the first character gives the length of an integer part, so appending N
items grows a key by about ``log62(N)`` characters instead of one character per few appends.

Rules a key follows:

* characters come from :data:`DIGITS`;
* it never ends in ``0`` (every fraction would otherwise have an equal twin);
* it is not :data:`SMALLEST_INTEGER`, which has nothing below it.

:func:`key_between` and :func:`key_after` return keys that satisfy these rules. A random suffix
(:func:`with_random_suffix`) makes two concurrent appends distinct without a lock.
"""

from __future__ import annotations

import secrets
from collections.abc import Callable

#: Byte-ordered base-62 alphabet.
DIGITS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
BASE = len(DIGITS)

#: The key of the first item of an empty collection.
INTEGER_ZERO = "a0"
#: The lowest possible integer part. Nothing sorts before it, so it is never issued as a key.
SMALLEST_INTEGER = "A" + "0" * 26

#: A key longer than this makes the items service re-key the collection before it places the item.
MAX_KEY_LENGTH = 128

#: Characters in the random suffix of an appended key (62**4 is about 14.7 million).
SUFFIX_LENGTH = 4


class OrderKeyError(ValueError):
    """A key is malformed, or two keys are not in the order the call needs."""


def _integer_length(head: str) -> int:
    if "a" <= head <= "z":
        return ord(head) - ord("a") + 2
    if "A" <= head <= "Z":
        return ord("Z") - ord(head) + 2
    raise OrderKeyError(f"invalid order key head {head!r}")


def _integer_part(key: str) -> str:
    length = _integer_length(key[0])
    if length > len(key):
        raise OrderKeyError(f"invalid order key {key!r}")
    return key[:length]


def validate(key: str) -> None:
    """Raise :class:`OrderKeyError` unless ``key`` is a key this module could have issued."""
    if not key:
        raise OrderKeyError("an order key cannot be empty")
    if any(ch not in DIGITS for ch in key):
        raise OrderKeyError(f"invalid character in order key {key!r}")
    if key == SMALLEST_INTEGER:
        raise OrderKeyError(f"invalid order key {key!r}")
    integer = _integer_part(key)
    if key[len(integer) :].endswith("0"):
        raise OrderKeyError(f"invalid order key {key!r}")


def needs_rebalance(key: str) -> bool:
    """True when ``key`` is long enough that the collection should be re-keyed."""
    return len(key) > MAX_KEY_LENGTH


def evenly_spaced(count: int) -> list[str]:
    """``count`` ascending keys of the shortest length that holds them: consecutive integers.

    A key is an integer part and a fraction, and any two integers have unlimited room between
    them, so a rebalanced collection can be reordered again. The longest key is about
    ``log62(count) + 2`` characters (``count`` of 5000 gives 4).
    """
    out: list[str] = []
    current: str | None = None
    for _ in range(count):
        current = INTEGER_ZERO if current is None else _increment_integer(current)
        if current is None:
            raise OrderKeyError("too many items to key")
        out.append(current)
    return out


def _midpoint(low: str, high: str | None) -> str:
    """A fraction string strictly between ``low`` and ``high`` (``None`` = no upper bound)."""
    if high is not None and low >= high:
        raise OrderKeyError(f"{low!r} >= {high!r}")
    if low.endswith("0") or (high is not None and high.endswith("0")):
        raise OrderKeyError("a fraction cannot end in 0")
    if high is not None:
        shared = 0
        while (low[shared] if shared < len(low) else "0") == high[shared]:
            shared += 1
        if shared > 0:
            return high[:shared] + _midpoint(low[shared:], high[shared:])
    low_digit = DIGITS.index(low[0]) if low else 0
    high_digit = DIGITS.index(high[0]) if high is not None else BASE
    if high_digit - low_digit > 1:
        return DIGITS[(low_digit + high_digit + 1) // 2]
    if high is not None and len(high) > 1:
        return high[:1]
    return DIGITS[low_digit] + _midpoint(low[1:], None)


def _increment_integer(integer: str) -> str | None:
    head, digits = integer[0], list(integer[1:])
    carry = True
    for i in range(len(digits) - 1, -1, -1):
        if not carry:
            break
        value = DIGITS.index(digits[i]) + 1
        if value == BASE:
            digits[i] = DIGITS[0]
        else:
            digits[i] = DIGITS[value]
            carry = False
    if not carry:
        return head + "".join(digits)
    if head == "Z":
        return "a0"
    if head == "z":
        return None
    next_head = chr(ord(head) + 1)
    if next_head > "a":
        digits.append(DIGITS[0])
    else:
        digits.pop()
    return next_head + "".join(digits)


def _decrement_integer(integer: str) -> str | None:
    head, digits = integer[0], list(integer[1:])
    borrow = True
    for i in range(len(digits) - 1, -1, -1):
        if not borrow:
            break
        value = DIGITS.index(digits[i]) - 1
        if value == -1:
            digits[i] = DIGITS[-1]
        else:
            digits[i] = DIGITS[value]
            borrow = False
    if not borrow:
        return head + "".join(digits)
    if head == "a":
        return "Z" + DIGITS[-1]
    if head == "A":
        return None
    prev_head = chr(ord(head) - 1)
    if prev_head < "Z":
        digits.append(DIGITS[-1])
    else:
        digits.pop()
    return prev_head + "".join(digits)


def key_between(before: str | None, after: str | None) -> str:
    """A key strictly between ``before`` and ``after``.

    ``None`` on either side means no neighbour on that side: ``key_between(None, None)`` is the
    first key, ``key_between(last, None)`` is a key after the last one and ``key_between(None,
    first)`` is a key before the first.

    Raises:
        OrderKeyError: a key is malformed, or ``before >= after``.
    """
    if before is not None:
        validate(before)
    if after is not None:
        validate(after)
    if before is not None and after is not None and before >= after:
        raise OrderKeyError(f"{before!r} must sort before {after!r}")

    if before is None:
        if after is None:
            return INTEGER_ZERO
        integer, fraction = _integer_part(after), after[len(_integer_part(after)) :]
        if integer == SMALLEST_INTEGER:
            return integer + _midpoint("", fraction)
        if integer < after:
            return integer
        lower = _decrement_integer(integer)
        if lower is None:
            raise OrderKeyError("cannot go below the smallest key")
        return lower

    before_integer = _integer_part(before)
    before_fraction = before[len(before_integer) :]
    if after is None:
        bumped = _increment_integer(before_integer)
        if bumped is None:
            return before_integer + _midpoint(before_fraction, None)
        return bumped

    after_integer = _integer_part(after)
    after_fraction = after[len(after_integer) :]
    if before_integer == after_integer:
        return before_integer + _midpoint(before_fraction, after_fraction)
    bumped = _increment_integer(before_integer)
    if bumped is None:
        raise OrderKeyError("cannot go above the largest key")
    if bumped < after:
        return bumped
    return before_integer + _midpoint(before_fraction, None)


def key_after(last: str | None) -> str:
    """The key for an item appended after ``last`` (``None`` for an empty collection)."""
    return key_between(last, None)


def with_random_suffix(
    key: str,
    *,
    upper: str | None = None,
    randbelow: Callable[[int], int] = secrets.randbelow,
) -> str:
    """``key`` plus a random suffix, so two concurrent appends rarely choose the same key.

    The result sorts after ``key`` and, when ``upper`` is given, before it; if no suffix fits
    under ``upper`` the plain ``key`` is returned. The suffix never ends in ``0``.
    """
    validate(key)
    suffix = "".join(DIGITS[randbelow(BASE)] for _ in range(SUFFIX_LENGTH - 1))
    suffix += DIGITS[1 + randbelow(BASE - 1)]
    candidate = key + suffix
    if upper is not None and candidate >= upper:
        return key
    return candidate


#: Head of a time-ordered key: an integer part of 8 characters (1 head + 7 digits). 62**7 is
#: about 3.5e12, so 7 digits hold milliseconds since the epoch until the year 2081. The head
#: sorts after the ``a`` integers of hand-ordered keys and the first appends.
TIME_HEAD = "g"
TIME_DIGITS = 7


def key_for_time(
    millis: int,
    *,
    randbelow: Callable[[int], int] = secrets.randbelow,
) -> str:
    """A key that sorts by ``millis``, for items no client ordered (the rule worker).

    The key is :data:`TIME_HEAD`, ``millis`` as :data:`TIME_DIGITS` base-62 digits, then a random
    suffix, so two items made in the same millisecond differ. A later time always sorts after an
    earlier one, whatever the suffixes. The worker has no view of the items index and cannot
    append after the current maximum; a hand-made append later takes ``key_after`` the maximum,
    which is after every key made by this function until then.

    Raises:
        OrderKeyError: ``millis`` is negative or needs more than :data:`TIME_DIGITS` digits.
    """
    if millis < 0 or millis >= BASE**TIME_DIGITS:
        raise OrderKeyError(f"time {millis} does not fit a time-ordered key")
    digits: list[str] = []
    rest = millis
    for _ in range(TIME_DIGITS):
        rest, digit = divmod(rest, BASE)
        digits.append(DIGITS[digit])
    return with_random_suffix(TIME_HEAD + "".join(reversed(digits)), randbelow=randbelow)


def key_between_randomized(
    before: str | None,
    after: str | None,
    *,
    randbelow: Callable[[int], int] = secrets.randbelow,
) -> str:
    """:func:`key_between` with a random suffix that stays strictly between the neighbours."""
    return with_random_suffix(key_between(before, after), upper=after, randbelow=randbelow)
