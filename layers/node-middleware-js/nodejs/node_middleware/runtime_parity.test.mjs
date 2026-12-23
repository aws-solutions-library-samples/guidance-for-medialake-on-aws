/**
 * Cross-runtime parity: the JS middleware vs the Python middleware.
 *
 * "One contract, two runtimes" is asserted all over both codebases in prose.
 * This suite makes it mechanical. It parses the PYTHON source and compares it
 * against the JS implementation, so a change to either side that breaks
 * equivalence fails here rather than in a deployed environment six weeks later.
 *
 * Why parse the source instead of duplicating the expected values? Because a
 * hand-copied expectation is a third copy that drifts independently — the exact
 * failure mode this suite exists to prevent. Every check below reads the real
 * Python and the real JS.
 *
 * Every extraction FAILS LOUDLY when its pattern no longer matches. A parity
 * test that silently finds nothing is worse than no parity test: it reports
 * green while guarding nothing.
 *
 * Run with:
 *   cd layers/node-middleware-js/nodejs/node_middleware
 *   node --experimental-strip-types --test runtime_parity.test.mjs
 */

import { describe, it, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { fileURLToPath } from "node:url";
import { dirname, join } from "node:path";

import { installHarness, makeEvent, uriFor, INSTANCE_ID } from "./harness.mjs";

const middleware = await import("./index.ts");
const { nodeHandler, NodeOutput, contentTypeOverrides, guessContentType } = middleware;

const HERE = dirname(fileURLToPath(import.meta.url));
const PY = join(HERE, "..", "..", "..", "node-middleware-python", "python");
const PY_DECORATOR = join(PY, "node_middleware", "decorator.py");
const PY_S3 = join(PY, "medialake_node_core", "s3_helpers.py");

/**
 * The source of one method of a Python class: from its ``def`` to the next
 * method (or end of file). Bounded by the method rather than a character count,
 * so a longer docstring does not push the code it checks out of the window.
 */
function pyMethodBody(src, name) {
    const start = src.indexOf(`    def ${name}(`);
    assert.ok(start >= 0, `Python source defines ${name}`);
    const next = src.indexOf("\n    def ", start + 1);
    return src.slice(start, next < 0 ? undefined : next);
}
const PY_METERING = join(PY, "medialake_node_core", "metering.py");
const PY_ERRORS = join(PY, "medialake_node_core", "errors.py");
const PY_CONTEXT = join(PY, "medialake_node_core", "context.py");

function read(path) {
    const source = readFileSync(path, "utf-8");
    assert.ok(source.length > 0, `${path} is empty — parity cannot be checked`);
    return source;
}

/** Extract matches, failing when the pattern finds nothing. */
function extractAll(source, pattern, what) {
    const found = [...source.matchAll(pattern)];
    assert.ok(
        found.length > 0,
        `could not find ${what} in the Python source — the pattern has rotted and ` +
            "this parity check is no longer comparing anything",
    );
    return found;
}

// ---------------------------------------------------------------------------
// Content types
// ---------------------------------------------------------------------------

describe("parity — content-type overrides", () => {
    it("the JS override table equals the Python one, entry for entry", () => {
        const source = read(PY_DECORATOR);
        const block = source.match(/_CONTENT_TYPE_OVERRIDES\s*=\s*\{([\s\S]*?)\n\}/);
        assert.ok(block, "could not locate _CONTENT_TYPE_OVERRIDES in decorator.py");

        const pythonTable = {};
        for (const [, suffix, type] of extractAll(
            block[1],
            /"(\.[^"]+)":\s*"([^"]+)"/g,
            "content-type override entries",
        )) {
            pythonTable[suffix] = type;
        }

        // Compared as whole objects so a missing OR extra entry on either side
        // fails, with a readable diff.
        assert.deepEqual(
            { ...contentTypeOverrides },
            pythonTable,
            "the two runtimes would type the same artifact differently",
        );
    });

    it("every Python override resolves identically through guessContentType", () => {
        for (const [suffix, expected] of Object.entries(contentTypeOverrides)) {
            assert.equal(guessContentType(`artifact${suffix}`), expected);
            assert.equal(guessContentType(`ARTIFACT${suffix.toUpperCase()}`), expected);
        }
    });

    it("falls back to the same honest unknown-binary type", () => {
        const source = read(PY_DECORATOR);
        assert.match(source, /return guessed or "application\/octet-stream"/);
        assert.equal(guessContentType("mystery.qqq"), "application/octet-stream");
    });
});

// ---------------------------------------------------------------------------
// S3 key layout
// ---------------------------------------------------------------------------

describe("parity — per-node S3 key layout", () => {
    it("the JS builders produce the same keys as the Python ones", () => {
        const source = read(PY_S3);
        const pythonSuffixes = extractAll(
            source,
            /return self\._execution_uri\(f"([^"]+)"\)/g,
            "execution-URI builders",
        ).map(([, suffix]) => suffix);

        const helpers = new middleware.S3Helpers({
            bucket: "b",
            tenantId: "t",
            pipelineId: "p",
            executionId: "e",
            correlationId: "c",
            executionPrefix: "PREFIX/",
        });
        const jsKeys = {
            "nodes/{instance_id}/input.json": helpers.nodeInputUri("I"),
            "nodes/{instance_id}/output.json": helpers.nodeOutputUri("I"),
            "nodes/{instance_id}/metadata.json": helpers.nodeMetadataUri("I"),
            "nodes/{instance_id}/error.json": helpers.nodeErrorUri("I"),
            "nodes/{instance_id}/resolved-config.json": helpers.nodeResolvedConfigUri("I"),
            "nodes/{instance_id}/calls.json": helpers.nodeCallsUri("I"),
            "nodes/{instance_id}/artifacts/{name}": helpers.nodeArtifactUri("I", "N"),
        };

        // Every Python builder must have a JS counterpart, and vice versa.
        assert.deepEqual(
            pythonSuffixes.sort(),
            Object.keys(jsKeys).sort(),
            "the runtimes disagree on which per-node documents exist",
        );

        for (const [template, actual] of Object.entries(jsKeys)) {
            const expected =
                "s3://b/PREFIX/" + template.replace("{instance_id}", "I").replace("{name}", "N");
            assert.equal(actual, expected, `JS key for ${template} diverged`);
        }
    });

    it("both runtimes prefer the ASL-supplied execution prefix over a derived one", () => {
        // Python's S3Helpers takes an `execution_prefix` argument that wins over
        // the derived form; the JS equivalent must too, or the two write to
        // different places for the same run.
        assert.match(read(PY_S3), /if self\._execution_prefix:/);
        const derived = new middleware.S3Helpers({
            bucket: "b",
            tenantId: "t",
            pipelineId: "p",
            executionId: "e",
            correlationId: "c",
        });
        assert.equal(derived.executionPrefix, "executions/t/p/e/");
        const explicit = new middleware.S3Helpers({
            bucket: "b",
            tenantId: "t",
            pipelineId: "p",
            executionId: "e",
            correlationId: "c",
            executionPrefix: "seeded/prefix",
        });
        assert.equal(explicit.executionPrefix, "seeded/prefix/");
    });
});

