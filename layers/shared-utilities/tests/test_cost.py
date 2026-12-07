"""Tests for the cost fact contract and rate application.

These pin the three properties the cross-domain merge depends on: Decimal-only
arithmetic, deterministic fact ids, and a status that distinguishes "free" from
"unpriceable". Everything else about cost accounting can be rebuilt; if one of
these breaks, the conformed view silently produces wrong money.
"""

from __future__ import annotations

from decimal import Decimal

import pytest
from hypothesis import given
from hypothesis import strategies as st
from shared_utilities.cost import (
    COST_FACT_SCHEMA_VERSION,
    ComputeRate,
    CostDimension,
    CostFact,
    CostStatus,
    MediaRate,
    TokenRate,
    UnitRate,
    apply_compute_rate,
    apply_media_rate,
    apply_token_rate,
    apply_unit_rate,
    make_fact_id,
    to_decimal,
)

CLAUDE = TokenRate(
    input_per_1k="0.003",
    output_per_1k="0.015",
    rate_version="2026-08-01#1",
    effective_from="2026-08-01T00:00:00Z",
)

# AgentCore Runtime published rates.
RUNTIME = ComputeRate(
    per_vcpu_hour="0.0895",
    per_gb_hour="0.00945",
    rate_version="2026-08-01#1",
    effective_from="2026-08-01T00:00:00Z",
)

MEMORY_EVENTS = UnitRate(
    per_1k="0.25",
    rate_version="2026-08-01#1",
    effective_from="2026-08-01T00:00:00Z",
)

CTX = {"agent_id": "a-1", "session_id": "s-1", "turn_id": "3"}


class TestNoFloatEverReachesMoney:
    def test_rate_strings_are_exact(self) -> None:
        """0.003 as a float is 0.00299999999999999988897769753748..."""
        assert CLAUDE.input_per_1k == Decimal("0.003")
        assert TokenRate(input_per_1k=0.003, rate_version="v", effective_from="d").input_per_1k == (
            Decimal("0.003")
        )

    def test_bool_is_rejected(self) -> None:
        """bool is an int subclass, so a stray flag would silently price as 1/0."""
        with pytest.raises(TypeError):
            to_decimal(True)

    def test_garbage_string_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="not a numeric string"):
            to_decimal("free")

    def test_amount_is_decimal_not_float(self) -> None:
        assert isinstance(apply_token_rate(1000, 1000, CLAUDE), Decimal)


class TestTokenRate:
    def test_the_verified_real_world_turn(self) -> None:
        """18459 in / 666 out — the counts verified against Bedrock's own
        InputTokenCount / OutputTokenCount metrics on a real chat turn."""
        # 18.459 * 0.003 + 0.666 * 0.015 = 0.055377 + 0.00999
        assert apply_token_rate(18459, 666, CLAUDE) == Decimal("0.065367000000")

    def test_zero_usage_is_zero_not_unpriceable(self) -> None:
        assert apply_token_rate(0, 0, CLAUDE) == Decimal(0)

    def test_a_single_token_does_not_round_to_zero(self) -> None:
        """Rounding to cents here would floor almost every fact to zero and lose
        the sum. This is why storage precision is 12 places."""
        assert apply_token_rate(1, 0, CLAUDE) == Decimal("0.000003000000")
        assert apply_token_rate(1, 0, CLAUDE) > 0

    def test_negative_usage_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="input_tokens must be non-negative"):
            apply_token_rate(-1, 0, CLAUDE)

    @given(
        input_tokens=st.integers(min_value=0, max_value=10_000_000),
        output_tokens=st.integers(min_value=0, max_value=10_000_000),
    )
    def test_additivity(self, input_tokens: int, output_tokens: int) -> None:
        """Splitting a turn's tokens across two facts must sum to pricing them
        together. Cross-domain sums rely on this; float arithmetic breaks it."""
        together = apply_token_rate(input_tokens, output_tokens, CLAUDE)
        apart = apply_token_rate(input_tokens, 0, CLAUDE) + apply_token_rate(
            0, output_tokens, CLAUDE
        )
        assert together == apart


