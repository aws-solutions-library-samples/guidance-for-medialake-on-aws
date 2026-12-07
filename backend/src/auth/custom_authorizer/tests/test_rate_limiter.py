"""Rate limiter behaviour.

The thing under test is that the limiter is shared, not per-container: the old
implementation was a no-op, so every documented limit in this authorizer enforced
nothing. These tests pin the four decisions that matter — counting is atomic and
cross-invocation, the window rolls, a limiter outage allows traffic rather than
denying it, and principals of different types cannot share a bucket.
"""

from __future__ import annotations

import os
import re
import sys
from pathlib import Path
from unittest.mock import patch

import pytest
from botocore.exceptions import ClientError

_AUTHZ = Path(__file__).resolve().parents[1]
if str(_AUTHZ) not in sys.path:
    sys.path.insert(0, str(_AUTHZ))

import rate_limiter  # noqa: E402


class _FakeTable:
    """Counts per key the way DynamoDB's atomic ADD does."""

    def __init__(self, fail: bool = False):
        self.counts: dict[str, int] = {}
        self.fail = fail
        self.calls = 0

    def update_item(self, **kwargs):
        self.calls += 1
        if self.fail:
            raise RuntimeError("DynamoDB unavailable")
        pk = kwargs["Key"]["PK"]
        current = self.counts.get(pk, 0)
        quota = kwargs["ExpressionAttributeValues"][":quota"]
        if current >= quota:
            raise ClientError(
                {"Error": {"Code": "ConditionalCheckFailedException", "Message": "full"}},
                "UpdateItem",
            )
        self.counts[pk] = current + 1
        return {"Attributes": {"count": self.counts[pk]}}


@pytest.fixture(autouse=True)
def _reset():
    """Reset limiter state, and meter by default in this module.

    Metering is OFF by default in configuration, so these tests enable it
    explicitly — otherwise every counting assertion would pass trivially by never
    counting anything. ``TestEnvironmentSwitch`` overrides this per test to cover
    the default and the switch itself.
    """
    rate_limiter.reset_for_tests()
    with patch.dict(os.environ, {"RATE_LIMITING_ENABLED": "true"}):
        yield
    rate_limiter.reset_for_tests()


def _with_table(table):
    return patch.object(rate_limiter, "_get_table", return_value=table)


class TestCounting:
    def test_allows_up_to_the_limit_then_denies(self):
        table = _FakeTable()
        with _with_table(table):
            results = [rate_limiter.check("user:u1", 3)[0] for _ in range(5)]
        assert results == [True, True, True, False, False]

    def test_count_is_reported_so_overage_is_visible(self):
        table = _FakeTable()
        with _with_table(table):
            for _ in range(4):
                allowed, count = rate_limiter.check("user:u1", 2)
        assert (allowed, count) == (False, 3)
        assert sum(table.counts.values()) == 2, "denied traffic must not keep heating the key"

    def test_state_is_shared_across_invocations(self):
        """The point of the table: separate calls share one counter.

        A per-container counter would return 1 every time here, which is exactly
        how the previous no-op let a burst through.
        """
        table = _FakeTable()
        with _with_table(table):
            first = rate_limiter.check("user:u1", 10)[1]
            second = rate_limiter.check("user:u1", 10)[1]
        assert (first, second) == (1, 2)