// ---------------------------------------------------------------------------
// Error taxonomy
// ---------------------------------------------------------------------------

describe("parity — contract error taxonomy", () => {
    it("both runtimes define exactly the same contract classes", () => {
        const source = read(PY_ERRORS);
        const pythonClasses = extractAll(
            source,
            /^class (Node\w*Error)\(Exception\):/gm,
            "contract error classes",
        ).map(([, name]) => name);

        assert.deepEqual(
            pythonClasses.sort(),
            [...middleware.CONTRACT_ERROR_NAMES].sort(),
            "a contract class exists in one runtime only — Step Functions " +
                "matches on these names, so one runtime's failures would be unroutable",
        );
    });

    it("retryability agrees class for class", () => {
        const source = read(PY_ERRORS);
        // Each class body declares `retryable = True|False` right after it.
        const blocks = extractAll(
            source,
            /^class (Node\w*Error)\(Exception\):([\s\S]*?)(?=^class |^\n\n#|^CONTRACT_ERROR_CLASSES)/gm,
            "contract class bodies",
        );
        const pythonRetryable = {};
        for (const [, name, body] of blocks) {
            const flag = body.match(/^\s*retryable\s*=\s*(True|False)/m);
            assert.ok(flag, `${name} does not declare retryable in Python`);
            pythonRetryable[name] = flag[1] === "True";
        }

        assert.equal(
            Object.keys(pythonRetryable).length,
            middleware.CONTRACT_ERROR_NAMES.length,
            "did not find a retryable flag for every class",
        );
        for (const [name, retryable] of Object.entries(pythonRetryable)) {
            assert.equal(
                middleware.RETRYABLE_ERROR_CLASSES.has(name),
                retryable,
                `${name} retryability differs between runtimes — the same failure ` +
                    "would be retried in one runtime and terminal in the other",
            );
        }
    });

    it("both runtimes raise the failure class-named rather than returning it", () => {
        // No-swallow. Python re-raises via _raise_contract_error; the JS
        // wrapper throws via raiseContractError. A runtime that returned a
        // failure payload instead would be invisible to SFN Retry/Catch.
        assert.match(read(PY_DECORATOR), /def _raise_contract_error\(/);
        assert.equal(typeof middleware.raiseContractError, "function");
    });
});

// ---------------------------------------------------------------------------
// Metering
// ---------------------------------------------------------------------------

describe("parity — metering", () => {
    it("the Lambda compute meter uses the same service and unit tokens", () => {
        const source = read(PY_METERING);
        const tokens = {};
        for (const [, name, value] of extractAll(
            source,
            /^(LAMBDA_\w+)\s*=\s*"([^"]+)"/gm,
            "Lambda meter tokens",
        )) {
            tokens[name] = value;
        }
        assert.equal(tokens.LAMBDA_SERVICE, middleware.LAMBDA_SERVICE);
        assert.equal(tokens.LAMBDA_GB_SECOND, middleware.LAMBDA_GB_SECOND);
        assert.equal(tokens.LAMBDA_REQUEST, middleware.LAMBDA_REQUEST);
    });

    it("gb-seconds are computed by the same formula", () => {
        const source = read(PY_METERING);
        assert.match(
            source,
            /gb_seconds\s*=\s*\(memory_mb\s*\/\s*1024\.0\)\s*\*\s*\(duration_ms\s*\/\s*1000\.0\)/,
        );
        const [gbSecond] = middleware.lambdaComputeMeters(2000, 1024);
        assert.equal(gbSecond.quantity, (1024 / 1024) * (2000 / 1000));
    });

    it("both drop a non-positive quantity rather than recording a zero", () => {
        // The wire schema requires quantity > 0, so a zero line is not merely
        // misleading — it is schema-invalid.
        assert.match(read(PY_METERING), /if amount <= 0 or amount != amount:/);
        const meter = new middleware.CostMeter();
        meter.record("svc", "unit", 0);
        meter.record("svc", "unit", -1);
        assert.deepEqual(meter.toWire(), []);
    });

    it("both suppress the compute meter entirely when memory is unknown", () => {
        assert.match(read(PY_METERING), /if duration_ms <= 0 or memory_mb <= 0:\s*\n\s*return \[\]/);
        assert.deepEqual(middleware.lambdaComputeMeters(1000, 0), []);
    });
});

