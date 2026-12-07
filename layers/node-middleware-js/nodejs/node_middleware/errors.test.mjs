/**
 * Conformance tests for the contract error classes.
 *
 * Proves:
 * - Every contract class sets `error.name` explicitly to the contract class
 *   name — the default `"Error"` is a test failure. The Node Lambda runtime
 *   serialises `error.name` into `errorType`, which Step Functions surfaces
 *   as the `Error` field that Retry/Catch matchers key on.
 * - The name survives property mangling (does not rely on constructor.name).
 * - classifyError maps thrown values onto the taxonomy with correct
 *   retryability and the honest `classified` flag.
 * - buildErrorOutput (via nodeHandler) puts the contract class name in
 *   `error.code` — the SFN-matchable field on the output contract.
 *
 * Run with:
 *   cd layers/node-middleware-js/nodejs/node_middleware
 *   node --experimental-strip-types --test errors.test.mjs
 */

import { describe, it } from "node:test";
import assert from "node:assert/strict";

const {
    NodeThrottledError,
    NodeTransientError,
    NodePermanentError,
    NodeTimeoutError,
    NodeContractError,
    NodeCredentialError,
    NodeExecutionError,
    classifyError,
    raiseContractError,
    CONTRACT_ERROR_NAMES,
    CONTRACT_ERROR_CLASSES,
    RETRYABLE_ERROR_CLASSES,
} = await import("./index.ts");

const CONTRACT_CLASSES = [
    [NodeThrottledError, "NodeThrottledError"],
    [NodeTransientError, "NodeTransientError"],
    [NodePermanentError, "NodePermanentError"],
    [NodeTimeoutError, "NodeTimeoutError"],
    [NodeContractError, "NodeContractError"],
    [NodeCredentialError, "NodeCredentialError"],
    [NodeExecutionError, "NodeExecutionError"],
];

// ---------------------------------------------------------------------------
// 1. error.name survives to a Step-Functions-matchable Error field
// ---------------------------------------------------------------------------

describe("Contract error classes — error.name is SFN-matchable", () => {
    it("every class sets error.name explicitly (default 'Error' is a failure)", () => {
        for (const [Cls, expectedName] of CONTRACT_CLASSES) {
            const err = new Cls("boom");
            assert.notEqual(
                err.name,
                "Error",
                `${expectedName} must set error.name explicitly — the default "Error" never matches an SFN Retry/Catch rule`,
            );
            assert.equal(err.name, expectedName);
        }
    });

    it("error.name matches the class name (parity with constructor.name)", () => {
        for (const [Cls, expectedName] of CONTRACT_CLASSES) {
            const err = new Cls("boom");
            assert.equal(err.name, err.constructor.name);
            assert.equal(err.constructor.name, expectedName);
        }
    });

    it("name is an own property — survives minification of constructor.name", () => {
        for (const [Cls, expectedName] of CONTRACT_CLASSES) {
            const err = new Cls("boom");
            // The Lambda runtime reads err.name when building errorType.
            // An own-property name (not inherited from Error.prototype)
            // survives even when a bundler mangles the class identifier.
            assert.ok(
                Object.prototype.hasOwnProperty.call(err, "name"),
                `${expectedName} must set name as an own property`,
            );
            // Simulate what the Node Lambda runtime does: serialise the
            // thrown error. errorType := error.name — the SFN Error field.
            const errorType = err.name;
            assert.equal(errorType, expectedName);
        }
    });

    it("all classes are instanceof Error and carry the message", () => {
        for (const [Cls] of CONTRACT_CLASSES) {
            const err = new Cls("the message");
            assert.ok(err instanceof Error);
            assert.equal(err.message, "the message");
        }
    });
});

// ---------------------------------------------------------------------------
// 2. classifyError — taxonomy mapping, retryability, classified flag
// ---------------------------------------------------------------------------

