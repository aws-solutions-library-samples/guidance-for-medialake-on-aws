/**
 * Tests for the JS metering port (metering.ts).
 *
 * Pins the behaviour that makes metered units trustworthy, and that the Python
 * `medialake_node_core/metering.py` already guarantees — one contract, two
 * runtimes:
 *
 * - aggregation on (service, unit, resource), never on quantity
 * - a non-positive / NaN / non-numeric quantity is DROPPED, not recorded as
 *   zero. The wire schema requires `quantity` > 0 (exclusiveMinimum: 0), so a
 *   zero line is not merely misleading — it is schema-invalid.
 * - recording never throws: a metering bug must not fail a step that did its
 *   actual job
 * - the Lambda compute meter is suppressed entirely when memory or duration is
 *   unknown, rather than inventing a confidently wrong GB-second figure
 *
 * Run with:
 *   cd layers/node-middleware-js/nodejs/node_middleware
 *   node --experimental-strip-types --test metering.test.mjs
 */

import { describe, it } from "node:test";
import assert from "node:assert/strict";

const {
    CostMeter,
    MeteredUnit,
    lambdaComputeMeters,
    lambdaMemoryLimitMb,
    collectMeteredUnits,
    LAMBDA_SERVICE,
    LAMBDA_GB_SECOND,
    LAMBDA_REQUEST,
} = await import("./metering.ts");

describe("MeteredUnit", () => {
    it("defaults source to reported and resource to null", () => {
        const unit = new MeteredUnit({ service: "bedrock", unit: "input-token", quantity: 10 });
        assert.equal(unit.source, "reported");
        assert.equal(unit.resource, null);
    });

    it("omits resource from the wire form when absent rather than sending null", () => {
        const wire = new MeteredUnit({
            service: "bedrock",
            unit: "input-token",
            quantity: 10,
        }).toWire();
        assert.deepEqual(Object.keys(wire).sort(), ["quantity", "service", "source", "unit"]);
        assert.equal("resource" in wire, false);
    });

    it("includes resource when present", () => {
        const wire = new MeteredUnit({
            service: "bedrock",
            unit: "input-token",
            quantity: 10,
            resource: "anthropic.claude",
        }).toWire();
        assert.equal(wire.resource, "anthropic.claude");
    });

    it("keys on service+unit+resource but NOT quantity", () => {
        const a = new MeteredUnit({ service: "s", unit: "u", quantity: 1 });
        const b = new MeteredUnit({ service: "s", unit: "u", quantity: 999 });
        const c = new MeteredUnit({ service: "s", unit: "u", quantity: 1, resource: "r" });
        assert.equal(a.key(), b.key());
        assert.notEqual(a.key(), c.key());
    });
});

describe("CostMeter — aggregation", () => {
    it("sums repeated records of the same service+unit into one line", () => {
        const meter = new CostMeter();
        for (let i = 0; i < 100; i++) meter.record("bedrock", "input-token", 3);
        const wire = meter.toWire();
        assert.equal(wire.length, 1);
        assert.equal(wire[0].quantity, 300);
    });

    it("does NOT sum across different resources — they may not cost the same", () => {
        const meter = new CostMeter();
        meter.record("bedrock", "input-token", 10, { resource: "model-a" });
        meter.record("bedrock", "input-token", 5, { resource: "model-b" });
        const wire = meter.toWire();
        assert.equal(wire.length, 2);
        assert.deepEqual(
            wire.map((w) => [w.resource, w.quantity]).sort(),
            [
                ["model-a", 10],
                ["model-b", 5],
            ].sort(),
        );
    });

    it("keeps a reported provenance when a measured record is added to it", () => {
        const meter = new CostMeter();
        meter.record("bedrock", "input-token", 10); // reported
        meter.recordMeasured("bedrock", "input-token", 5);
        const wire = meter.toWire();
        assert.equal(wire.length, 1);
        assert.equal(wire[0].quantity, 15);
        assert.equal(wire[0].source, "reported", "a reported number must stay reported");
    });

    it("preserves insertion order", () => {
        const meter = new CostMeter();
        meter.record("z-service", "unit", 1);
        meter.record("a-service", "unit", 1);
        assert.deepEqual(
            meter.toWire().map((w) => w.service),
            ["z-service", "a-service"],
        );
    });
});

describe("CostMeter — bad input is dropped, never recorded as zero", () => {
    const dropped = [
        ["zero", 0],
        ["negative", -5],
        ["NaN", Number.NaN],
        ["Infinity", Number.POSITIVE_INFINITY],
        ["non-numeric string", "banana"],
        ["null", null],
        ["undefined", undefined],
    ];

    for (const [label, quantity] of dropped) {
        it(`drops a ${label} quantity`, () => {
            const meter = new CostMeter();
            meter.record("svc", "unit", quantity);
            assert.deepEqual(meter.toWire(), [], `${label} must not produce a line`);
        });
    }

    it("drops a record with a blank service or unit", () => {
        const meter = new CostMeter();
        meter.record("", "unit", 5);
        meter.record("svc", "", 5);
        assert.deepEqual(meter.toWire(), []);
    });

    it("accepts a numeric string quantity (coerced), because it is a real amount", () => {
        const meter = new CostMeter();
        meter.record("svc", "unit", "2.5");
        assert.equal(meter.toWire()[0].quantity, 2.5);
    });

    it("never records a quantity of zero — the schema forbids it", () => {
        const meter = new CostMeter();
        meter.record("svc", "unit", 0.0);
        meter.record("svc", "unit", 1e-9);
        const wire = meter.toWire();
        for (const line of wire) {
            assert.ok(line.quantity > 0, "every emitted quantity must be > 0");
        }
    });

    it("does not throw when the logger itself throws", () => {
        const meter = new CostMeter({
            warn() {
                throw new Error("logger exploded");
            },
        });
        assert.doesNotThrow(() => meter.record("", "", 1));
    });
});

