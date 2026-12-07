/**
 * EventsV2 transport selection and NodeRun group/dedup keys for the JS middleware.
 * Mirrors the Python middleware's _v2_entry rules.
 */

import { describe, it } from "node:test";
import assert from "node:assert/strict";

const { v2BusArn, v2SystemMetadata } = await import("./node_run_events.ts");

const ARN = "arn:aws:events:us-east-1:123456789012:event-busv2/bus/abcdefghijklmnopqrstuvwxy";

describe("v2BusArn", () => {
    it("accepts only an EventsV2 ARN", () => {
        assert.equal(v2BusArn({ EVENT_BUS_ARN: ARN }), ARN);
        assert.equal(v2BusArn({ EVENT_BUS_ARN: "arn:aws:events:us-east-1:1:event-bus/x" }), "");
        assert.equal(v2BusArn({}), "");
    });
});

describe("v2SystemMetadata", () => {
    const detail = { tenant_id: "t-1", pipeline_run_id: "pr-1", node_run_id: "nr-1" };

    it("groups by the pipeline run", async () => {
        const meta = await v2SystemMetadata("media-lake.pipelines", "NodeRunStarted", detail);
        assert.equal(meta.EventGroupId, "t-1:pipeline_run:pr-1");
        assert.equal(meta.DeduplicationId.length, 64);
    });

    it("keys dedup by detail type, so Started and Completed never collide", async () => {
        const a = await v2SystemMetadata("s", "NodeRunStarted", detail);
        const b = await v2SystemMetadata("s", "NodeRunCompleted", detail);
        const again = await v2SystemMetadata("s", "NodeRunStarted", detail);
        assert.notEqual(a.DeduplicationId, b.DeduplicationId);
        assert.equal(a.DeduplicationId, again.DeduplicationId);
    });

    it("bounds a long group id", async () => {
        const meta = await v2SystemMetadata("s", "d", { ...detail, pipeline_run_id: "x".repeat(300) });
        assert.ok(meta.EventGroupId.length <= 128);
        assert.ok(meta.EventGroupId.startsWith("t-1:pipeline_run:h:"));
    });

    it("falls back to a group of one without a run", async () => {
        const meta = await v2SystemMetadata("s", "d", { tenant_id: "t-1", node_run_id: "nr-9" });
        assert.equal(meta.EventGroupId, "t-1:event:nr-9");
    });
});