describe("classifyError — contract taxonomy", () => {
    it("contract errors classify onto their own name", () => {
        for (const [Cls, expectedName] of CONTRACT_CLASSES) {
            const { errorClass, classified } = classifyError(new Cls("x"));
            assert.equal(errorClass, expectedName);
            // An explicitly-thrown contract class is classified; an explicitly
            // thrown NodeExecutionError is honest about not knowing (as in Python).
            assert.equal(classified, expectedName !== "NodeExecutionError");
        }
    });

    it("retryability agrees with the contract table", () => {
        const expected = {
            NodeThrottledError: true,
            NodeTransientError: true,
            NodeTimeoutError: true,
            NodeExecutionError: true,
            NodePermanentError: false,
            NodeContractError: false,
            NodeCredentialError: false,
        };
        for (const [Cls, name] of CONTRACT_CLASSES) {
            const { retryable } = classifyError(new Cls("x"));
            assert.equal(retryable, expected[name], `${name} retryable mismatch`);
        }
        // The exported set matches too.
        for (const [name, val] of Object.entries(expected)) {
            assert.equal(RETRYABLE_ERROR_CLASSES.has(name), val);
        }
    });

    it("well-known error names map onto contract classes (Python parity)", () => {
        const cases = [
            ["ThrottlingError", "NodeThrottledError"],
            ["TooManyRequestsException", "NodeThrottledError"],
            ["ServiceUnavailableError", "NodeTransientError"],
            ["ConnectionError", "NodeTransientError"],
            ["TimeoutError", "NodeTimeoutError"],
            ["SecretResolutionError", "NodeCredentialError"],
            ["ValidationError", "NodeContractError"],
            ["PrefixViolationError", "NodeContractError"],
        ];
        for (const [rawName, expectedClass] of cases) {
            const err = new Error("x");
            err.name = rawName;
            const { errorClass, classified } = classifyError(err);
            assert.equal(errorClass, expectedClass, `${rawName} → ${expectedClass}`);
            assert.equal(classified, true);
        }
    });

    it("a Models Service failure is classified by its status (Python parity)", () => {
        const cases = [
            [400, "NodePermanentError", false],
            [404, "NodePermanentError", false],
            [422, "NodePermanentError", false],
            [401, "NodeCredentialError", false],
            [403, "NodeCredentialError", false],
            [429, "NodeThrottledError", true],
            [503, "NodeTransientError", true],
        ];
        for (const [statusCode, expectedClass, expectedRetryable] of cases) {
            const err = new Error("Model reference 'twelvelabs/pegasus1.5' not found");
            err.name = "ModelInvocationError";
            err.statusCode = statusCode;
            const { errorClass, classified, retryable } = classifyError(err);
            assert.equal(errorClass, expectedClass, `${statusCode} → ${expectedClass}`);
            assert.equal(classified, true);
            assert.equal(retryable, expectedRetryable);
        }
        // No status: the request never reached the service — not guessed at.
        const bare = new Error("model reference empty");
        bare.name = "ModelInvocationError";
        assert.equal(classifyError(bare).errorClass, "NodeExecutionError");
    });

    it("unrecognized failures fall back to NodeExecutionError with classified:false", () => {
        for (const weird of [new Error("plain"), new SyntaxError("json"), "a string", 42, null, undefined]) {
            const { errorClass, classified, retryable } = classifyError(weird);
            assert.equal(errorClass, "NodeExecutionError");
            assert.equal(classified, false);
            assert.equal(retryable, true, "fallback is retryable (transient-capped)");
        }
    });

    it("CONTRACT_ERROR_NAMES lists exactly the six classes + the fallback", () => {
        assert.deepEqual(
            [...CONTRACT_ERROR_NAMES].sort(),
            [
                "NodeContractError",
                "NodeCredentialError",
                "NodeExecutionError",
                "NodePermanentError",
                "NodeThrottledError",
                "NodeTimeoutError",
                "NodeTransientError",
            ],
        );
    });
});