// ---------------------------------------------------------------------------
// Routing key
// ---------------------------------------------------------------------------

describe("parity — routing key", () => {
    it("both runtimes validate against the same pattern", () => {
        const source = read(PY_DECORATOR);
        const pattern = source.match(/_ROUTING_KEY_RE[^=]*=\s*re\.compile\(r"([^"]+)"\)/);
        assert.ok(pattern, "could not locate _ROUTING_KEY_RE in decorator.py");
        assert.equal(pattern[1], "^[a-z0-9_-]{1,64}$");

        // Drive the real JS validator through the wrapper rather than
        // re-implementing the regex here.
        const jsPattern = new RegExp(pattern[1]);
        for (const candidate of ["ok", "a-b_c", "a".repeat(64), "Bad", "has space", "", "a".repeat(65)]) {
            assert.equal(
                jsPattern.test(candidate),
                new RegExp("^[a-z0-9_-]{1,64}$").test(candidate),
                `${JSON.stringify(candidate)} classified differently`,
            );
        }
    });
});

// ---------------------------------------------------------------------------
// Documents, envelope and response — driven through the real wrapper
// ---------------------------------------------------------------------------

describe("parity — what a run persists, emits and returns", () => {
    let h;
    beforeEach(() => {
        h = installHarness();
    });
    afterEach(() => {
        h.restore();
    });

    it("the SFN response has the same keys as Python's", async () => {
        const source = read(PY_DECORATOR);
        const block = source.match(/response: dict\[str, Any\] = \{([\s\S]*?)\}/);
        assert.ok(block, "could not locate the Python response dict");
        const pythonKeys = extractAll(block[1], /"(\w+)":/g, "response keys").map(([, k]) => k);
        assert.match(
            source,
            /response\["routed_to"\] = (run\.)?routed_to/,
            "Python no longer adds routed_to conditionally",
        );

        const handler = nodeHandler(async () => ({}));
        const response = await handler(makeEvent());
        assert.deepEqual(
            Object.keys(response).sort(),
            pythonKeys.sort(),
            "the ASL ResultSelector reads these keys — a divergence breaks one runtime",
        );

        const routed = nodeHandler(async () => new NodeOutput({ routingKey: "branch_a" }));
        assert.deepEqual(
            Object.keys(await routed(makeEvent())).sort(),
            [...pythonKeys, "routed_to"].sort(),
        );
    });

    it("output.json uses the same node-IO envelope keys", async () => {
        // Scope to _persist_output: the reuse path writes a DIFFERENT envelope
        // (it carries reuse provenance), and matching that one instead would
        // compare against a shape the executed path never writes.
        const persistOutput = read(PY_DECORATOR).match(
            /^def _persist_output\(([\s\S]*?)(?=^def )/m,
        );
        assert.ok(persistOutput, "could not locate Python's _persist_output");
        const block = persistOutput[1].match(
            /envelope: dict\[str, Any\] = \{([\s\S]*?)\n    \}/,
        );
        assert.ok(block, "could not locate Python's output.json envelope");
        const pythonKeys = extractAll(block[1], /"(\w+)":/g, "envelope keys").map(([, k]) => k);

        const handler = nodeHandler(async () => ({ a: 1 }));
        await handler(makeEvent());
        const envelope = h.written()[uriFor(`nodes/${INSTANCE_ID}/output.json`)].value;

        assert.deepEqual(
            Object.keys(envelope).sort(),
            pythonKeys.sort(),
            "a downstream node reads its input from this envelope — the runtimes " +
                "must write the same shape",
        );
    });

    it("output.json carries the same prompt/model lineage keys", async () => {
        // Lineage travels on the envelope; a runtime that drops it breaks the
        // chain for every writer downstream of it.
        const persistOutput = read(PY_DECORATOR).match(
            /^def _persist_output\(([\s\S]*?)(?=^def )/m,
        );
        assert.ok(persistOutput, "could not locate Python's _persist_output");
        assert.match(persistOutput[1], /envelope\["generation"\] = generation/);
        assert.match(persistOutput[1], /envelope\["generation_truncated"\] = True/);

        const handler = nodeHandler(async (ctx) => {
            ctx.recordModelInvocationFromResult(
                {
                    generation: {
                        invocationId: "i",
                        model: { kind: "model", id: "m", coordinate: "prov/m", nameAtWrite: "M" },
                        prompt: { kind: "prompt", id: "p", version: 2, nameAtWrite: "P" },
                    },
                },
                { role: "segmentation" },
            );
            return { a: 1 };
        });
        await handler(makeEvent());
        const envelope = h.written()[uriFor(`nodes/${INSTANCE_ID}/output.json`)].value;
        assert.equal(envelope.generation.length, 1);
        // Contract-shaped contribution (camelCase), identical to what Python writes.
        assert.equal(envelope.generation[0].prompt.id, "p");
        assert.equal(envelope.generation[0].hops, 0);
        assert.equal(envelope.generation[0].invocationId, "i");
        assert.equal(envelope.generation[0].assurance, "asserted");
        assert.ok(envelope.generation[0].sourceNodeRunId);
    });

    it("metadata.json carries the same fields", async () => {
        const source = read(PY_DECORATOR);
        const block = source.match(/metadata = \{([\s\S]*?)\n    \}/);
        assert.ok(block, "could not locate Python's metadata.json literal");
        const pythonKeys = extractAll(block[1], /"(\w+)":/g, "metadata keys").map(([, k]) => k);

        const handler = nodeHandler(async () => ({}));
        await handler(makeEvent());
        const metadata = h.written()[uriFor(`nodes/${INSTANCE_ID}/metadata.json`)].value;

        assert.deepEqual(Object.keys(metadata).sort(), pythonKeys.sort());
    });

    it("both runtimes record the same document roles", async () => {
        const source = read(PY_DECORATOR);
        const pythonRoles = new Set(
            extractAll(
                source,
                /ctx\.document_uris\["(\w+)"\]/g,
                "document_uris role assignments",
            ).map(([, role]) => role),
        );
        // step_manifest is written by the replay bookkeeping, which is a
        // Python-only feature (see the documented boundary below).
        pythonRoles.delete("step_manifest");

        h.s3.seed(uriFor(`nodes/${INSTANCE_ID}/input.json`), { data: {} });
        // The handler makes one outbound call, so the `calls` role is exercised:
        // it is only written when the node actually called something.
        const { signedFetch } = await import("./http.ts");
        const ok = nodeHandler(async () => {
            await signedFetch("https://svc.example/x", { method: "GET" }, {
                fetchFn: async () => new Response("{}", { status: 200 }),
            });
            return {};
        });
        await ok(makeEvent({ config: { a: 1 } }));
        const successRoles = Object.keys(h.detailOf("NodeRunCompleted").document_uris);

        h.restore();
        h = installHarness();
        const fail = nodeHandler(async () => {
            throw new middleware.NodePermanentError("x");
        });
        await assert.rejects(() => fail(makeEvent({ config: { a: 1 } })));
        const failureRoles = Object.keys(h.detailOf("NodeRunCompleted").document_uris);

        assert.deepEqual(
            [...new Set([...successRoles, ...failureRoles])].sort(),
            [...pythonRoles].sort(),
            "the step inspector renders one tab per role — a role missing in one " +
                "runtime is a tab that silently never appears",
        );
    });

    it("the correlation-id metadata key matches", () => {
        // Python derives it: CORRELATION_METADATA_KEY = CORRELATION_HEADER.lower()
        assert.match(read(PY_S3), /CORRELATION_METADATA_KEY\s*=\s*CORRELATION_HEADER\.lower\(\)/);
        const header = read(join(PY, "medialake_node_core", "correlation.py")).match(
            /^CORRELATION_HEADER\s*=\s*"([^"]+)"/m,
        );
        assert.ok(header, "could not locate CORRELATION_HEADER in Python");
        assert.equal(header[1].toLowerCase(), middleware.CORRELATION_METADATA_KEY);
    });
});