class TestComputeRate:
    def test_seconds_are_converted_to_hours(self) -> None:
        """One vCPU-hour and one GB-hour, expressed in seconds."""
        assert apply_compute_rate(3600, 3600, RUNTIME) == Decimal("0.098950000000")

    def test_a_five_second_turn(self) -> None:
        """1 vCPU x 5s + 0.5 GB x 5s = 5 vcpu-seconds, 2.5 gb-seconds."""
        amount = apply_compute_rate(5, "2.5", RUNTIME)
        assert amount == Decimal("0.000130868056")

    def test_fractional_seconds(self) -> None:
        assert apply_compute_rate("0.5", "0.25", RUNTIME) > 0

    def test_negative_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="gb_seconds must be non-negative"):
            apply_compute_rate(1, -1, RUNTIME)


class TestUnitRate:
    def test_per_thousand(self) -> None:
        assert apply_unit_rate(1000, MEMORY_EVENTS) == Decimal("0.250000000000")

    def test_one_event(self) -> None:
        assert apply_unit_rate(1, MEMORY_EVENTS) == Decimal("0.000250000000")

    def test_zero(self) -> None:
        assert apply_unit_rate(0, MEMORY_EVENTS) == Decimal(0)


class TestFactIdDeterminism:
    def test_same_work_yields_same_id(self) -> None:
        """The property the whole merge rests on: two domains recording the same
        turn produce one id, so the union deduplicates instead of double
        counting."""
        a = make_fact_id(
            tenant_id="t-1", work_id="s-1", dimension=CostDimension.MODEL_TOKENS, unit_id="3"
        )
        b = make_fact_id(
            tenant_id="t-1", work_id="s-1", dimension=CostDimension.MODEL_TOKENS, unit_id="3"
        )
        assert a == b

    def test_dimension_separates_facts_for_one_turn(self) -> None:
        """One turn bills tokens AND runtime; they must not collide."""
        tokens = make_fact_id(
            tenant_id="t-1", work_id="s-1", dimension=CostDimension.MODEL_TOKENS, unit_id="3"
        )
        runtime = make_fact_id(
            tenant_id="t-1", work_id="s-1", dimension=CostDimension.AGENTCORE_RUNTIME, unit_id="3"
        )
        assert tokens != runtime

    def test_tenants_cannot_collide(self) -> None:
        a = make_fact_id(tenant_id="t-1", work_id="s-1", dimension=CostDimension.MODEL_TOKENS)
        b = make_fact_id(tenant_id="t-2", work_id="s-1", dimension=CostDimension.MODEL_TOKENS)
        assert a != b

    def test_field_boundaries_are_unambiguous(self) -> None:
        """Naive concatenation makes ("ab","c") and ("a","bc") hash alike."""
        a = make_fact_id(tenant_id="ab", work_id="c", dimension=CostDimension.MODEL_TOKENS)
        b = make_fact_id(tenant_id="a", work_id="bc", dimension=CostDimension.MODEL_TOKENS)
        assert a != b

    def test_turns_are_distinct(self) -> None:
        first = make_fact_id(
            tenant_id="t-1", work_id="s-1", dimension=CostDimension.MODEL_TOKENS, unit_id="1"
        )
        second = make_fact_id(
            tenant_id="t-1", work_id="s-1", dimension=CostDimension.MODEL_TOKENS, unit_id="2"
        )
        assert first != second

    def test_missing_identifiers_are_rejected(self) -> None:
        with pytest.raises(ValueError, match="tenant_id is required"):
            make_fact_id(tenant_id="", work_id="s-1", dimension=CostDimension.MODEL_TOKENS)
        with pytest.raises(ValueError, match="work_id is required"):
            make_fact_id(tenant_id="t-1", work_id="", dimension=CostDimension.MODEL_TOKENS)