class TestHighVolumeSharding:
    def test_500k_limit_is_spread_below_the_hot_partition_target(self):
        shards = rate_limiter._shard_count(500_000)
        quotas = [rate_limiter._shard_limit(500_000, shards, i) for i in range(shards)]
        assert shards > 1
        assert sum(quotas) == 500_000
        assert max(quotas) <= rate_limiter._TARGET_REQUESTS_PER_SHARD_PER_MINUTE

    def test_a_full_first_shard_spills_to_the_next(self):
        table = _FakeTable()
        limit = rate_limiter._TARGET_REQUESTS_PER_SHARD_PER_MINUTE + 1
        shards = rate_limiter._shard_count(limit)
        first_quota = rate_limiter._shard_limit(limit, shards, 0)
        window = rate_limiter._window_id(1000.0)
        table.counts[f"RATE#iam:svc#{window}#S0"] = first_quota

        with (
            _with_table(table),
            patch.object(rate_limiter.time, "time", return_value=1000.0),
            patch.object(rate_limiter, "_shard_order", return_value=[0, 1]),
        ):
            assert rate_limiter.check("iam:svc", limit)[0] is True
        assert table.counts[f"RATE#iam:svc#{window}#S1"] == 1

    def test_sharding_never_admits_more_than_the_limit(self):
        """The direction that matters: sharding must not raise the ceiling.

        Per-shard quotas sum to the limit, so however few shards a request probes,
        the total admitted stays within it. A rounding bug that rounded every shard
        up would show here as over-admission.
        """
        limit = 10
        table = _FakeTable()
        with (
            _with_table(table),
            patch.object(rate_limiter, "_TARGET_REQUESTS_PER_SHARD_PER_MINUTE", 3),
        ):
            shard_count = rate_limiter._shard_count(limit)
            assert shard_count > rate_limiter._MAX_SHARD_PROBES, "must exercise a capped probe"
            outcomes = [rate_limiter.check("iam:svc", limit)[0] for _ in range(limit * 5)]

        assert sum(outcomes) <= limit
        assert sum(table.counts.values()) == sum(outcomes), "every admission is counted"
        # No shard is ever pushed past its own quota.
        for shard in range(shard_count):
            quota = rate_limiter._shard_limit(limit, shard_count, shard)
            key = next((k for k in table.counts if k.endswith(f"#S{shard}")), None)
            if key is not None:
                assert table.counts[key] <= quota

    def test_a_capped_probe_can_deny_while_another_shard_still_has_room(self):
        """The cost of bounding the probe, stated explicitly.

        Near saturation a denial no longer proves the principal is globally out of
        capacity — only that the shards it happened to try were full. This is the
        deliberate trade for bounded per-request work, and it is safe because it
        only ever withholds admissions.
        """
        limit = 12
        table = _FakeTable()
        window = rate_limiter._window_id(1000.0)
        probed = list(range(rate_limiter._MAX_SHARD_PROBES))

        with (
            _with_table(table),
            patch.object(rate_limiter, "_TARGET_REQUESTS_PER_SHARD_PER_MINUTE", 3),
            patch.object(rate_limiter.time, "time", return_value=1000.0),
            patch.object(rate_limiter, "_shard_order", return_value=probed),
        ):
            shard_count = rate_limiter._shard_count(limit)
            assert shard_count > len(probed)
            for shard in probed:
                table.counts[f"RATE#iam:svc#{window}#S{shard}"] = rate_limiter._shard_limit(
                    limit, shard_count, shard
                )

            allowed, _count = rate_limiter.check("iam:svc", limit)

        assert allowed is False
        # An unprobed shard demonstrably still had capacity.
        unprobed = f"RATE#iam:svc#{window}#S{shard_count - 1}"
        assert unprobed not in table.counts

    def test_a_request_probes_a_bounded_number_of_shards(self):
        """Cost and latency must not scale with the limit.

        Probing every shard would make an over-limit caller pay one conditional
        write per shard per request; at the 500,000/min ceiling that is 17.
        """
        limit = 500_000
        table = _FakeTable()
        shard_count = rate_limiter._shard_count(limit)
        assert shard_count > rate_limiter._MAX_SHARD_PROBES

        window = rate_limiter._window_id(1000.0)
        for shard in range(shard_count):
            table.counts[f"RATE#iam:svc#{window}#S{shard}"] = rate_limiter._shard_limit(
                limit, shard_count, shard
            )

        with _with_table(table), patch.object(rate_limiter.time, "time", return_value=1000.0):
            allowed, count = rate_limiter.check("iam:svc", limit)

        assert (allowed, count) == (False, limit + 1)
        assert table.calls == rate_limiter._MAX_SHARD_PROBES, (
            f"a fully saturated principal must cost at most "
            f"{rate_limiter._MAX_SHARD_PROBES} writes, not {shard_count}"
        )

    def test_the_limit_is_exact_when_probes_cover_every_shard(self):
        """With shard_count <= the probe cap there is no utilization trade at all."""
        table = _FakeTable()
        with (
            _with_table(table),
            patch.object(rate_limiter, "_TARGET_REQUESTS_PER_SHARD_PER_MINUTE", 2),
        ):
            limit = 2 * rate_limiter._MAX_SHARD_PROBES
            assert rate_limiter._shard_count(limit) == rate_limiter._MAX_SHARD_PROBES
            outcomes = [rate_limiter.check("iam:svc", limit)[0] for _ in range(limit * 2)]

        assert sum(outcomes) == limit

    def test_the_probe_order_is_capped_but_still_randomly_offset(self):
        order = rate_limiter._shard_order(17)
        assert len(order) == rate_limiter._MAX_SHARD_PROBES
        assert len(set(order)) == len(order), "a request must not probe one shard twice"
        # Contiguous rotation from the random start, so a full shard spills to a neighbour.
        assert order == [(order[0] + offset) % 17 for offset in range(len(order))]


