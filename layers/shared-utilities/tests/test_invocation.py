"""Tests for the invocation fact contract.

These pin the properties the cross-domain merge and the two storage tiers depend
on: deterministic ids (so an at-least-once redelivery MERGEs instead of
appending), a closed status vocabulary with coherent timing, millisecond
timestamp normalisation (so the hot and cold tiers agree on an instant), and
non-empty MERGE key columns. Everything else about invocation recording can be
rebuilt; if one of these breaks, the archive silently duplicates or loses runs.
"""

from __future__ import annotations

from dataclasses import FrozenInstanceError
from datetime import UTC, datetime

import pytest
from hypothesis import given
from hypothesis import strategies as st
from shared_utilities.invocation import (
    INVOCATION_FACT_SCHEMA_VERSION,
    InvocationDomain,
    InvocationFact,
    InvocationStatus,
    LogRef,
    make_invocation_id,
    normalise_timestamp,
)

T0 = "2026-08-29T04:00:00.000+00:00"
T1 = "2026-08-29T04:00:12.500+00:00"


def a_fact(**overrides: object) -> InvocationFact:
    """A started fact, with a stable explicit id so tests are deterministic."""
    kwargs: dict = {
        "tenant_id": "t-123",
        "domain": InvocationDomain.MODELS,
        "scope_id": "claude-sonnet-4-5",
        "source_service": "models-api",
        "invocation_id": "job-9f2c",
        "started_at": T0,
    }
    kwargs.update(overrides)  # type: ignore[arg-type]
    return InvocationFact.started(**kwargs)


class TestDeterministicIds:
    """A redelivery must not become a second row."""

    def test_same_work_yields_same_id(self) -> None:
        one = make_invocation_id(tenant_id="t-1", domain=InvocationDomain.MODELS, work_id="job-1")
        two = make_invocation_id(tenant_id="t-1", domain=InvocationDomain.MODELS, work_id="job-1")
        assert one == two

    def test_tenant_is_part_of_the_hash(self) -> None:
        """Two tenants reusing a work id must not collide."""
        assert make_invocation_id(
            tenant_id="t-1", domain=InvocationDomain.MODELS, work_id="job-1"
        ) != make_invocation_id(tenant_id="t-2", domain=InvocationDomain.MODELS, work_id="job-1")

    def test_domain_is_part_of_the_hash(self) -> None:
        """Two surfaces sharing a work id must not collide."""
        assert make_invocation_id(
            tenant_id="t-1", domain=InvocationDomain.MODELS, work_id="w-1"
        ) != make_invocation_id(tenant_id="t-1", domain=InvocationDomain.AGENTS, work_id="w-1")

    def test_attempt_separates_deliberate_reruns(self) -> None:
        assert make_invocation_id(
            tenant_id="t-1", domain=InvocationDomain.NODES, work_id="w-1"
        ) != make_invocation_id(
            tenant_id="t-1", domain=InvocationDomain.NODES, work_id="w-1", attempt="2"
        )

    def test_field_boundaries_cannot_be_shifted(self) -> None:
        """("a","bc") and ("ab","c") must not hash alike."""
        assert make_invocation_id(
            tenant_id="t", domain=InvocationDomain.MODELS, work_id="a", attempt="bc"
        ) != make_invocation_id(
            tenant_id="t", domain=InvocationDomain.MODELS, work_id="ab", attempt="c"
        )

    def test_missing_work_id_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="work_id is required"):
            make_invocation_id(tenant_id="t-1", domain=InvocationDomain.MODELS, work_id="")

    def test_missing_tenant_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="tenant_id is required"):
            make_invocation_id(tenant_id="", domain=InvocationDomain.MODELS, work_id="w")

    @given(
        tenant=st.text(min_size=1, max_size=40).filter(lambda s: "\x1f" not in s),
        work=st.text(min_size=1, max_size=40).filter(lambda s: "\x1f" not in s),
    )
    def test_id_is_stable_and_well_formed(self, tenant: str, work: str) -> None:
        first = make_invocation_id(tenant_id=tenant, domain=InvocationDomain.PLAYBACK, work_id=work)
        assert first == make_invocation_id(
            tenant_id=tenant, domain=InvocationDomain.PLAYBACK, work_id=work
        )
        assert len(first) == 32
        assert all(c in "0123456789abcdef" for c in first)