class TestPricedFact:
    def _fact(self, **overrides) -> CostFact:
        kwargs = dict(
            tenant_id="t-1",
            dimension=CostDimension.MODEL_TOKENS,
            source_service="agents-runtime",
            provider="bedrock",
            resource_id="anthropic.claude-sonnet-4-5-20250929-v1:0",
            region="us-east-1",
            quantity={"input_tokens": 18459, "output_tokens": 666},
            amount=apply_token_rate(18459, 666, CLAUDE),
            rate=CLAUDE,
            caller_context=CTX,
        )
        kwargs.update(overrides)
        return CostFact.priced(**kwargs)

    def test_rate_is_pinned(self) -> None:
        """So a later price change cannot rewrite history, and any number can be
        explained after the fact."""
        assert self._fact().rate_ref == {
            "rate_version": "2026-08-01#1",
            "effective_from": "2026-08-01T00:00:00Z",
        }

    def test_id_derives_from_the_session_and_turn(self) -> None:
        assert self._fact().fact_id == make_fact_id(
            tenant_id="t-1", work_id="s-1", dimension=CostDimension.MODEL_TOKENS, unit_id="3"
        )

    def test_item_carries_no_floats(self) -> None:
        item = self._fact().to_item()
        assert isinstance(item["cost"]["amount"], Decimal)
        assert item["cost"]["status"] == "PRICED"
        assert item["schema_version"] == COST_FACT_SCHEMA_VERSION

    def test_event_detail_stringifies_the_amount(self) -> None:
        """json.dumps on a float is where precision dies."""
        detail = self._fact().to_event_detail()
        assert detail["cost"]["amount"] == "0.065367000000"
        assert isinstance(detail["cost"]["amount"], str)

    def test_wrong_quantity_shape_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="requires quantity keys"):
            self._fact(quantity={"tokens": 5})

    def test_unknown_caller_context_key_is_rejected(self) -> None:
        """A typo here silently attributes spend to nothing."""
        with pytest.raises(ValueError, match="unknown caller_context keys"):
            self._fact(caller_context={"agentId": "a-1", "session_id": "s-1"})

    def test_invocation_id_is_an_accepted_attribution_key(self) -> None:
        """The reverse of the invocation record's ``cost_fact_ids``.

        It is on the whitelist because the warm OpenSearch mapping is
        ``dynamic: strict`` and the archiver flattens a fixed column set — so an
        attribution key that is not declared in all three places is not silently
        dropped, it makes the write FAIL. Adding it here without the other two is
        what produced an HTTP 400 that cost a turn its spend record.
        """
        fact = self._fact(
            caller_context={"agent_id": "a-1", "session_id": "s-1", "invocation_id": "inv_1"}
        )
        assert fact.to_item()["caller_context"]["invocation_id"] == "inv_1"

    def test_tenant_is_required(self) -> None:
        with pytest.raises(ValueError, match="tenant_id is required"):
            self._fact(tenant_id="")

    def test_source_service_is_required(self) -> None:
        with pytest.raises(ValueError, match="source_service is required"):
            self._fact(source_service="")

    def test_undeducible_work_id_is_an_error_not_a_random_id(self) -> None:
        """Falling back to a uuid would make every retry look like a new charge."""
        with pytest.raises(ValueError, match="cannot derive work_id"):
            self._fact(caller_context={"agent_id": "a-1"})

    def test_pipeline_context_uses_the_execution_as_the_work_id(self) -> None:
        fact = CostFact.priced(
            tenant_id="t-1",
            dimension=CostDimension.MODEL_TOKENS,
            source_service="pipeline-node",
            provider="bedrock",
            resource_id="amazon.nova-lite-v1:0",
            region="us-east-1",
            quantity={"input_tokens": 10, "output_tokens": 5},
            amount=Decimal("0.001"),
            rate=CLAUDE,
            caller_context={"pipeline_id": "p-1", "node_id": "n-1", "execution_id": "e-1"},
        )
        assert fact.fact_id == make_fact_id(
            tenant_id="t-1", work_id="e-1", dimension=CostDimension.MODEL_TOKENS
        )