class TestEnvironmentSwitch:
    """``api.rate_limiting_enabled`` gates metering, and it is OFF by default.

    Metering is a capacity backstop against runaway callers, not part of the
    security boundary, so an environment opts in once its traffic is understood.
    The default is asserted at every layer that has one — config model, CDK prop
    and this runtime check — because two layers disagreeing is how a switch ends
    up meaning different things in different places.
    """

    def test_absent_switch_means_disabled(self):
        """Matches the configuration default; no counting, no writes."""
        table = _FakeTable()
        env = {k: v for k, v in os.environ.items() if k != "RATE_LIMITING_ENABLED"}
        with _with_table(table), patch.dict(os.environ, env, clear=True):
            for _ in range(50):
                assert rate_limiter.check("user:u1", 1) == (True, 0)
        assert table.calls == 0, "a disabled limiter must issue no writes at all"

    def test_explicit_false_is_disabled(self):
        table = _FakeTable()
        with _with_table(table), patch.dict(os.environ, {"RATE_LIMITING_ENABLED": "false"}):
            for _ in range(50):
                assert rate_limiter.check("user:u1", 1) == (True, 0)
        assert table.calls == 0

    def test_explicit_true_meters(self):
        table = _FakeTable()
        with _with_table(table), patch.dict(os.environ, {"RATE_LIMITING_ENABLED": "true"}):
            assert rate_limiter.check("user:u1", 1)[0] is True
            assert rate_limiter.check("user:u1", 1)[0] is False

    @pytest.mark.parametrize("value", ["true", "TRUE", " True ", "1", "yes"])
    def test_truthy_spellings_enable_metering(self, value):
        table = _FakeTable()
        with _with_table(table), patch.dict(os.environ, {"RATE_LIMITING_ENABLED": value}):
            assert rate_limiter.check("user:u1", 1)[0] is True
            assert rate_limiter.check("user:u1", 1)[0] is False

    @pytest.mark.parametrize("value", ["", "false", "0", "no", "enabled", "tru"])
    def test_anything_else_leaves_metering_off(self, value):
        """Only an explicit truthy value opts in — a typo does not silently meter.

        Erring towards off matches the documented default: a mistyped value that
        started throttling traffic would be a worse surprise than one that left
        the backstop dormant.
        """
        table = _FakeTable()
        with _with_table(table), patch.dict(os.environ, {"RATE_LIMITING_ENABLED": value}):
            assert rate_limiter.check("user:u1", 1) == (True, 0)
        assert table.calls == 0

    def test_a_disabled_limiter_never_raises_rate_limit_error(self):
        """The strategy seam must admit traffic, not just the counter."""
        from models import AuthStrategy
        from strategies.base import BaseAuthStrategy

        class _S(BaseAuthStrategy):
            def __init__(self):
                super().__init__(AuthStrategy.JWT)

            async def authenticate(self, headers, **kwargs):  # pragma: no cover
                raise NotImplementedError

            def can_handle(self, headers):  # pragma: no cover
                return True

        table = _FakeTable()
        strategy = _S()
        with _with_table(table), patch.dict(os.environ, {"RATE_LIMITING_ENABLED": "false"}):
            for _ in range(10):
                strategy._validate_rate_limit("u1", {"requestsPerMinute": 1})
        assert table.calls == 0