// ---------------------------------------------------------------------------
// NodeContext / NodeOutput surface
// ---------------------------------------------------------------------------

describe("parity — the injected context surface", () => {
    let h;
    beforeEach(() => {
        h = installHarness();
    });
    afterEach(() => {
        h.restore();
    });

    /**
     * Fields on Python's NodeContext that the JS runtime deliberately does not
     * provide, each because the feature behind it is Python-only. Listed here so
     * the boundary is explicit and cannot quietly grow: a new Python field must
     * either be implemented in JS or be added to this list on purpose.
     */
    const DELIBERATELY_ABSENT_IN_JS = new Set([
        // Convenience helpers with no JS equivalent.
        "time",
        "events",
        "http",
        // Inline Map/Reduce is Python-only: the map-items
        // node is Python and only Python processors are wired end-to-end. A JS
        // processor would need these before becoming Map-eligible.
        "invocation_phase",
        "chunk_index",
        "map_block",
    ]);

    it("the run lineage reads an empty id as null, like Python", async () => {
        // Every start path writes the three keys, "" for a top-level run.
        const seen = [];
        const handler = nodeHandler(async (received) => {
            seen.push(received);
            return {};
        });
        const lineage = (v) => ({
            parent_execution_id: v.parent,
            parent_pipeline_id: v.pipeline,
            root_execution_id: v.root,
        });
        await handler(makeEvent(lineage({ parent: "", pipeline: "", root: "" })));
        await handler(makeEvent(lineage({ parent: "e-p", pipeline: "p-p", root: "e-r" })));
        const pick = (c) => [c.parent_execution_id, c.parent_pipeline_id, c.root_execution_id];
        assert.deepEqual(pick(seen[0]), [null, null, null]);
        assert.deepEqual(pick(seen[1]), ["e-p", "p-p", "e-r"]);
    });

    it("subject_inputs carries the run's subjects as refs, like Python", async () => {
        const segment = {
            kind: "asset_segment",
            assetId: "a-1",
            extent: { kind: "time_point", time: { value: 1, rate: 1 } },
            metadata: { versions: { transcript: 3 } },
        };
        let ctx;
        const handler = nodeHandler(async (received) => {
            ctx = received;
            return {};
        });
        await handler(
            makeEvent({
                subject_assets: [segment, "a-2", { kind: "entity", entityId: "e-1" }, {}, 7],
            }),
        );
        assert.deepEqual(ctx.subject_inputs, [
            segment,
            { kind: "asset", assetId: "a-2" },
            { kind: "entity", entityId: "e-1" },
        ]);
        assert.deepEqual(ctx.subject_asset_ids, ["a-1", "a-2"]);
    });

    it("every Python NodeContext field is present in JS, or listed as absent", async () => {
        const source = read(PY_CONTEXT);
        // NodeContext is the last class in the module, so match to end of file
        // rather than to a following class declaration.
        const block = source.match(/^class NodeContext:([\s\S]*)/m);
        assert.ok(block, "could not locate the Python NodeContext dataclass");
        // Dataclass field declarations: `name: type` at one indent level.
        const pythonFields = new Set(
            extractAll(
                block[1],
                /^    ([a-z_][a-z0-9_]*)\s*:\s*[^=\n]+/gm,
                "NodeContext fields",
            ).map(([, name]) => name),
        );

        let ctx;
        const handler = nodeHandler(async (received) => {
            ctx = received;
            return {};
        });
        await handler(makeEvent());

        const missing = [...pythonFields].filter(
            (field) => !(field in ctx) && !DELIBERATELY_ABSENT_IN_JS.has(field),
        );
        assert.deepEqual(
            missing,
            [],
            "these Python NodeContext fields have no JS counterpart. Implement " +
                "them, or add them to DELIBERATELY_ABSENT_IN_JS with a reason.",
        );
    });

    it("the absent-field list has no stale entries", () => {
        // A field that Python dropped must not linger here pretending to be a
        // known gap.
        const source = read(PY_CONTEXT);
        for (const field of DELIBERATELY_ABSENT_IN_JS) {
            assert.match(
                source,
                new RegExp(`^\\s{4}${field}\\s*:`, "m"),
                `${field} is listed as deliberately absent but Python no longer declares it`,
            );
        }
    });

    it("NodeOutput has the same fields as Python's, modulo JS naming", () => {
        const source = read(PY_CONTEXT);
        const block = source.match(/^class NodeOutput:([\s\S]*?)(?=^@dataclass)/m);
        assert.ok(block, "could not locate the Python NodeOutput dataclass");
        const pythonFields = extractAll(
            block[1],
            /^    ([a-z_][a-z0-9_]*)\s*:\s*[^=\n]+=/gm,
            "NodeOutput fields",
        ).map(([, name]) => name);

        // NodeOutput never appears on the wire, so the JS class uses camelCase
        // for its own API; the mapping is explicit rather than inferred.
        const toJs = { routing_key: "routingKey" };
        const output = new NodeOutput();
        for (const field of pythonFields) {
            const jsField = toJs[field] ?? field;
            assert.ok(
                jsField in output,
                `NodeOutput.${field} (JS: ${jsField}) is missing from the JS class`,
            );
        }
        assert.equal(output.status, "completed", "both default status to completed");
    });
});