class TestStatusAndTiming:
    """A terminal status always has an end; a running one never does."""

    def test_started_is_in_progress_with_no_completion(self) -> None:
        fact = a_fact()
        assert fact.status is InvocationStatus.IN_PROGRESS
        assert fact.completed_at is None
        assert fact.duration_ms is None
        assert not fact.status.is_terminal

    def test_completed_sets_terminal_state_and_duration(self) -> None:
        fact = a_fact().completed(status=InvocationStatus.SUCCEEDED, completed_at=T1)
        assert fact.status.is_terminal
        assert fact.completed_at == T1
        assert fact.duration_ms == 12_500

    def test_in_progress_with_completed_at_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="must not carry completed_at"):
            InvocationFact(
                tenant_id="t",
                invocation_id="i",
                domain=InvocationDomain.MODELS,
                scope_id="s",
                status=InvocationStatus.IN_PROGRESS,
                started_at=T0,
                source_service="svc",
                completed_at=T1,
            )

    def test_terminal_without_completed_at_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="must carry completed_at"):
            InvocationFact(
                tenant_id="t",
                invocation_id="i",
                domain=InvocationDomain.MODELS,
                scope_id="s",
                status=InvocationStatus.SUCCEEDED,
                started_at=T0,
                source_service="svc",
            )

    def test_completion_before_start_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="precedes started_at"):
            a_fact(started_at=T1).completed(status=InvocationStatus.SUCCEEDED, completed_at=T0)

    def test_completing_to_a_non_terminal_status_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="not a terminal status"):
            a_fact().completed(status=InvocationStatus.IN_PROGRESS, completed_at=T1)

    def test_cancelled_is_distinct_from_failed(self) -> None:
        """A user stop is not a defect; folding them makes failure metrics wrong."""
        assert InvocationStatus.CANCELLED is not InvocationStatus.FAILED
        assert InvocationStatus.CANCELLED.is_terminal
        cancelled = a_fact().completed(status=InvocationStatus.CANCELLED, completed_at=T1)
        assert cancelled.error_code == ""

    def test_failed_requires_an_error_code(self) -> None:
        with pytest.raises(ValueError, match="must carry an error_code"):
            a_fact().completed(status=InvocationStatus.FAILED, completed_at=T1)

    def test_non_failed_must_not_carry_an_error_code(self) -> None:
        with pytest.raises(ValueError, match="must not carry an error_code"):
            a_fact().completed(
                status=InvocationStatus.SUCCEEDED, completed_at=T1, error_code="BOOM"
            )

    def test_failed_carries_code_and_message(self) -> None:
        fact = a_fact().completed(
            status=InvocationStatus.FAILED,
            completed_at=T1,
            error_code="THROTTLED",
            error_message="rate exceeded",
        )
        assert fact.error_code == "THROTTLED"
        assert fact.as_row()["error_message"] == "rate exceeded"


class TestMergeKeyIsAlwaysBindable:
    """A NULL in a MERGE predicate matches nothing and appends a duplicate."""

    def test_natural_key_is_tenant_domain_invocation(self) -> None:
        assert a_fact().natural_key() == {
            "tenant_id": "t-123",
            "domain": "models",
            "invocation_id": "job-9f2c",
        }

    def test_every_key_column_is_non_empty(self) -> None:
        assert all(v for v in a_fact().natural_key().values())

    def test_empty_tenant_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="tenant_id is required"):
            a_fact(tenant_id="")

    def test_empty_scope_is_rejected(self) -> None:
        """scope_id is a partition/filter column; empty silently widens queries."""
        with pytest.raises(ValueError, match="scope_id is required"):
            a_fact(scope_id="")

    def test_missing_source_service_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="source_service is required"):
            a_fact(source_service="")