class TestUnpriceableIsNotFree:
    def _unpriced(self, **overrides) -> CostFact:
        kwargs = dict(
            tenant_id="t-1",
            dimension=CostDimension.MODEL_TOKENS,
            source_service="agents-runtime",
            provider="bedrock",
            resource_id="some.unlisted-model",
            region="eu-west-1",
            quantity={"input_tokens": 100, "output_tokens": 50},
            caller_context=CTX,
        )
        kwargs.update(overrides)
        return CostFact.unpriced(**kwargs)

    def test_status_distinguishes_it_from_zero_cost(self) -> None:
        """ "We spent nothing" and "we could not price it" must never be the same
        value downstream."""
        fact = self._unpriced()
        assert fact.status is CostStatus.PRICING_UNAVAILABLE
        assert fact.amount is None

    def test_the_quantity_is_still_recorded(self) -> None:
        """A turn that happened must not vanish because a rate was missing."""
        assert self._unpriced().quantity == {"input_tokens": 100, "output_tokens": 50}

    def test_stale_rate_is_its_own_status(self) -> None:
        assert self._unpriced(status=CostStatus.RATE_STALE).status is CostStatus.RATE_STALE

    def test_no_rate_is_pinned(self) -> None:
        assert self._unpriced().rate_ref is None

    def test_priced_status_is_rejected_here(self) -> None:
        with pytest.raises(ValueError, match=r"use CostFact\.priced"):
            self._unpriced(status=CostStatus.PRICED)

    def test_a_priced_fact_cannot_omit_its_amount(self) -> None:
        with pytest.raises(ValueError, match="must carry an amount"):
            CostFact(
                tenant_id="t-1",
                fact_id="f",
                occurred_at="2026-01-01T00:00:00Z",
                dimension=CostDimension.MODEL_TOKENS,
                source_service="s",
                provider="bedrock",
                resource_id="m",
                region="us-east-1",
                quantity={"input_tokens": 1, "output_tokens": 1},
                status=CostStatus.PRICED,
                amount=None,
                currency="USD",
                rate_ref={"rate_version": "v", "effective_from": "d"},
            )

    def test_an_unpriced_fact_cannot_smuggle_an_amount(self) -> None:
        with pytest.raises(ValueError, match="must not carry an amount"):
            CostFact(
                tenant_id="t-1",
                fact_id="f",
                occurred_at="2026-01-01T00:00:00Z",
                dimension=CostDimension.MODEL_TOKENS,
                source_service="s",
                provider="bedrock",
                resource_id="m",
                region="us-east-1",
                quantity={"input_tokens": 1, "output_tokens": 1},
                status=CostStatus.PRICING_UNAVAILABLE,
                amount=Decimal("1"),
                currency="USD",
            )


class TestEveryDimensionIsUsable:
    @pytest.mark.parametrize(
        ("dimension", "quantity"),
        [
            (CostDimension.MODEL_TOKENS, {"input_tokens": 1, "output_tokens": 1}),
            (CostDimension.MODEL_IMAGES, {"images": 2}),
            (CostDimension.MODEL_AUDIO, {"seconds": 90}),
            (CostDimension.MODEL_VIDEO, {"seconds": 12}),
            (CostDimension.MODEL_CHARACTERS, {"per_1k_units": 2500}),
            (CostDimension.MODEL_COMPUTE, {"seconds": 8}),
            (CostDimension.MODEL_REQUESTS, {"per_1k_units": 1}),
            (CostDimension.AGENTCORE_RUNTIME, {"vcpu_seconds": 5, "gb_seconds": 2}),
            (CostDimension.AGENTCORE_MEMORY_EVENTS, {"count": 3}),
            (CostDimension.AGENTCORE_MEMORY_RETRIEVALS, {"count": 3}),
            (CostDimension.AGENTCORE_MEMORY_STORAGE, {"count": 3}),
            (CostDimension.GATEWAY_INVOCATIONS, {"count": 3}),
            (CostDimension.GATEWAY_SEARCH, {"count": 3}),
            (CostDimension.GATEWAY_TOOL_INDEXING, {"count": 3}),
        ],
    )
    def test_dimension_round_trips(self, dimension: CostDimension, quantity: dict) -> None:
        """Every dimension must have a declared quantity shape, so the conformed
        view has a column for it."""
        fact = CostFact.unpriced(
            tenant_id="t-1",
            dimension=dimension,
            source_service="agents-runtime",
            provider="bedrock",
            resource_id="r",
            region="us-east-1",
            quantity=quantity,
            caller_context=CTX,
        )
        assert fact.to_item()["dimension"] == str(dimension)


