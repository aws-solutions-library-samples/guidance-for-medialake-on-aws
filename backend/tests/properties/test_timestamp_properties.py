"""Property-based tests for Timestamp Format and Storage Roundtrip (Properties 4 & 5).

Timestamp Format — for any datetime value serialized through a
BaseResponse model, the resulting timestamp string SHALL match the ISO 8601 UTC
pattern ending with a ``Z`` suffix (no ``+00:00``).


Timestamp Storage Roundtrip — for any valid Unix epoch integer,
converting to ISO 8601 via ``epoch_to_iso()`` and back to epoch via
``iso_to_epoch()`` SHALL produce the original integer value. Conversely, for any
valid ISO 8601 UTC string, converting to epoch and back SHALL produce an
equivalent ISO string.

"""

from __future__ import annotations

import re
from datetime import UTC, datetime

from hypothesis import given, settings
from hypothesis import strategies as st

from shared_utilities.models import BaseResponse
from shared_utilities.time_utils import epoch_to_iso, iso_to_epoch

# ---------------------------------------------------------------------------
# ISO 8601 UTC pattern: YYYY-MM-DDTHH:MM:SSZ (with optional fractional seconds)
# ---------------------------------------------------------------------------

ISO_8601_Z_PATTERN = re.compile(r"^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z$")


# ---------------------------------------------------------------------------
# Sample models for
#
# After WS7, all timestamp fields in domain/response models are ``str``
# (ISO 8601 strings produced by ``epoch_to_iso`` at the storage boundary).
# We test that these string timestamps pass through BaseResponse serialization
# unchanged and retain the Z suffix.
# ---------------------------------------------------------------------------


class TimestampStringResponse(BaseResponse):
    """Response model with string timestamp fields (matches post-WS7 domain models)."""

    created_at: str
    updated_at: str | None = None


class TimestampDatetimeResponse(BaseResponse):
    """Response model with datetime fields for direct datetime serialization testing."""

    event_time: datetime


# ---------------------------------------------------------------------------
# Hypothesis strategies
# ---------------------------------------------------------------------------

# Epoch range: 0 (1970-01-01) to 4_102_444_800 (~year 2100)
epoch_integers = st.integers(min_value=0, max_value=4_102_444_800)

# Generate valid ISO 8601 Z-suffix strings via epoch_to_iso
iso_z_strings = epoch_integers.map(epoch_to_iso)

# Generate UTC datetimes in a safe range
utc_datetimes = st.datetimes(
    min_value=datetime(1970, 1, 2),
    max_value=datetime(2099, 12, 31),
    timezones=st.just(UTC),
)


# ---------------------------------------------------------------------------
# Timestamp Format
# ---------------------------------------------------------------------------


