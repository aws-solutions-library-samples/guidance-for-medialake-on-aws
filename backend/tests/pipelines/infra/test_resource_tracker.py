"""Property and unit tests for :mod:`infra.resource_tracker`.

Covers:
    * Every registered delete callback is invoked
    * Callbacks fire in reverse registration order
    * Empty tracker rollback is a no-op
    * Errors from individual callbacks do not
        abort the remaining rollbacks; failing ARNs are reported in the result
    * ``ResourceNotFoundException`` / ``NoSuchEntity``
        are treated as success
"""

from __future__ import annotations

import string
from typing import Any

from botocore.exceptions import ClientError
from hypothesis import given, settings
from hypothesis import strategies as st
from infra.resource_tracker import ResourceTracker

_ID_ALPHABET = string.ascii_letters + string.digits + "-_"
_arn_strategy = st.text(alphabet=_ID_ALPHABET, min_size=1, max_size=48)
_resource_type_strategy = st.sampled_from(
    ["lambda", "iam-role", "iam-policy", "sfn", "event-rule", "sqs", "scheduler"]
)


def _make_client_error(code: str) -> ClientError:
    """Construct a ``ClientError`` with the given AWS error code."""
    return ClientError(
        error_response={"Error": {"Code": code, "Message": f"{code} test"}},
        operation_name="Delete",
    )


class TestEmptyTracker:
    """empty tracker is safe to roll back."""

    def test_empty_rollback_returns_empty_list(self) -> None:
        """"""
        tracker = ResourceTracker()
        assert tracker.rollback_all() == []
        assert tracker.count == 0
        assert tracker.arns == []


class TestAllSucceeded:
    """every callback is invoked when none raise."""

    @settings(max_examples=100, deadline=None)
    @given(
        arns=st.lists(_arn_strategy, min_size=0, max_size=15, unique=True),
        resource_types=st.lists(_resource_type_strategy, min_size=0, max_size=15),
    )
    def test_every_callback_invoked_once(self, arns: list[str], resource_types: list[str]) -> None:
        """

        For any registered sequence, rolling back invokes every delete
        callback exactly once.
        """
        tracker = ResourceTracker()
        invocation_counts: dict[str, int] = {}

        def make_fn(arn: str) -> Any:
            def _delete(called_arn: str) -> None:
                assert called_arn == arn
                invocation_counts[arn] = invocation_counts.get(arn, 0) + 1

            return _delete

        for index, arn in enumerate(arns):
            resource_type = resource_types[index] if index < len(resource_types) else "lambda"
            tracker.track(resource_type, arn, make_fn(arn))

        failed = tracker.rollback_all()
        assert failed == []
        assert invocation_counts == dict.fromkeys(arns, 1)


class TestReverseOrder:
    """rollback order is strictly LIFO."""

    @settings(max_examples=100, deadline=None)
    @given(arns=st.lists(_arn_strategy, min_size=1, max_size=15, unique=True))
    def test_callbacks_invoked_in_reverse_registration_order(self, arns: list[str]) -> None:
        """"""
        tracker = ResourceTracker()
        invocation_order: list[str] = []

        def make_fn(_: str) -> Any:
            def _delete(called_arn: str) -> None:
                invocation_order.append(called_arn)

            return _delete

        for arn in arns:
            tracker.track("lambda", arn, make_fn(arn))

        tracker.rollback_all()
        assert invocation_order == list(reversed(arns))


class TestContinuesOnError:
    """a failing callback does not abort rollback."""

    @settings(max_examples=100, deadline=None)
    @given(
        specs=st.lists(
            st.tuples(_arn_strategy, st.booleans()),
            min_size=1,
            max_size=15,
            unique_by=lambda t: t[0],
        )
    )
    def test_every_callback_runs_even_when_some_raise(self, specs: list[tuple[str, bool]]) -> None:
        """

        Given a random mix of succeeding and failing callbacks, every
        callback is still invoked, and the returned failed-ARN list
        contains exactly the ARNs whose callback raised a non-suppressed
        exception.
        """
        tracker = ResourceTracker()
        invoked: list[str] = []
        expected_failing_arns: set[str] = set()

        def make_fn(arn: str, should_fail: bool) -> Any:
            def _delete(called_arn: str) -> None:
                invoked.append(called_arn)
                if should_fail:
                    raise RuntimeError(f"delete {arn} failed")

            return _delete

        for arn, should_fail in specs:
            tracker.track("lambda", arn, make_fn(arn, should_fail))
            if should_fail:
                expected_failing_arns.add(arn)

        failed = tracker.rollback_all()

        # Every registered callback runs exactly once.
        assert set(invoked) == {arn for arn, _ in specs}
        assert len(invoked) == len(specs)
        # Failed ARNs reported exactly match the ones that raised.
        assert set(failed) == expected_failing_arns


class TestAlreadyGoneSuppression:
    """``ResourceNotFoundException``/``NoSuchEntity`` are treated as success."""

    def test_resource_not_found_is_suppressed(self) -> None:
        tracker = ResourceTracker()
        invoked: list[str] = []

        def _delete_ok(arn: str) -> None:
            invoked.append(arn)

        def _delete_already_gone(arn: str) -> None:
            invoked.append(arn)
            raise _make_client_error("ResourceNotFoundException")

        tracker.track("lambda", "arn:ok", _delete_ok)
        tracker.track("lambda", "arn:gone", _delete_already_gone)

        failed = tracker.rollback_all()
        assert failed == []
        # Reverse order: arn:gone invoked first, arn:ok second.
        assert invoked == ["arn:gone", "arn:ok"]

    def test_no_such_entity_is_suppressed(self) -> None:
        """IAM's ``NoSuchEntity`` code is also treated as already deleted."""
        tracker = ResourceTracker()

        def _delete(arn: str) -> None:
            raise _make_client_error("NoSuchEntity")

        tracker.track("iam-role", "arn:gone", _delete)
        assert tracker.rollback_all() == []

    def test_other_client_errors_are_reported(self) -> None:
        """A non-suppressed ``ClientError`` is logged and listed as failed."""
        tracker = ResourceTracker()

        def _delete(arn: str) -> None:
            raise _make_client_error("AccessDeniedException")

        tracker.track("lambda", "arn:forbidden", _delete)
        assert tracker.rollback_all() == ["arn:forbidden"]


class TestTrackingProperties:
    """``count`` and ``arns`` reflect the registered sequence."""

    def test_count_and_arns_in_registration_order(self) -> None:
        tracker = ResourceTracker()
        assert tracker.count == 0
        assert tracker.arns == []

        def _noop(_: str) -> None:
            return None

        tracker.track("lambda", "arn:1", _noop)
        tracker.track("iam-role", "arn:2", _noop)

        assert tracker.count == 2
        # arns are in registration order, NOT reverse order.
        assert tracker.arns == ["arn:1", "arn:2"]