// ---------------------------------------------------------------------------
// 3. raiseContractError — the no-swallow mechanism
// ---------------------------------------------------------------------------
//
// The THROWN error's name is what Lambda reports as `errorType` and what Step
// Functions matches in `ErrorEquals`, so this is the mechanism the generated
// ASL's Retry/Catch blocks depend on. A node that returned a failure payload
// instead of throwing would be invisible to them: the state machine would carry
// on as though the step had succeeded.
//
// End-to-end behaviour through the wrapper lives in node_handler.test.mjs.

describe("raiseContractError", () => {
    it("throws an error whose NAME is the contract class", () => {
        for (const [, expectedName] of CONTRACT_CLASSES) {
            assert.throws(
                () => raiseContractError(expectedName, "boom"),
                (err) => {
                    assert.equal(err.name, expectedName);
                    assert.equal(err.message, "boom");
                    return true;
                },
            );
        }
    });

    it("rethrows the ORIGINAL instance when it already is the target class", () => {
        const original = new NodePermanentError("original message");
        assert.throws(
            () => raiseContractError("NodePermanentError", "rewritten", original),
            (err) => {
                // Preserving the instance preserves its stack — the rewritten
                // message would otherwise cost the original trace.
                assert.equal(err, original);
                assert.equal(err.message, "original message");
                return true;
            },
        );
    });

    it("attaches the original as `cause` when reclassifying", () => {
        const original = new TypeError("undefined is not a function");
        assert.throws(
            () => raiseContractError("NodeExecutionError", "wrapped", original),
            (err) => {
                assert.equal(err.name, "NodeExecutionError");
                assert.equal(err.cause, original);
                return true;
            },
        );
    });

    it("falls back to NodeExecutionError for an unknown class name", () => {
        // Fail-closed on the honest fallback rather than throwing a bare Error,
        // whose name ("Error") matches nothing in the ASL.
        assert.throws(
            () => raiseContractError("NotAContractClass", "x"),
            (err) => {
                assert.equal(err.name, "NodeExecutionError");
                return true;
            },
        );
    });

    it("CONTRACT_ERROR_CLASSES maps every name to a constructor", () => {
        for (const name of CONTRACT_ERROR_NAMES) {
            const Ctor = CONTRACT_ERROR_CLASSES[name];
            assert.equal(typeof Ctor, "function", `${name} must map to a constructor`);
            assert.equal(new Ctor("m").name, name);
        }
    });
});

// ---------------------------------------------------------------------------
// Contract tables — the code tables ARE contracts/errors/error-classes.json's
// ---------------------------------------------------------------------------

describe("classification tables equal the contract file", async () => {
    const { readFileSync } = await import("node:fs");
    const { fileURLToPath } = await import("node:url");
    const errors = await import("./errors.ts");
    const registry = JSON.parse(
        readFileSync(
            fileURLToPath(new URL("../../../../contracts/errors/error-classes.json", import.meta.url)),
            "utf8",
        ),
    );
    const perClass = (key) =>
        Object.fromEntries(registry.classes.flatMap((c) => (c[key] ?? []).map((v) => [v, c.name])));

    it("name aliases", () => assert.deepEqual({ ...errors.NAME_ALIASES }, perClass("aliases")));
    it("AWS error codes", () => assert.deepEqual({ ...errors.AWS_ERROR_CODES }, perClass("awsErrorCodes")));
    it("HTTP statuses", () => assert.deepEqual({ ...errors.HTTP_STATUS }, perClass("httpStatus")));
    it("syscall codes", () => assert.deepEqual({ ...errors.SYSCALL_CODES }, perClass("syscallCodes")));
    it("unclassified lists", () => {
        const { unclassified } = registry.classification;
        assert.deepEqual([...errors.UNCLASSIFIED_RETRYABLE].sort(), [...unclassified.retryable].sort());
        assert.deepEqual([...errors.UNCLASSIFIED_NON_RETRYABLE].sort(), [...unclassified.nonRetryable].sort());
    });
    it("Models Service rule", () => {
        assert.equal(errors.MODELS_ERROR_NAME, registry.classification.modelsService.errorName);
        assert.equal(
            errors.MODELS_OTHER_CLIENT_ERROR,
            registry.classification.modelsService.otherClientErrorClass,
        );
    });
});