class TestTimestampFormat:
    """Timestamp Format."""

    @settings(max_examples=200, deadline=None)
    @given(epoch=epoch_integers)
    def test_string_timestamps_retain_z_suffix_through_serialization(self, epoch: int):
        """

        String timestamp fields (produced by ``epoch_to_iso()``) pass through
        BaseResponse serialization with ``by_alias=True`` and retain the ``Z``
        suffix in the output.
        """
        iso_str = epoch_to_iso(epoch)
        model = TimestampStringResponse(created_at=iso_str)
        dumped = model.model_dump(mode="json", by_alias=True, exclude_none=True)

        created = dumped["createdAt"]
        assert isinstance(created, str), f"Expected string for createdAt, got {type(created)}"
        assert created.endswith("Z"), f"Timestamp '{created}' does not end with 'Z' suffix"
        assert "+00:00" not in created, f"Timestamp '{created}' contains '+00:00' instead of 'Z'"
        assert ISO_8601_Z_PATTERN.match(created), (
            f"Timestamp '{created}' does not match ISO 8601 UTC pattern"
        )

    @settings(max_examples=200, deadline=None)
    @given(
        created_iso=iso_z_strings,
        updated_iso=st.one_of(st.none(), iso_z_strings),
    )
    def test_optional_string_timestamps_retain_z_suffix(
        self, created_iso: str, updated_iso: str | None
    ):
        """

        Both required and optional string timestamp fields retain the ``Z``
        suffix after BaseResponse serialization.
        """
        model = TimestampStringResponse(created_at=created_iso, updated_at=updated_iso)
        dumped = model.model_dump(mode="json", by_alias=True, exclude_none=True)

        assert dumped["createdAt"].endswith("Z")

        if "updatedAt" in dumped:
            assert dumped["updatedAt"].endswith("Z"), (
                f"Optional timestamp '{dumped['updatedAt']}' missing Z suffix"
            )

    @settings(max_examples=200, deadline=None)
    @given(dt=utc_datetimes)
    def test_datetime_field_serializes_with_z_suffix(self, dt: datetime):
        """

        Any arbitrary UTC datetime serialized through a BaseResponse model
        with ``model_dump(mode='json')`` produces a Z-suffixed ISO 8601 string.
        """
        # Construct model directly with Python field name to preserve timezone
        model = TimestampDatetimeResponse.model_construct(event_time=dt)
        dumped = model.model_dump(mode="json", by_alias=True, exclude_none=True)

        ts = dumped["eventTime"]
        assert isinstance(ts, str), f"Expected string, got {type(ts)}"
        assert ts.endswith("Z"), f"Timestamp '{ts}' missing Z suffix"
        assert "+00:00" not in ts, f"Timestamp '{ts}' has +00:00 instead of Z"


# ---------------------------------------------------------------------------
# Timestamp Storage Roundtrip
# ---------------------------------------------------------------------------


class TestTimestampStorageRoundtrip:
    """Timestamp Storage Roundtrip."""

    @settings(max_examples=200, deadline=None)
    @given(epoch=epoch_integers)
    def test_epoch_to_iso_to_epoch_roundtrip(self, epoch: int):
        """

        For any valid Unix epoch integer, ``epoch_to_iso()`` → ``iso_to_epoch()``
        roundtrip produces the original value.
        """
        iso_str = epoch_to_iso(epoch)
        roundtripped = iso_to_epoch(iso_str)

        assert roundtripped == epoch, (
            f"Roundtrip failed: epoch={epoch} → iso='{iso_str}' → "
            f"epoch={roundtripped} (expected {epoch})"
        )

    @settings(max_examples=200, deadline=None)
    @given(epoch=epoch_integers)
    def test_epoch_to_iso_produces_z_suffix(self, epoch: int):
        """

        ``epoch_to_iso()`` always produces a string ending with ``Z``.
        """
        iso_str = epoch_to_iso(epoch)

        assert iso_str.endswith("Z"), f"epoch_to_iso({epoch}) produced '{iso_str}' without Z suffix"
        assert "+00:00" not in iso_str, f"epoch_to_iso({epoch}) produced '{iso_str}' with +00:00"
        assert ISO_8601_Z_PATTERN.match(iso_str), (
            f"epoch_to_iso({epoch}) produced '{iso_str}' not matching ISO 8601"
        )

    @settings(max_examples=200, deadline=None)
    @given(epoch=epoch_integers)
    def test_iso_to_epoch_to_iso_roundtrip(self, epoch: int):
        """

        For any ISO 8601 UTC string (generated from a known epoch), converting
        to epoch via ``iso_to_epoch()`` and back via ``epoch_to_iso()`` produces
        an equivalent string.
        """
        # Generate a valid ISO string from a known epoch
        iso_str = epoch_to_iso(epoch)

        # Roundtrip: iso → epoch → iso
        epoch_val = iso_to_epoch(iso_str)
        roundtripped_iso = epoch_to_iso(epoch_val)

        assert roundtripped_iso == iso_str, (
            f"Roundtrip failed: iso='{iso_str}' → epoch={epoch_val} → "
            f"iso='{roundtripped_iso}' (expected '{iso_str}')"
        )