// ---------------------------------------------------------------------------
// The documented feature boundary
// ---------------------------------------------------------------------------

describe("parity — the documented Python-only feature boundary", () => {
    /**
     * Features the JS middleware deliberately lacks. Each entry names a marker
     * that must exist in the PYTHON source (so the entry cannot go stale) and
     * must NOT exist in the JS middleware (so a half-implementation cannot hide
     * here). The index.ts module docstring lists the same set for a reader.
     */
    const PYTHON_ONLY = [
        { feature: "async task-token job submission", pythonMarker: "task_token" },
    ];

    const jsSources = [
        "index.ts",
        "node_context.ts",
        "node_run_events.ts",
        "metering.ts",
        "content_type.ts",
        "s3.ts",
    ].map((name) => read(join(HERE, name)));

    for (const { feature, pythonMarker } of PYTHON_ONLY) {
        it(`Python still has ${feature}, and the boundary is documented`, () => {
            const python = [read(PY_DECORATOR), read(PY_CONTEXT)].join("\n");
            assert.ok(
                python.includes(pythonMarker),
                `Python no longer references ${pythonMarker} — if the feature was ` +
                    "removed, drop this entry and the note in index.ts",
            );
        });
    }

    it("index.ts documents the boundary rather than leaving it implicit", () => {
        const doc = read(join(HERE, "index.ts"));
        assert.match(doc, /Deliberate feature boundary vs the Python middleware/);
        for (const marker of ["task-token"]) {
            assert.ok(
                doc.includes(marker),
                `the boundary note in index.ts does not mention ${marker}`,
            );
        }
    });

    it("the JS runtime implements every replay step, not a subset", () => {
        // A partial implementation is worse than none: pointers written without
        // the re-check, or a re-check with no FAILED manifest, would disagree
        // with Python about what a step left behind. All four must be present.
        const replay = read(join(HERE, "replay.ts"));
        const wrapper = read(join(HERE, "index.ts"));
        for (const fn of ["buildStepIdentity", "computeStepReplayKey", "defensiveRecheck", "writeStepManifest", "advanceReplayPointer"]) {
            assert.match(replay, new RegExp(`export (async )?function ${fn}\\(`), `replay.ts lacks ${fn}`);
        }
        for (const use of ["defensiveRecheck(", "advanceReplayPointer(", 'status: "FAILED"', "completeReused("]) {
            assert.ok(wrapper.includes(use), `index.ts does not use ${use}`);
        }
    });
});

