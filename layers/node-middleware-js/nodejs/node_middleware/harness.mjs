/**
 * Shared test harness for driving the real `nodeHandler`.
 *
 * `nodeHandler` builds its own `S3Helpers` and publishes its own events, so a
 * test that wants to observe what a node PERSISTED and EMITTED has to inject at
 * the two process-wide seams (`setS3Transport`, `setEventTransport`) rather than
 * through a constructor. This module owns that wiring so every suite drives the
 * wrapper the same way — and so no suite is tempted to assert against a
 * hand-rolled re-implementation of it.
 */

import { setEventTransport, setS3Transport } from "./index.ts";

export const DATA_BUCKET = "example-dev-pipeline-data";
export const TENANT_ID = "tenant-a";
export const PIPELINE_ID = "pipe-uuid";
export const EXECUTION_ID = "exec-uuid";
export const INSTANCE_ID = "n_probe";
export const EXEC_PREFIX = `executions/${TENANT_ID}/${PIPELINE_ID}/${EXECUTION_ID}/`;
export const MANIFEST_DIGEST = "sha256:" + "b".repeat(64);

/**
 * The event shape the wave-based ASL actually invokes a node with — nested
 * under `context`, as produced by `PipelinesSfnGenerator._build_node_context`.
 */
export function makeEvent(overrides = {}, topLevel = {}) {
    return {
        context: {
            pipeline_id: PIPELINE_ID,
            execution_id: EXECUTION_ID,
            tenant_id: TENANT_ID,
            node_id: "source-media-info",
            instance_id: INSTANCE_ID,
            version: "1.0.0",
            step_name: "source_media_info",
            redrive_epoch: 0,
            retry_attempt: 0,
            correlation_id: "corr-1",
            data_bucket: DATA_BUCKET,
            execution_prefix: EXEC_PREFIX,
            manifest_digest: MANIFEST_DIGEST,
            pipeline_version: 2,
            config: {},
            ...overrides,
        },
        ...topLevel,
    };
}

/** `s3://` URI for a key under the test execution prefix. */
export function uriFor(suffix) {
    return `s3://${DATA_BUCKET}/${EXEC_PREFIX}${suffix}`;
}

/** An in-memory S3 transport that records every write. */
export function makeS3Transport() {
    const objects = new Map();
    const puts = [];
    const copies = [];
    return {
        objects,
        puts,
        /** Seed an object so a read can find it. */
        seed(uri, value) {
            const body =
                value instanceof Uint8Array
                    ? value
                    : new TextEncoder().encode(JSON.stringify(value));
            const withoutScheme = uri.slice("s3://".length);
            const slash = withoutScheme.indexOf("/");
            objects.set(uri, {
                bucket: withoutScheme.slice(0, slash),
                key: withoutScheme.slice(slash + 1),
                body,
            });
        },
        async putObject(params) {
            puts.push(params);
            objects.set(`s3://${params.bucket}/${params.key}`, params);
        },
        copies,
        async copyObject(params) {
            const src = objects.get(`s3://${params.sourceBucket}/${params.sourceKey}`);
            if (!src) {
                const err = new Error("NoSuchKey");
                err.name = "NoSuchKey";
                throw err;
            }
            copies.push(params);
            // Materialise the destination so a later read of the managed copy
            // resolves — otherwise a stage→copy test could pass while the
            // published object does not actually exist.
            objects.set(`s3://${params.bucket}/${params.key}`, {
                bucket: params.bucket,
                key: params.key,
                body: src.body,
                contentType: params.contentType ?? src.contentType,
                metadata: params.metadata,
            });
        },
        async getObject({ bucket, key }) {
            const found = objects.get(`s3://${bucket}/${key}`);
            if (!found) {
                const err = new Error("NoSuchKey");
                err.name = "NoSuchKey";
                throw err;
            }
            return found.body;
        },
    };
}

/**
 * Install both seams and return the captures plus a restore function.
 *
 * `EVENT_BUS_NAME` and `AWS_LAMBDA_FUNCTION_MEMORY_SIZE` are set because the
 * publisher no-ops without a bus and the compute meter is suppressed without a
 * memory size — a suite that forgot either would silently assert on nothing.
 */
export function installHarness() {
    const events = [];
    const s3 = makeS3Transport();
    const saved = {
        bus: process.env.EVENT_BUS_NAME,
        memory: process.env.AWS_LAMBDA_FUNCTION_MEMORY_SIZE,
    };
    process.env.EVENT_BUS_NAME = "test-bus";
    process.env.AWS_LAMBDA_FUNCTION_MEMORY_SIZE = "1024";
    setEventTransport(async (entry) => {
        events.push(entry);
    });
    setS3Transport(s3);

    return {
        events,
        s3,
        /** Written objects keyed by `s3://` URI, JSON-decoded where possible. */
        written() {
            const out = {};
            for (const put of s3.puts) {
                const uri = `s3://${put.bucket}/${put.key}`;
                let value = put.body;
                if (put.contentType === "application/json") {
                    try {
                        value = JSON.parse(new TextDecoder().decode(put.body));
                    } catch {
                        /* leave as bytes */
                    }
                }
                out[uri] = { contentType: put.contentType, value, metadata: put.metadata };
            }
            return out;
        },
        detailsOf(type) {
            return events.filter((e) => e.detailType === type).map((e) => e.detail);
        },
        detailOf(type) {
            const matches = this.detailsOf(type);
            if (matches.length !== 1) {
                throw new Error(`expected exactly one ${type}, got ${matches.length}`);
            }
            return matches[0];
        },
        restore() {
            setEventTransport(undefined);
            setS3Transport(undefined);
            if (saved.bus === undefined) delete process.env.EVENT_BUS_NAME;
            else process.env.EVENT_BUS_NAME = saved.bus;
            if (saved.memory === undefined) delete process.env.AWS_LAMBDA_FUNCTION_MEMORY_SIZE;
            else process.env.AWS_LAMBDA_FUNCTION_MEMORY_SIZE = saved.memory;
        },
    };
}
