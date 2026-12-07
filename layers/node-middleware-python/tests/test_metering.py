"""Usage metering — units are facts, prices are not this layer's business.

The invariants worth defending:

* The meter records UNITS and never money. If a price ever appeared here it would
  be frozen into an immutable row at write time, and a later rate correction
  could not reach it.
* A metering bug must never fail a step that did its actual work. Bad input is
  dropped, not raised on.
* A zero-quantity line is never recorded. "This service was used and cost
  nothing" is a different, wrong claim from "this service was not used".
* Repeat calls to the same service+unit+resource AGGREGATE, so a node calling a
  service in a loop produces one line instead of thousands.
* Compute is attributed by the middleware, not the handler — a node author who
  forgets to meter must not make their step look free.
"""

from __future__ import annotations

from medialake_node_core.context import NodeContext
from medialake_node_core.metering import (
    CostMeter,
    MeteredUnit,
    lambda_compute_meters,
)


class TestCostMeterRecording:
    def test_records_a_reported_unit(self):
        meter = CostMeter()
        meter.record("bedrock", "input-token", 1830, resource="claude")

        records = meter.records()
        assert len(records) == 1
        assert records[0].service == "bedrock"
        assert records[0].quantity == 1830
        assert records[0].resource == "claude"
        assert records[0].source == "reported"

    def test_aggregates_repeat_calls(self):
        meter = CostMeter()
        for _ in range(3):
            meter.record("bedrock", "input-token", 100, resource="claude")

        assert len(meter.records()) == 1
        assert meter.records()[0].quantity == 300

    def test_does_not_merge_different_resources(self):
        # Two models can differ in price by more than 10x, so summing their
        # tokens together would make the total unpriceable.
        meter = CostMeter()
        meter.record("bedrock", "input-token", 100, resource="model-a")
        meter.record("bedrock", "input-token", 100, resource="model-b")

        assert len(meter.records()) == 2

    def test_does_not_merge_different_units(self):
        meter = CostMeter()
        meter.record("bedrock", "input-token", 100)
        meter.record("bedrock", "output-token", 100)
        assert len(meter.records()) == 2

    def test_a_reported_number_stays_reported_after_aggregation(self):
        meter = CostMeter()
        meter.record("transcribe", "second", 10)
        meter.record_measured("transcribe", "second", 5)
        # The first record's provenance wins: the service told us 10, and mixing
        # in an estimate must not silently relabel the whole line as measured.
        assert meter.records()[0].source == "reported"
        assert meter.records()[0].quantity == 15


class TestCostMeterRejectsNonsense:
    def test_zero_quantity_records_nothing(self):
        meter = CostMeter()
        meter.record("bedrock", "input-token", 0)
        assert meter.records() == []

    def test_negative_quantity_records_nothing(self):
        meter = CostMeter()
        meter.record("bedrock", "input-token", -5)
        assert meter.records() == []

    def test_non_numeric_quantity_is_dropped_not_raised(self):
        meter = CostMeter()
        meter.record("bedrock", "input-token", "lots")  # type: ignore[arg-type]
        assert meter.records() == []

    def test_missing_service_or_unit_is_dropped(self):
        meter = CostMeter()
        meter.record("", "input-token", 5)
        meter.record("bedrock", "", 5)
        assert meter.records() == []

    def test_a_broken_logger_does_not_break_metering(self):
        class Exploding:
            def warning(self, *_args, **_kwargs):
                raise RuntimeError("logger down")

        meter = CostMeter(logger=Exploding())
        meter.record("", "input-token", 5)  # triggers the warning path
        meter.record("bedrock", "input-token", 5)
        assert len(meter.records()) == 1


class TestWireForm:
    def test_omits_an_absent_resource_rather_than_nulling_it(self):
        record = MeteredUnit(service="aws-lambda", unit="request", quantity=1).to_dict()
        assert "resource" not in record

    def test_carries_service_unit_quantity_and_source(self):
        record = MeteredUnit(
            service="bedrock", unit="input-token", quantity=12, resource="m", source="reported"
        ).to_dict()
        assert record == {
            "service": "bedrock",
            "unit": "input-token",
            "quantity": 12,
            "source": "reported",
            "resource": "m",
        }

    def test_never_carries_a_price(self):
        # Pricing is versioned read-path policy. A cost field here would freeze
        # an estimate into an immutable row.
        record = MeteredUnit(service="aws-lambda", unit="request", quantity=1).to_dict()
        assert not any("cost" in key or "price" in key for key in record)

    def test_empty_meter_produces_an_empty_wire_list(self):
        assert CostMeter().to_wire() == []


class TestLambdaComputeMeters:
    def test_derives_gb_seconds_and_one_request(self):
        meters = lambda_compute_meters(duration_ms=2000, memory_mb=1024)
        by_unit = {meter.unit: meter for meter in meters}
        assert by_unit["gb-second"].quantity == 2.0  # 1 GB × 2 s
        assert by_unit["request"].quantity == 1

    def test_scales_with_memory(self):
        half = lambda_compute_meters(duration_ms=1000, memory_mb=512)
        assert half[0].quantity == 0.5

    def test_is_marked_measured_not_reported(self):
        # It is derived from the handler's own wall clock, which excludes INIT and
        # so under-reports a cold start. Labelling it `measured` says exactly that.
        for meter in lambda_compute_meters(duration_ms=1000, memory_mb=1024):
            assert meter.source == "measured"

    def test_no_meters_without_a_duration(self):
        # A step reporting no time did not bill 0 GB-seconds — it billed an
        # unknown amount, and a fabricated zero would claim it was free.
        assert lambda_compute_meters(duration_ms=0, memory_mb=1024) == []

    def test_no_meters_without_a_known_memory_size(self):
        assert lambda_compute_meters(duration_ms=1000, memory_mb=0) == []

    def test_sub_millisecond_work_is_not_rounded_away(self):
        meters = lambda_compute_meters(duration_ms=0.5, memory_mb=128)
        assert meters[0].quantity > 0


class TestContextDefaultMeter:
    def test_a_context_built_outside_the_decorator_still_has_a_meter(self):
        # A handler under test calling ctx.cost.record(...) must exercise the same
        # path it will in production, not AttributeError on None.
        ctx = NodeContext(
            pipeline_id="p",
            execution_id="e",
            correlation_id="c",
            tenant_id="t",
            node_id="n",
            instance_id="i",
            version="1.0.0",
        )
        ctx.cost.record("bedrock", "input-token", 5)
        assert ctx.cost.records()[0].quantity == 5

    def test_each_context_gets_its_own_meter(self):
        # A shared default would leak one run's usage into another's row.
        first = NodeContext(
            pipeline_id="p",
            execution_id="e",
            correlation_id="c",
            tenant_id="t",
            node_id="n",
            instance_id="i",
            version="1.0.0",
        )
        second = NodeContext(
            pipeline_id="p",
            execution_id="e2",
            correlation_id="c",
            tenant_id="t",
            node_id="n",
            instance_id="i",
            version="1.0.0",
        )
        first.cost.record("bedrock", "input-token", 5)
        assert second.cost.records() == []