class TestEntityIdsAreNotUnitsOfWork:
    """An entity id used as a work id collapses every turn onto one fact.

    ``agent_id`` / ``pipeline_id`` / ``node_id`` identify long-lived things. If
    one were accepted as the unit of work, two turns of the same agent would
    produce the same ``fact_id`` and the conformed view would deduplicate away
    all but one turn's spend — silent under-reporting, which is worse than an
    error.
    """

    @pytest.mark.parametrize("key", ["agent_id", "pipeline_id", "node_id"])
    def test_entity_id_alone_cannot_derive_a_work_id(self, key: str) -> None:
        with pytest.raises(ValueError, match="cannot derive work_id"):
            CostFact.unpriced(
                tenant_id="t-1",
                dimension=CostDimension.GATEWAY_INVOCATIONS,
                source_service="agents-runtime",
                provider="bedrock",
                resource_id="r",
                region="us-east-1",
                quantity={"count": 1},
                caller_context={key: "x-1"},
            )

    def test_two_turns_of_one_agent_stay_distinct(self) -> None:
        ids = {
            CostFact.unpriced(
                tenant_id="t-1",
                dimension=CostDimension.MODEL_TOKENS,
                source_service="agents-runtime",
                provider="bedrock",
                resource_id="r",
                region="us-east-1",
                quantity={"input_tokens": 1, "output_tokens": 1},
                caller_context={"agent_id": "a-1", "session_id": "s-1", "turn_id": turn},
            ).fact_id
            for turn in ("1", "2")
        }
        assert len(ids) == 2

    def test_an_explicit_work_id_is_always_honoured(self) -> None:
        """The escape hatch for work that has neither a session nor an execution."""
        fact = CostFact.unpriced(
            tenant_id="t-1",
            dimension=CostDimension.GATEWAY_TOOL_INDEXING,
            source_service="agents-runtime",
            provider="bedrock",
            resource_id="r",
            region="us-east-1",
            quantity={"count": 10},
            caller_context={"agent_id": "a-1"},
            work_id="indexing-2026-08-11",
        )
        assert fact.fact_id == make_fact_id(
            tenant_id="t-1",
            work_id="indexing-2026-08-11",
            dimension=CostDimension.GATEWAY_TOOL_INDEXING,
        )


class TestCachedTokensArePricedAtTheirOwnRate:
    """Cache reads and writes are separate rates, not a fraction of input.

    Bedrock reports them separately and prices them at roughly 0.1x and 1.25x of
    input. A formula over two token counts forces a caller to drop them, which
    under-reports exactly the prompts caching was meant to make cheaper.
    """

    RATE = TokenRate(
        input_per_1k="0.003",
        output_per_1k="0.015",
        cache_read_per_1k="0.0003",
        cache_write_per_1k="0.00375",
        rate_version="2026-08-01#1",
        effective_from="2026-08-01T00:00:00Z",
    )

    def test_sums_every_token_unit(self) -> None:
        amount = apply_token_rate(
            1000, 200, self.RATE, cache_read_tokens=10_000, cache_write_tokens=2000
        )
        # 0.003 + 0.003 + 0.003 + 0.0075
        assert amount == to_decimal("0.0165")

    def test_a_model_without_caching_is_unaffected(self) -> None:
        assert apply_token_rate(1000, 1000, CLAUDE) == to_decimal("0.018")

    def test_refuses_a_negative_cache_count(self) -> None:
        with pytest.raises(ValueError, match="cache_read_tokens"):
            apply_token_rate(1, 1, self.RATE, cache_read_tokens=-1)


