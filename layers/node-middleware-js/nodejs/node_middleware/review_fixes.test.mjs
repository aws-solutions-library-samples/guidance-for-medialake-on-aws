/**
 * Tests for the middleware review fixes on `refactor/pipelines-middleware` (JS).
 *
 * - A config-resolution or input-read failure takes the same path as a handler
 *   failure: error.json, a failed NodeRunCompleted, and a class-named throw.
 *   It used to escape the wrapper under its own name with no evidence at all.
 * - NodeRunStarted is published before config resolution (Python's order).
 * - Only a MISSING input/upstream reads as absent.
 * - The classifier recognises the same names, AWS codes and HTTP statuses as
 *   Python, including the subject refusals.
 * - A timeout guard records the failure before Lambda's hard kill.
 * - Every failed run logs one ERROR line carrying its classification.
 * - The resolver reads the trigger envelope's camelCase keys and list indexes.
 *
 * Run with:
 *   cd layers/node-middleware-js/nodejs/node_middleware
 *   node --experimental-strip-types --test review_fixes.test.mjs
 */

import { describe, it, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";

import { installHarness, makeEvent, uriFor, INSTANCE_ID } from "./harness.mjs";

const {
    nodeHandler,
    classifyError,
    isMissingObject,
    resolveNodeVariables,
    S3Helpers,
    SubjectServiceError,
    SubjectUnresolved,
    timeoutSafetyMarginMs,
} = await import("./index.ts");

let h;
beforeEach(() => {
    h = installHarness();
});
afterEach(() => {
    h.restore();
});

const NODE_PREFIX = `nodes/${INSTANCE_ID}/`;

function denied(name = "AccessDenied") {
    const err = new Error(name);
    err.name = name;
    err.$metadata = { httpStatusCode: 403 };
    return err;
}

/** Capture stdout lines (the structured logger writes JSON lines there). */
function captureStdout() {
    const lines = [];
    const original = process.stdout.write.bind(process.stdout);
    process.stdout.write = (chunk, ...rest) => {
        lines.push(String(chunk));
        return original(chunk, ...rest);
    };
    return {
        lines,
        restore() {
            process.stdout.write = original;
        },
        json() {
            return lines.flatMap((l) =>
                l
                    .split("\n")
                    .filter(Boolean)
                    .flatMap((x) => {
                        try {
                            return [JSON.parse(x)];
                        } catch {
                            return [];
                        }
                    }),
            );
        },
    };
}

describe("pre-handler failures leave evidence", () => {
    it("a {{prev.*}} reference fails NodePermanentError with error.json and a failed event", async () => {
        const handler = nodeHandler(async () => {
            throw new Error("handler must not run");
        });
        await assert.rejects(
            handler(makeEvent({ config: { source: "{{prev.output.uri}}" } })),
            (err) => err.name === "NodePermanentError" && /Could not resolve node config/.test(err.message),
        );
        const errorDoc = h.written()[uriFor(`${NODE_PREFIX}error.json`)].value;
        assert.equal(errorDoc.class, "NodePermanentError");
        assert.equal(errorDoc.context.original_error, "PrevReferenceError");
        const completed = h.detailOf("NodeRunCompleted");
        assert.equal(completed.status, "failed");
        assert.equal(completed.error.code, "NodePermanentError");
    });

    it("NodeRunStarted is published even when resolution fails", async () => {
        const handler = nodeHandler(async () => ({}));
        await assert.rejects(handler(makeEvent({ config: { s: "{{prev.output.x}}" } })));
        assert.equal(h.detailsOf("NodeRunStarted").length, 1);
    });

    it("an unreadable upstream output fails the run, classified, and the handler never runs", async () => {
        h.s3.getObject = async ({ key }) => {
            if (key.endsWith("nodes/n_up/output.json")) throw denied();
            const err = new Error("NoSuchKey");
            err.name = "NoSuchKey";
            throw err;
        };
        let ran = false;
        const handler = nodeHandler(async () => {
            ran = true;
            return {};
        });
        await assert.rejects(
            handler(makeEvent({ input_sources: [{ instance_id: "n_up", alias: "up" }] })),
            (err) => err.name === "NodeCredentialError" && /Could not read node inputs/.test(err.message),
        );
        assert.equal(ran, false);
        assert.equal(h.detailOf("NodeRunCompleted").status, "failed");
    });

    it("a missing upstream output is still skipped", async () => {
        const handler = nodeHandler(async (_ctx, inputs) => ({ keys: Object.keys(inputs.inputs) }));
        const result = await handler(makeEvent({ input_sources: [{ instance_id: "n_up", alias: "up" }] }));
        assert.equal(result.status, "completed");
    });
});

describe("failure log line", () => {
    it("emits exactly one ERROR line with the classification", async () => {
        const cap = captureStdout();
        try {
            const handler = nodeHandler(async () => {
                throw new SubjectUnresolved("nothing matched", "a1", ["proxy"]);
            });
            await assert.rejects(handler(makeEvent()));
        } finally {
            cap.restore();
        }
        const failures = cap.json().filter((l) => l.event === "node_run_failed");
        assert.equal(failures.length, 1);
        const [line] = failures;
        assert.equal(line.level, "ERROR");
        assert.equal(line.error_class, "NodePermanentError");
        assert.equal(line.classified, true);
        assert.equal(line.retryable, false);
        assert.equal(line.original_error, "SubjectUnresolved");
        assert.ok(line.node_run_id, "correlation keys ride every line");
    });
});

describe("timeout guard", () => {
    it("margin matches Python: 25% clamped to [5s, 30s]", () => {
        assert.equal(timeoutSafetyMarginMs(10_000), 5_000);
        assert.equal(timeoutSafetyMarginMs(60_000), 15_000);
        assert.equal(timeoutSafetyMarginMs(900_000), 30_000);
    });

    it("records NodeTimeoutError before the hard kill", async () => {
        const handler = nodeHandler(() => new Promise(() => {}));
        // 6s remaining → 5s margin → guard fires at the 1s floor.
        const lambdaContext = { getRemainingTimeInMillis: () => 6_000 };
        await assert.rejects(handler(makeEvent(), lambdaContext), (err) => err.name === "NodeTimeoutError");
        const errorDoc = h.written()[uriFor(`${NODE_PREFIX}error.json`)].value;
        assert.equal(errorDoc.class, "NodeTimeoutError");
        assert.equal(errorDoc.context.timeout_guard, true);
        assert.equal(h.detailOf("NodeRunCompleted").error.retryable, true);
    });

    it("is a no-op without getRemainingTimeInMillis", async () => {
        const handler = nodeHandler(async () => ({ ok: true }));
        assert.equal((await handler(makeEvent(), {})).status, "completed");
    });
});

describe("classifier parity with Python", () => {
    const cases = [
        ["SubjectUnresolved", "NodePermanentError"],
        ["SubjectArchived", "NodePermanentError"],
        ["SubjectDenied", "NodePermanentError"],
        ["MetadataValidationError", "NodeContractError"],
        ["PrevReferenceError", "NodePermanentError"],
        ["NotFoundError", "NodePermanentError"],
    ];
    for (const [name, expected] of cases) {
        it(`${name} → ${expected}`, () => {
            const err = new Error("x");
            err.name = name;
            assert.equal(classifyError(err).errorClass, expected);
            assert.equal(classifyError(err).classified, true);
        });
    }

    // AWS service codes, as the v3 SDK raises them (name = code, plus $metadata).
    const awsCases = [
        ["ProvisionedThroughputExceededException", "NodeThrottledError"],
        ["InternalServerError", "NodeTransientError"],
        ["ExpiredTokenException", "NodeCredentialError"],
        ["AccessDenied", "NodeCredentialError"],
    ];
    for (const [code, expected] of awsCases) {
        it(`AWS ${code} → ${expected}`, () => {
            const err = new Error("x");
            err.name = code;
            err.$metadata = { httpStatusCode: 400 };
            assert.equal(classifyError(err).errorClass, expected);
        });
    }

    it("SubjectServiceError (5xx) is transient", () => {
        const err = new SubjectServiceError("503", "a1", ["proxy"], 503);
        assert.deepEqual(classifyError(err), {
            errorClass: "NodeTransientError",
            classified: true,
            retryable: true,
        });
    });

    it("AWS SDK v3 errors classify by name when $metadata is present", () => {
        const known = Object.assign(new Error("rate"), { name: "SlowDown", $metadata: { httpStatusCode: 503 } });
        assert.equal(classifyError(known).errorClass, "NodeThrottledError");
        // An unknown code falls through to the HTTP status.
        const unknown = Object.assign(new Error("x"), { name: "Weird", $metadata: { httpStatusCode: 503 } });
        assert.equal(classifyError(unknown).errorClass, "NodeTransientError");
    });

    it("HTTP status on a plain error: 429, 401/403, 5xx", () => {
        for (const [status, expected] of [
            [429, "NodeThrottledError"],
            [401, "NodeCredentialError"],
            [403, "NodeCredentialError"],
            [502, "NodeTransientError"],
        ]) {
            const err = new Error("http");
            err.status = status;
            assert.equal(classifyError(err).errorClass, expected);
        }
    });

    it("a plain 404 stays unclassified (read-after-write lag), as in Python", () => {
        const err = new Error("http");
        err.status = 404;
        assert.equal(classifyError(err).classified, false);
    });

    it("Node syscall codes: ECONNREFUSED transient, ETIMEDOUT timeout", () => {
        const refused = Object.assign(new Error("refused"), { code: "ECONNREFUSED" });
        const timedOut = Object.assign(new Error("slow"), { code: "ETIMEDOUT" });
        assert.equal(classifyError(refused).errorClass, "NodeTransientError");
        assert.equal(classifyError(timedOut).errorClass, "NodeTimeoutError");
    });

    it("a subclass of a recognised error classifies like its parent", () => {
        class MyUnresolved extends SubjectUnresolved {
            constructor() {
                super("x", "a", []);
                this.name = "MyUnresolved";
            }
        }
        assert.equal(classifyError(new MyUnresolved()).errorClass, "NodePermanentError");
    });
});

describe("isMissingObject", () => {
    it("true only for absence", () => {
        const missing = Object.assign(new Error("x"), { name: "NoSuchKey" });
        assert.equal(isMissingObject(missing), true);
        assert.equal(isMissingObject(denied()), false);
        assert.equal(isMissingObject(new Error("boom")), false);
        assert.equal(isMissingObject(null), false);
    });
});

describe("resolver: trigger spelling and list indexes", () => {
    function s3With(objects) {
        const helpers = new S3Helpers({
            bucket: "b",
            tenantId: "t",
            pipelineId: "p",
            executionId: "e",
            correlationId: "c",
            executionPrefix: "executions/t/p/e/",
        });
        h.s3.objects.clear();
        for (const [instance, envelope] of Object.entries(objects)) {
            h.s3.seed(`s3://b/executions/t/p/e/nodes/${instance}/output.json`, envelope);
        }
        return helpers;
    }

    it("{{nodes.<trigger>.output.asset_id}} resolves against a trigger-output/2 envelope", async () => {
        const s3 = s3With({
            n_trigger: {
                data: {
                    schema: "trigger-output/2",
                    subject: { assetId: "asset-9" },
                    origin: { triggeredBy: "user-1" },
                },
            },
        });
        const out = await resolveNodeVariables(
            {
                id: "{{nodes.trigger.output.asset_id}}",
                who: "{{nodes.trigger.output.origin.triggered_by}}",
            },
            { aliases: { trigger: "n_trigger" }, s3 },
        );
        assert.deepEqual(out, { id: "asset-9", who: "user-1" });
    });

    it("a camelCase key on an ORDINARY node's output is not aliased", async () => {
        const s3 = s3With({ n_up: { data: { assetId: "x" } } });
        const ref = "{{nodes.up.output.asset_id}}";
        await assert.rejects(
            resolveNodeVariables({ v: ref }, { aliases: { up: "n_up" }, s3 }),
            (err) => err.name === "UnresolvedReferenceError",
        );
    });

    it("integer segments index arrays", async () => {
        const s3 = s3With({ n_up: { data: { items: [{ id: "a" }, { id: "b" }] } } });
        const out = await resolveNodeVariables(
            { v: "{{nodes.up.output.items.1.id}}", e: "id={{nodes.up.output.items.0.id}}" },
            { aliases: { up: "n_up" }, s3 },
        );
        assert.deepEqual(out, { v: "b", e: "id=a" });
    });

    it("embedded non-strings are JSON (same text as Python)", async () => {
        const s3 = s3With({ n_up: { data: { flag: true, obj: { a: 1 } } } });
        const out = await resolveNodeVariables(
            { b: "v={{nodes.up.output.flag}}", o: "o={{nodes.up.output.obj}}" },
            { aliases: { up: "n_up" }, s3 },
        );
        assert.deepEqual(out, { b: "v=true", o: 'o={"a":1}' });
    });

    it("an unreadable upstream throws instead of reading as unresolved", async () => {
        const s3 = s3With({});
        h.s3.getObject = async () => {
            throw denied();
        };
        await assert.rejects(
            resolveNodeVariables({ v: "{{nodes.up.output.x}}" }, { aliases: { up: "n_up" }, s3 }),
            (err) => err.name === "AccessDenied",
        );
    });
});

describe("unresolved references and declared failures fail the run", () => {
    it("an unresolved {{nodes.*}} reference fails NodePermanentError before the handler", async () => {
        let ran = false;
        const handler = nodeHandler(async () => {
            ran = true;
            return {};
        });
        await assert.rejects(
            handler(makeEvent({ aliases: { up: "n_up" }, config: { s: "{{nodes.up.output.uri}}" } })),
            (err) => err.name === "NodePermanentError" && /1 config reference/.test(err.message),
        );
        assert.equal(ran, false);
        const errorDoc = h.written()[uriFor(`${NODE_PREFIX}error.json`)].value;
        assert.equal(errorDoc.context.original_error, "UnresolvedReferenceError");
    });

    it('status: "failed" throws NodePermanentError with the handler\'s message', async () => {
        const { NodeOutput } = await import("./index.ts");
        const handler = nodeHandler(async () => new NodeOutput({ status: "failed", error: "nope" }));
        await assert.rejects(handler(makeEvent()), (err) => err.name === "NodePermanentError" && err.message === "nope");
        const errorDoc = h.written()[uriFor(`${NODE_PREFIX}error.json`)].value;
        assert.equal(errorDoc.context.original_error, "HandlerDeclaredFailure");
        assert.equal(h.detailOf("NodeRunCompleted").status, "failed");
        assert.equal(h.written()[uriFor(`${NODE_PREFIX}output.json`)], undefined, "no output for a failed step");
    });
});

describe("logging identity and failure metric", () => {
    it("every line carries service = node id", async () => {
        const cap = captureStdout();
        try {
            const handler = nodeHandler(async (ctx) => {
                ctx.logger.info("SERVICE_PROBE");
                return {};
            });
            await handler(makeEvent());
        } finally {
            cap.restore();
        }
        const [line] = cap.json().filter((l) => l.message === "SERVICE_PROBE");
        assert.equal(line.service, "source-media-info");
    });

    it("currentLogger() is the run's logger inside a run and undefined outside", async () => {
        const { currentLogger } = await import("./run_context.ts");
        let inside;
        const handler = nodeHandler(async (ctx) => {
            await new Promise((r) => setTimeout(r, 1));
            inside = currentLogger() === ctx.logger;
            return {};
        });
        await handler(makeEvent());
        assert.equal(inside, true);
        assert.equal(currentLogger(), undefined);
    });

    it("a failed run emits one NodeFailureCount EMF document with its class", async () => {
        const cap = captureStdout();
        try {
            const handler = nodeHandler(async () => {
                throw Object.assign(new Error("rate"), { status: 429 });
            });
            await assert.rejects(handler(makeEvent()));
        } finally {
            cap.restore();
        }
        const docs = cap.json().filter((l) => l.NodeFailureCount === 1);
        assert.equal(docs.length, 1);
        assert.equal(docs[0].ErrorClass, "NodeThrottledError");
        assert.deepEqual(docs[0]._aws.CloudWatchMetrics[0].Dimensions, [["NodeId", "ErrorClass"]]);
    });

    it("a successful run emits no failure metric", async () => {
        const cap = captureStdout();
        try {
            await nodeHandler(async () => ({}))(makeEvent());
        } finally {
            cap.restore();
        }
        assert.equal(cap.json().filter((l) => "NodeFailureCount" in l).length, 0);
    });
});

describe("error.json shape", () => {
    it("carries only {class, message, context, classified}; the catch-all is NodeExecutionError", async () => {
        await assert.rejects(nodeHandler(async () => { throw new Error("odd"); })(makeEvent()));
        const doc = h.written()[uriFor(`${NODE_PREFIX}error.json`)].value;
        assert.deepEqual(Object.keys(doc).sort(), ["class", "classified", "context", "message"]);
        assert.equal(doc.class, "NodeExecutionError");
        assert.equal(doc.classified, false);
    });

    it("no legacy NodeExecutionCompleted event is published", async () => {
        await nodeHandler(async () => ({}))(makeEvent());
        assert.equal(h.events.filter((e) => e.detailType === "NodeExecutionCompleted").length, 0);
    });
});