class TestWindowing:
    def test_a_new_window_starts_a_new_counter(self):
        table = _FakeTable()
        with _with_table(table):
            with patch.object(rate_limiter.time, "time", return_value=1000.0):
                assert rate_limiter.check("user:u1", 1)[0] is True
                assert rate_limiter.check("user:u1", 1)[0] is False
            # +60s → next window
            with patch.object(rate_limiter.time, "time", return_value=1060.0):
                assert rate_limiter.check("user:u1", 1)[0] is True

    def test_window_id_changes_exactly_on_the_boundary(self):
        assert rate_limiter._window_id(59.9) == rate_limiter._window_id(0.0)
        assert rate_limiter._window_id(60.0) != rate_limiter._window_id(59.9)

    def test_ttl_outlives_the_window(self):
        """TTL must not reclaim a counter that is still being written to."""
        table = _FakeTable()
        with _with_table(table), patch.object(rate_limiter.time, "time", return_value=1000.0):
            rate_limiter.check("user:u1", 5)
        assert rate_limiter._TTL_SLACK_SECONDS > rate_limiter.WINDOW_SECONDS


class TestFailsOpen:
    def test_dynamodb_failure_allows_the_request(self):
        """A limiter outage must not become a platform outage.

        This is deliberately the opposite of the rest of the authorizer, which
        fails closed. Rate limiting protects capacity; it is not an authorization
        decision, and the caller has already been authenticated and authorized.
        """
        table = _FakeTable(fail=True)
        with _with_table(table):
            assert rate_limiter.check("user:u1", 1) == (True, 0)

    def test_unconfigured_table_allows_and_warns_once(self):
        with patch.object(rate_limiter, "_get_table", return_value=None):
            assert rate_limiter.check("user:u1", 1) == (True, 0)
            assert rate_limiter.check("user:u1", 1) == (True, 0)

    def test_non_positive_limit_is_unlimited_not_zero(self):
        """A bad config value must not deny all traffic."""
        table = _FakeTable()
        with _with_table(table):
            assert rate_limiter.check("user:u1", 0) == (True, 0)
            assert rate_limiter.check("user:u1", -5) == (True, 0)
        assert table.calls == 0, "must not even touch the table on a bad limit"


class TestPrincipalIsolation:
    def test_different_principals_do_not_share_a_counter(self):
        table = _FakeTable()
        with _with_table(table):
            rate_limiter.check("user:u1", 1)
            allowed, _ = rate_limiter.check("user:u2", 1)
        assert allowed is True

    def test_same_id_under_different_strategies_is_separate(self):
        """A user sub and a service id with the same string have different limits.

        Sharing one bucket would meter one against the other's limit, so the
        caller namespaces by strategy — this pins that they stay distinct.
        """
        table = _FakeTable()
        with _with_table(table):
            rate_limiter.check("jwt:same-id", 1)
            allowed, _ = rate_limiter.check("iam:same-id", 1)
        assert allowed is True