class TestMediaRate:
    """Units a token count cannot express, priced at what the provider bills."""

    def test_prices_images_per_image(self) -> None:
        rate = MediaRate(per_image="0.04", rate_version="v1", effective_from="2026-01-01T00:00:00Z")
        assert apply_media_rate(rate, images=3) == to_decimal("0.12")

    def test_prices_duration_per_second(self) -> None:
        # Vendors quote per minute; the rate is stored per second so the consumer
        # never has to remember a factor of 60. A per-minute price that does not
        # divide evenly (0.065/60 repeats) loses a fraction of a micro-dollar per
        # minute, which is the deliberate trade: an exact per-minute rate that every
        # caller must convert is the version that gets converted twice or not at all.
        rate = MediaRate(
            per_second="0.0010833", rate_version="v1", effective_from="2026-01-01T00:00:00Z"
        )
        assert apply_media_rate(rate, seconds=60) == to_decimal("0.064998")
        assert apply_media_rate(rate, seconds=3600) == to_decimal("3.89988")

    def test_prices_per_thousand_units(self) -> None:
        # Characters and rerank queries are both published per 1,000.
        rate = MediaRate(per_1k="2.00", rate_version="v1", effective_from="2026-01-01T00:00:00Z")
        assert apply_media_rate(rate, per_1k_units=1) == to_decimal("0.002")

    def test_sums_units_that_co_occur(self) -> None:
        rate = MediaRate(
            per_image="0.01",
            per_megapixel="0.025",
            rate_version="v1",
            effective_from="2026-01-01T00:00:00Z",
        )
        assert apply_media_rate(rate, images=1, megapixels=2) == to_decimal("0.06")

    def test_an_unmeasured_unit_contributes_nothing(self) -> None:
        rate = MediaRate(per_image="0.04", rate_version="v1", effective_from="2026-01-01T00:00:00Z")
        assert apply_media_rate(rate, seconds=0) == to_decimal("0")

    def test_refuses_a_negative_quantity(self) -> None:
        rate = MediaRate(
            per_second="0.001",
            rate_version="v1",
            effective_from="2026-01-01T00:00:00Z",
        )
        with pytest.raises(ValueError, match="seconds"):
            apply_media_rate(rate, seconds=-30)

    def test_never_goes_through_a_float(self) -> None:
        # 0.1 + 0.2 as floats is 0.30000000000000004; money must not do that.
        rate = MediaRate(per_image=0.1, rate_version="v1", effective_from="2026-01-01T00:00:00Z")
        assert apply_media_rate(rate, images=3) == to_decimal("0.3")


class TestUnpublishedCacheRateIsNotZero:
    """Cached tokens with no published rate must not be charged at nothing.

    Defaulting an absent cache component to zero returns an amount that is too small
    and looks complete — the same failure the Models domain reports as UNPRICED_UNIT.
    """

    NO_CACHE_RATE = TokenRate(
        input_per_1k="0.003",
        output_per_1k="0.015",
        rate_version="2026-08-01#1",
        effective_from="2026-08-01T00:00:00Z",
    )

    def test_refuses_to_price_consumed_cache_tokens_with_no_rate(self) -> None:
        with pytest.raises(ValueError, match="cache_read_per_1k"):
            apply_token_rate(1000, 100, self.NO_CACHE_RATE, cache_read_tokens=50_000)

    def test_zero_cache_usage_is_unaffected(self) -> None:
        # A model without caching reports no cached tokens, and its cost is knowable.
        assert apply_token_rate(1000, 1000, self.NO_CACHE_RATE) == to_decimal("0.018")

    def test_a_published_zero_cache_rate_is_a_rate(self) -> None:
        free_cache = TokenRate(
            input_per_1k="0.003",
            output_per_1k="0.015",
            cache_read_per_1k="0",
            rate_version="v1",
            effective_from="2026-08-01T00:00:00Z",
        )
        assert apply_token_rate(0, 0, free_cache, cache_read_tokens=10_000) == to_decimal("0")


class TestImageFactsCarryTheBilledUnit:
    @pytest.mark.parametrize("quantity", [{"images": 2}, {"megapixels": 2.097}, {"steps": 30}])
    def test_any_image_billing_unit_is_accepted(self, quantity: dict) -> None:
        # An endpoint priced per megapixel reports megapixels, not an image count.
        fact = CostFact.unpriced(
            tenant_id="t-1",
            dimension=CostDimension.MODEL_IMAGES,
            source_service="models-api",
            provider="fal",
            resource_id="fal-ai/flux/dev",
            region="us-east-1",
            quantity=quantity,
            caller_context=CTX,
        )
        assert fact.to_item()["dimension"] == "model_images"

    def test_an_image_fact_with_no_billable_quantity_is_rejected(self) -> None:
        with pytest.raises(ValueError, match="model_images requires quantity keys"):
            CostFact.unpriced(
                tenant_id="t-1",
                dimension=CostDimension.MODEL_IMAGES,
                source_service="models-api",
                provider="fal",
                resource_id="x",
                region="us-east-1",
                quantity={"contextLength": 4096},
                caller_context=CTX,
            )