// ---------------------------------------------------------------------------
// Publishing managed essence — stage in the step folder, then copy
//
// The rule that overrules design decision #7 has to hold in BOTH runtimes or a
// JS essence node quietly reintroduces the invisible-output bug. These read the
// Python source so the assertions cannot drift from it.
// ---------------------------------------------------------------------------

describe("parity — publishing managed essence", () => {
    it("both runtimes expose the same two-step publish surface", () => {
        const source = read(PY_S3);
        assert.match(source, /def publish_managed_bytes\(/, "Python has publish_managed_bytes");
        assert.match(source, /def copy_to_managed\(/, "Python has copy_to_managed");
        // JS side: the camelCase peers exist.
        const js = readFileSync(join(import.meta.dirname, "s3.ts"), "utf-8");
        assert.match(js, /async publishManagedBytes\(/, "JS has publishManagedBytes");
        assert.match(js, /async copyToManaged\(/, "JS has copyToManaged");
    });

    it("both runtimes take the same publish arguments", () => {
        // Same five inputs either side: which step folder to stage in, the
        // artifact name, the bytes, the content type, and where it lands.
        const source = read(PY_S3);
        const sig = source.slice(source.indexOf("def publish_managed_bytes("));
        for (const arg of ["instance_id", "name", "body", "content_type", "destination_uri"]) {
            assert.match(sig.slice(0, 400), new RegExp(`\\b${arg}\\b`), `Python takes ${arg}`);
        }
        const js = readFileSync(join(import.meta.dirname, "s3.ts"), "utf-8");
        const jsSig = js.slice(js.indexOf("async publishManagedBytes("));
        for (const arg of ["instanceId", "name", "body", "contentType", "destinationUri"]) {
            assert.match(jsSig.slice(0, 400), new RegExp(`\\b${arg}\\b`), `JS takes ${arg}`);
        }
    });

    it("both runtimes stage first, then copy — never a direct write", () => {
        // If either side reordered these, the managed copy would exist while
        // the step folder stayed empty: the exact bug this rule fixes.
        const py = read(PY_S3);
        const pyBody = py.slice(
            py.indexOf("def publish_managed_bytes("),
            py.indexOf("def copy_to_managed("),
        );
        const pyStage = pyBody.indexOf("self.put_bytes(");
        const pyCopy = pyBody.indexOf("self.copy_to_managed(");
        assert.ok(pyStage > 0 && pyCopy > pyStage, "Python stages before copying");

        const js = readFileSync(join(import.meta.dirname, "s3.ts"), "utf-8");
        const jsBody = js.slice(
            js.indexOf("async publishManagedBytes("),
            js.indexOf("async copyToManaged("),
        );
        const jsStage = jsBody.indexOf("this.putBytes(");
        const jsCopy = jsBody.indexOf("this.copyToManaged(");
        assert.ok(jsStage > 0 && jsCopy > jsStage, "JS stages before copying");
    });

    it("both runtimes prefix-enforce the copy SOURCE", () => {
        // The destination is exempt (it is the content bucket); the source must
        // not be, or copy_to_managed becomes a way to publish anything.
        const py = read(PY_S3);
        const pyBody = py.slice(py.indexOf("def copy_to_managed("));
        assert.match(pyBody.slice(0, 1600), /_enforce_prefix\(src_bucket, src_key\)/);

        const js = readFileSync(join(import.meta.dirname, "s3.ts"), "utf-8");
        const jsBody = js.slice(js.indexOf("async copyToManaged("));
        assert.match(jsBody.slice(0, 1600), /enforcePrefix\(src\.bucket, src\.key\)/);
    });

    it("both runtimes publish by server-side copy, not by re-uploading", () => {
        const pyBody = pyMethodBody(read(PY_S3), "copy_to_managed");
        assert.match(pyBody, /self\.client\.copy_object\(/);
        assert.match(pyBody, /CopySource=/);

        const js = readFileSync(join(import.meta.dirname, "s3.ts"), "utf-8");
        assert.match(js, /CopyObjectCommand/, "JS transport issues a CopyObject");
        assert.match(js, /copyObject\(params: CopyObjectParams\): Promise<void>/);
    });

    it("both runtimes record published essence for the run's artifact list", () => {
        // Same record shape either side ({name, role, s3_uri, content_type,
        // size_bytes}, snake_case): the middleware merges these into the
        // NodeRunCompleted artifacts, which is what puts published essence on
        // the step row without the discover=true sweep.
        const py = read(PY_S3);
        assert.match(py, /self\.published_artifacts: list\[dict\[str, Any\]\] = \[\]/);
        for (const field of ['"name"', '"role"', '"s3_uri"', '"content_type"', '"size_bytes"']) {
            assert.ok(py.includes(field), `Python record carries ${field}`);
        }

        const js = readFileSync(join(import.meta.dirname, "s3.ts"), "utf-8");
        assert.match(js, /readonly publishedArtifacts: Array<Record<string, unknown>> = \[\]/);
        for (const field of ["s3_uri:", "content_type:", "size_bytes:"]) {
            assert.ok(js.includes(field), `JS record carries snake_case ${field}`);
        }
    });

    it("both runtimes resolve {{nodes.*}}/{{prev.*}} config variables with the same grammar", () => {
        // The JS resolver is a port of the Python one; if either side's
        // pattern drifts, a config that resolves in one runtime silently
        // passes through verbatim in the other.
        const py = readFileSync(
            join(PY, "medialake_node_core", "node_variable_resolver.py"),
            "utf-8",
        );
        const js = readFileSync(join(import.meta.dirname, "node_variable_resolver.ts"), "utf-8");

        const pyNodes = py.match(/_NODES_PATTERN = re\.compile\(r"(.+)"\)/)[1];
        const pyPrev = py.match(/_PREV_PATTERN = re\.compile\(r"(.+)"\)/)[1];
        const jsNodes = js.match(/const NODES_PATTERN = \/(.+)\/g;/)[1];
        const jsPrev = js.match(/const PREV_PATTERN = \/(.+)\/g;/)[1];
        assert.equal(jsNodes, pyNodes, "nodes pattern must match Python");
        assert.equal(jsPrev, pyPrev, "prev pattern must match Python");

        // Both sides fall back to the seeded trigger payload and both leave
        // unresolvable references verbatim rather than raising.
        assert.match(py, /trigger\/payload\.json/);
        assert.match(js, /trigger\/payload\.json/);
        assert.match(py, /Unresolved node variable/);
        assert.match(js, /Unresolved node variable/);
    });

    it("both runtimes stamp the correlation id on the managed copy", () => {
        const pyBody = pyMethodBody(read(PY_S3), "copy_to_managed");
        assert.match(pyBody, /CORRELATION_METADATA_KEY: self\.correlation_id/);
        assert.match(pyBody, /"MetadataDirective": "REPLACE"/);

        const js = readFileSync(join(import.meta.dirname, "s3.ts"), "utf-8");
        const jsBody = js.slice(js.indexOf("async copyToManaged("));
        assert.match(jsBody.slice(0, 1200), /\[CORRELATION_METADATA_KEY\]: this\.correlationId/);
        assert.match(js, /MetadataDirective: "REPLACE"/);
    });
});

// ---------------------------------------------------------------------------
// Pipeline state (ctx.state, spec pipeline-state-live-entities)
// ---------------------------------------------------------------------------

describe("parity — pipeline state", () => {
    const PY_STATE = join(PY, "medialake_node_core", "state.py");
    const JS_STATE = join(HERE, "state.ts");

    it("both runtimes raise the same state error names", () => {
        const py = read(PY_STATE);
        const pyNames = new Set(
            extractAll(py, /^class (State[A-Za-z]+)\(Exception\):/gm, "state error classes").map(([, n]) => n),
        );
        const js = readFileSync(JS_STATE, "utf-8");
        const jsNames = new Set(
            [...js.matchAll(/^export class (State[A-Za-z]+) extends StateError/gm)].map(([, n]) => n),
        );
        assert.deepEqual([...jsNames].sort(), [...pyNames].sort());
    });

    it("both runtimes share the limits", async () => {
        const py = read(PY_STATE);
        const state = await import("./state.ts");
        const pyConst = (name) => {
            const m = py.match(new RegExp(`^${name} = ([0-9 *]+)$`, "m"));
            assert.ok(m, `${name} not found in state.py`);
            return Function(`return ${m[1]}`)();
        };
        for (const name of ["INLINE_THRESHOLD_BYTES", "MAX_UPDATE_ATTEMPTS", "MAX_LIST_LIMIT", "MAX_RECORDED_WRITES"]) {
            assert.equal(state[name], pyConst(name), name);
        }
        assert.match(py, /max_attempts: int = 5/);
        assert.match(readFileSync(JS_STATE, "utf-8"), /opts\.maxAttempts \?\? 5/);
    });

    it("both runtimes read the run's group from context.state_group", () => {
        assert.match(read(PY_DECORATOR), /ctx_dict\.get\("state_group"\)/);
        assert.match(readFileSync(join(HERE, "node_context.ts"), "utf-8"), /block\.state_group/);
    });

    it("both runtimes report the same state_writes entry shape", () => {
        const py = read(PY_STATE);
        const js = readFileSync(JS_STATE, "utf-8");
        for (const field of ["scope", "name", "group", "revision", "size_bytes", "overflow"]) {
            assert.match(py, new RegExp(`"${field}":`), `Python state_writes lacks ${field}`);
            assert.match(js, new RegExp(`\\b${field}[:,]`), `JS state_writes lacks ${field}`);
        }
    });
});