class TestTimestampNormalisation:
    """Athena truncates to milliseconds; both tiers must agree on the instant."""

    def test_microseconds_are_truncated_to_milliseconds(self) -> None:
        assert (
            normalise_timestamp("2026-08-29T04:00:00.123456+00:00")
            == "2026-08-29T04:00:00.123+00:00"
        )

    def test_naive_datetime_is_treated_as_utc(self) -> None:
        assert normalise_timestamp(datetime(2026, 8, 29, 4, 0, 0)) == T0

    def test_aware_datetime_keeps_its_offset(self) -> None:
        assert normalise_timestamp(datetime(2026, 8, 29, 4, 0, 0, tzinfo=UTC)) == T0

    def test_output_is_idempotent(self) -> None:
        once = normalise_timestamp("2026-08-29T04:00:00.999999+00:00")
        assert normalise_timestamp(once) == once

    def test_a_second_precision_input_is_padded(self) -> None:
        assert normalise_timestamp("2026-08-29T04:00:00+00:00") == T0

    def test_unnormalised_timestamp_is_rejected_by_the_fact(self) -> None:
        with pytest.raises(ValueError, match="millisecond ISO-8601"):
            InvocationFact(
                tenant_id="t",
                invocation_id="i",
                domain=InvocationDomain.MODELS,
                scope_id="s",
                status=InvocationStatus.IN_PROGRESS,
                started_at="2026-08-29T04:00:00.123456+00:00",
                source_service="svc",
            )

    def test_started_normalises_what_it_is_given(self) -> None:
        assert a_fact(started_at="2026-08-29T04:00:00.123456+00:00").started_at == (
            "2026-08-29T04:00:00.123+00:00"
        )


class TestAbsentIsNotZero:
    def test_unmeasured_usage_is_omitted_entirely(self) -> None:
        assert "usage" not in a_fact().as_row()

    def test_measured_zero_is_preserved(self) -> None:
        """Zero is a measurement and must survive the projection."""
        row = a_fact(usage={"input_tokens": 0}).as_row()
        assert row["usage"] == {"input_tokens": 0}

    def test_completion_merges_usage_rather_than_replacing(self) -> None:
        fact = a_fact(usage={"input_tokens": 10}).completed(
            status=InvocationStatus.SUCCEEDED, completed_at=T1, usage={"output_tokens": 5}
        )
        assert fact.usage == {"input_tokens": 10, "output_tokens": 5}

    def test_completion_can_refine_a_key(self) -> None:
        fact = a_fact(usage={"input_tokens": 10}).completed(
            status=InvocationStatus.SUCCEEDED, completed_at=T1, usage={"input_tokens": 11}
        )
        assert fact.usage["input_tokens"] == 11


class TestAttribution:
    def test_shared_caller_context_keys_are_accepted(self) -> None:
        fact = a_fact(caller_context={"agent_id": "a-1", "session_id": "s-1"})
        assert fact.as_row()["caller_context"]["agent_id"] == "a-1"

    def test_unknown_caller_context_key_is_rejected(self) -> None:
        """Divergence from cost.py's vocabulary would break the join to cost facts."""
        with pytest.raises(ValueError, match="unknown caller_context keys"):
            a_fact(caller_context={"not_a_key": "x"})

    def test_vocabulary_matches_the_cost_contract(self) -> None:
        from shared_utilities import cost as cost_mod
        from shared_utilities.invocation import CALLER_CONTEXT_KEYS

        assert CALLER_CONTEXT_KEYS == cost_mod._CALLER_CONTEXT_KEYS


class TestLogRef:
    def test_projected_in_api_shape(self) -> None:
        row = a_fact(log_ref=LogRef(bucket="b", key="k/1.json", size_bytes=2048)).as_row()
        assert row["log_ref"] == {
            "bucket": "b",
            "key": "k/1.json",
            "sizeBytes": 2048,
            "contentType": "application/json",
        }

    def test_half_a_pointer_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="requires both bucket and key"):
            LogRef(bucket="b", key="", size_bytes=1)

    def test_negative_size_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="cannot be negative"):
            LogRef(bucket="b", key="k", size_bytes=-1)

    def test_completion_preserves_the_started_ref_when_not_replaced(self) -> None:
        ref = LogRef(bucket="b", key="k", size_bytes=1)
        fact = a_fact(log_ref=ref).completed(status=InvocationStatus.SUCCEEDED, completed_at=T1)
        assert fact.log_ref is ref