class TestConfiguredLimits:
    """Pin the per-strategy limits.

    They are literals in the strategy files, so nothing otherwise stops one being
    edited to a value nobody intended. This test is the record of what was chosen:
    change the numbers here deliberately, together with the strategy.

    Read them off the real call by capturing what each strategy passes, rather than
    re-asserting a constant — a duplicated constant would pass while the strategy
    sent something else entirely.
    """

    @staticmethod
    def _strategy_dir():
        import strategies.base as base_mod

        return Path(base_mod.__file__).parent

    @staticmethod
    def _limit_for(filename: str, arg_name: str) -> int:
        """Read the limit a strategy actually passes, from its source.

        Source-read rather than importing the strategy: JWTStrategy needs PyJWT,
        which is in the authorizer's own bundle and not the backend venv, so
        importing it here would make this test fail for an unrelated reason.
        """
        import strategies.base as base_mod

        src = (Path(base_mod.__file__).parent / filename).read_text()
        m = re.search(
            rf'_validate_rate_limit\(\s*{arg_name},\s*\{{"requestsPerMinute": (\d+)\}}', src
        )
        assert m, f"no _validate_rate_limit({arg_name}, ...) call found in {filename}"
        return int(m.group(1))

    def test_jwt_meters_users_at_1000_per_minute(self):
        assert self._limit_for("jwt_strategy.py", "user_id") == 1000

    def test_iam_meters_services_at_500000_per_minute(self):
        """Deliberately permissive, but enforced across partition-key shards."""
        assert self._limit_for("iam_strategy.py", "service_id") == 500000

    def test_api_key_falls_back_to_100_when_the_record_sets_none(self):
        """The API-key limit is per-key; this pins only the fallback."""
        src = (self._strategy_dir() / "api_key_strategy.py").read_text()
        assert 'or {"requestsPerMinute": 100}' in src

    def test_the_service_limit_exceeds_the_user_limit(self):
        """One service id covers ALL calls from that service.

        The pipelines deploy worker fans out across many node Lambdas that all
        identify as one service, so a service must be allowed more than a single
        human. If these ever invert, a routine deploy starts throttling itself.
        """
        jwt_limit = self._limit_for("jwt_strategy.py", "user_id")
        iam_limit = self._limit_for("iam_strategy.py", "service_id")
        assert iam_limit > jwt_limit, f"service {iam_limit} must exceed user {jwt_limit}"


class TestStrategyIntegration:
    def test_base_strategy_raises_rate_limit_error_when_over(self):
        from models import AuthStrategy, RateLimitError
        from strategies.base import BaseAuthStrategy

        class _S(BaseAuthStrategy):
            def __init__(self):
                super().__init__(AuthStrategy.JWT)

            async def authenticate(self, headers, **kwargs):  # pragma: no cover
                raise NotImplementedError

            def can_handle(self, headers):  # pragma: no cover
                return True

        table = _FakeTable()
        s = _S()
        with _with_table(table):
            s._validate_rate_limit("u1", {"requestsPerMinute": 1})  # first is fine
            with pytest.raises(RateLimitError) as exc:
                s._validate_rate_limit("u1", {"requestsPerMinute": 1})
        assert exc.value.retry_after == rate_limiter.WINDOW_SECONDS

    def test_strategy_namespaces_the_principal(self):
        """The key must carry the strategy so buckets cannot collide."""
        from models import AuthStrategy
        from strategies.base import BaseAuthStrategy

        class _S(BaseAuthStrategy):
            def __init__(self):
                super().__init__(AuthStrategy.API_KEY)

            async def authenticate(self, headers, **kwargs):  # pragma: no cover
                raise NotImplementedError

            def can_handle(self, headers):  # pragma: no cover
                return True

        table = _FakeTable()
        with _with_table(table):
            _S()._validate_rate_limit("k1", {"requestsPerMinute": 10})
        assert any("api_key:k1" in pk for pk in table.counts), table.counts