describe("classification rules", () => {
    it("a TypeError is a handler bug: permanent, unclassified", () => {
        assert.deepEqual(classifyError(new TypeError("x.y of undefined")), {
            errorClass: "NodePermanentError",
            classified: false,
            retryable: false,
        });
    });

    it("fetch's network failure with an unlisted code stays retryable, not a bug", () => {
        const coded = (code) => new TypeError("fetch failed", { cause: Object.assign(new Error(code), { code }) });
        for (const err of [
            coded("EHOSTUNREACH"),
            coded("ENETUNREACH"),
            coded("UND_ERR_CLOSED"),
            new TypeError("fetch failed", {
                cause: new AggregateError([Object.assign(new Error("a"), { code: "ECONNREFUSED" })], ""),
            }),
        ]) {
            const r = classifyError(err);
            assert.equal(r.errorClass, "NodeExecutionError", err.cause.code ?? "AggregateError");
            assert.equal(r.retryable, true);
            assert.equal(r.classified, false);
        }
        // A TypeError from handler code (no coded cause) is still a permanent bug.
        assert.equal(classifyError(new TypeError("x is not a function")).errorClass, "NodePermanentError");
        assert.equal(classifyError(new TypeError("y", { cause: new Error("no code") })).errorClass, "NodePermanentError");
    });

    it("fetch's network failure (TypeError with a coded cause) is transient, not a bug", () => {
        const err = new TypeError("fetch failed", { cause: Object.assign(new Error("reset"), { code: "ECONNRESET" }) });
        assert.equal(classifyError(err).errorClass, "NodeTransientError");
        const slow = new TypeError("fetch failed", { cause: { code: "UND_ERR_HEADERS_TIMEOUT" } });
        assert.equal(classifyError(slow).errorClass, "NodeTimeoutError");
    });

    for (const [status, expected, classified] of [
        [400, "NodePermanentError", true],
        [422, "NodePermanentError", true],
        [408, "NodeTimeoutError", true],
        [404, "NodeExecutionError", false],
        [409, "NodeExecutionError", false],
    ]) {
        it(`HTTP ${status} → ${expected}`, () => {
            const err = Object.assign(new Error("http"), { status });
            assert.equal(classifyError(err).errorClass, expected);
            assert.equal(classifyError(err).classified, classified);
        });
    }

    it("a Models Service 404 is permanent; its 408 a timeout", async () => {
        const { ModelInvocationError } = await import("./models.ts");
        const notFound = new ModelInvocationError("nope", { statusCode: 404 });
        assert.equal(classifyError(notFound).errorClass, "NodePermanentError");
        const slow = new ModelInvocationError("slow", { statusCode: 408 });
        assert.equal(classifyError(slow).errorClass, "NodeTimeoutError");
    });
});

describe("raiseForStatus", async () => {
    const { raiseForStatus } = await import("./errors.ts");
    const resp = (status, body = "") => ({ status, text: async () => body });

    it("returns on success", async () => {
        assert.equal(await raiseForStatus(resp(204)), undefined);
    });

    for (const [status, expected] of [
        [400, "NodePermanentError"],
        [429, "NodeThrottledError"],
        [403, "NodeCredentialError"],
        [502, "NodeTransientError"],
        [404, "NodeExecutionError"],
    ]) {
        it(`HTTP ${status} throws ${expected}`, async () => {
            await assert.rejects(
                raiseForStatus(resp(status, "body"), { service: "Entity Service", action: "creating" }),
                (err) =>
                    err.name === expected &&
                    err.status === status &&
                    err.message === `Entity Service returned HTTP ${status} creating: body`,
            );
        });
    }

    it("bounds the body excerpt", async () => {
        await assert.rejects(raiseForStatus(resp(400, "x".repeat(5000))), (err) => err.message.length < 600);
    });
});