describe("lambdaComputeMeters", () => {
    it("computes gb-seconds from memory and duration, plus one request", () => {
        const meters = lambdaComputeMeters(2000, 1024).map((m) => m.toWire());
        assert.equal(meters.length, 2);
        const gbs = meters.find((m) => m.unit === LAMBDA_GB_SECOND);
        const req = meters.find((m) => m.unit === LAMBDA_REQUEST);
        // 1024MB = 1GB for 2s = 2 GB-seconds
        assert.equal(gbs.quantity, 2);
        assert.equal(gbs.service, LAMBDA_SERVICE);
        assert.equal(req.quantity, 1);
    });

    it("marks compute as measured, not reported — it is our own observation", () => {
        for (const meter of lambdaComputeMeters(1000, 512)) {
            assert.equal(meter.source, "measured");
        }
    });

    it("scales sub-second durations rather than rounding them away", () => {
        const gbs = lambdaComputeMeters(20, 512)
            .map((m) => m.toWire())
            .find((m) => m.unit === LAMBDA_GB_SECOND);
        assert.ok(gbs.quantity > 0, "a 20ms call is not zero");
        assert.equal(gbs.quantity, (512 / 1024) * (20 / 1000));
    });

    for (const [label, duration, memory] of [
        ["zero duration", 0, 1024],
        ["negative duration", -1, 1024],
        ["zero memory", 100, 0],
        ["NaN memory", 100, Number.NaN],
    ]) {
        it(`emits nothing for ${label} rather than claiming the step was free`, () => {
            assert.deepEqual(lambdaComputeMeters(duration, memory), []);
        });
    }
});

describe("lambdaMemoryLimitMb", () => {
    it("reads the reserved Lambda env var", () => {
        const original = process.env.AWS_LAMBDA_FUNCTION_MEMORY_SIZE;
        process.env.AWS_LAMBDA_FUNCTION_MEMORY_SIZE = "2048";
        try {
            assert.equal(lambdaMemoryLimitMb(), 2048);
        } finally {
            if (original === undefined) delete process.env.AWS_LAMBDA_FUNCTION_MEMORY_SIZE;
            else process.env.AWS_LAMBDA_FUNCTION_MEMORY_SIZE = original;
        }
    });

    it("returns 0 when unset, which suppresses the compute meter", () => {
        const original = process.env.AWS_LAMBDA_FUNCTION_MEMORY_SIZE;
        delete process.env.AWS_LAMBDA_FUNCTION_MEMORY_SIZE;
        try {
            assert.equal(lambdaMemoryLimitMb(), 0);
            assert.deepEqual(collectMeteredUnits(new CostMeter(), 500), []);
        } finally {
            if (original !== undefined) process.env.AWS_LAMBDA_FUNCTION_MEMORY_SIZE = original;
        }
    });
});

describe("collectMeteredUnits", () => {
    it("puts node-reported units before the automatic compute meters", () => {
        const original = process.env.AWS_LAMBDA_FUNCTION_MEMORY_SIZE;
        process.env.AWS_LAMBDA_FUNCTION_MEMORY_SIZE = "1024";
        try {
            const meter = new CostMeter();
            meter.record("bedrock", "input-token", 42);
            const units = collectMeteredUnits(meter, 1000);
            assert.equal(units[0].service, "bedrock");
            assert.deepEqual(
                units.slice(1).map((u) => u.unit),
                [LAMBDA_GB_SECOND, LAMBDA_REQUEST],
            );
        } finally {
            if (original === undefined) delete process.env.AWS_LAMBDA_FUNCTION_MEMORY_SIZE;
            else process.env.AWS_LAMBDA_FUNCTION_MEMORY_SIZE = original;
        }
    });

    it("still emits compute when the node metered nothing itself", () => {
        const original = process.env.AWS_LAMBDA_FUNCTION_MEMORY_SIZE;
        process.env.AWS_LAMBDA_FUNCTION_MEMORY_SIZE = "1024";
        try {
            const units = collectMeteredUnits(new CostMeter(), 1000);
            assert.equal(units.length, 2, "a node forgetting to meter must not look free");
        } finally {
            if (original === undefined) delete process.env.AWS_LAMBDA_FUNCTION_MEMORY_SIZE;
            else process.env.AWS_LAMBDA_FUNCTION_MEMORY_SIZE = original;
        }
    });

    it("tolerates a meter whose toWire throws", () => {
        const broken = {
            toWire() {
                throw new Error("boom");
            },
        };
        assert.doesNotThrow(() => collectMeteredUnits(broken, 0));
    });
});