class TestRowProjection:
    """One projection feeds both the index and the export, so they cannot drift."""

    def test_row_carries_the_conformed_columns(self) -> None:
        row = a_fact().as_row()
        for column in (
            "tenant_id",
            "domain",
            "invocation_id",
            "scope_id",
            "status",
            "started_at",
            "source_service",
            "schema_version",
        ):
            assert column in row, column

    def test_empty_optionals_are_omitted_not_blank(self) -> None:
        row = a_fact().as_row()
        for absent in ("completed_at", "duration_ms", "error_code", "correlation_id"):
            assert absent not in row, absent

    def test_duration_is_derived_not_stored(self) -> None:
        row = a_fact().completed(status=InvocationStatus.SUCCEEDED, completed_at=T1).as_row()
        assert row["duration_ms"] == 12_500

    def test_schema_version_is_pinned(self) -> None:
        assert a_fact().as_row()["schema_version"] == INVOCATION_FACT_SCHEMA_VERSION

    def test_fact_is_immutable(self) -> None:
        """A record of something that happened does not change in place."""
        with pytest.raises(FrozenInstanceError):
            a_fact().tenant_id = "other"  # type: ignore[misc]


class TestConformedCost:
    """Cost is a conformed column, so both deeper tiers carry the price per row."""

    def _fact(self, **cost_kwargs):
        from shared_utilities.invocation import conformed_cost

        started = InvocationFact.started(
            tenant_id="t",
            domain=InvocationDomain.MODELS,
            scope_id="m",
            source_service="svc",
            invocation_id="i",
            started_at="2026-10-14T10:00:00.000+00:00",
        )
        return started.completed(
            status=InvocationStatus.SUCCEEDED,
            completed_at="2026-10-14T10:00:01.000+00:00",
            cost=conformed_cost(**cost_kwargs),
        )

    def test_a_priced_run_projects_cost_as_its_own_column(self) -> None:
        row = self._fact(total_cost="0.00377196", currency="USD").as_row()
        assert row["cost"] == {"total_cost": "0.00377196", "currency": "USD", "status": "PRICED"}
        assert "cost" not in row.get("attributes", {})

    def test_an_unpriced_run_keeps_its_reason_and_no_amount(self) -> None:
        row = self._fact(total_cost=None, unpriced_reason="PRICING_UNAVAILABLE").as_row()
        assert row["cost"] == {"currency": "USD", "status": "PRICING_UNAVAILABLE"}

    def test_no_cost_is_absent_not_zero(self) -> None:
        assert "cost" not in self._fact(total_cost=None).as_row()

    def test_keys_are_exactly_the_strict_index_mapping(self) -> None:
        """A key outside the mapping is a REJECTED document, not an ignored field."""
        from shared_utilities.invocation import COST_KEYS
        from shared_utilities.invocation_index import (
            InvocationStreamNames,
            invocation_index_mapping,
        )

        mapping = invocation_index_mapping(InvocationStreamNames(prefix="ml-model-invocations"))
        mapped = mapping["mappings"]["properties"]["cost"]["properties"]
        assert set(mapped) == COST_KEYS

    def test_a_float_amount_or_stray_key_is_refused(self) -> None:
        import pytest

        with pytest.raises(ValueError, match="unknown cost keys"):
            InvocationFact.started(
                tenant_id="t",
                domain=InvocationDomain.MODELS,
                scope_id="m",
                source_service="svc",
                invocation_id="i",
                cost={"total_cost": "1", "status": "PRICED", "appliedRates": "{}"},
            )
        with pytest.raises(ValueError, match="decimal string"):
            InvocationFact.started(
                tenant_id="t",
                domain=InvocationDomain.MODELS,
                scope_id="m",
                source_service="svc",
                invocation_id="i",
                cost={"total_cost": "abc", "status": "PRICED"},
            )
