/**
 * The JS middleware must notice a rejected PutEvents entry.
 *
 * PutEvents reports a rejected entry as FailedEntryCount > 0 on an HTTP 200.
 * publishEvent used to discard the response, so a dropped NodeRunCompleted —
 * the only transport for a step's metered units — read as success. The verdict
 * is now inspected (reportRejectedEntries) and every rejection is logged at
 * error level with its ErrorCode, matching the Java/Rust/Python middlewares.
 * Publishing stays best-effort: nothing here throws.
 */

import { describe, it, beforeEach, afterEach } from "node:test";
import assert from "node:assert/strict";

const { reportRejectedEntries } = await import("./node_run_events.ts");

let errors;
let originalError;

beforeEach(() => {
    errors = [];
    originalError = console.error;
    console.error = (...args) => {
        errors.push(args.map(String).join(" "));
    };
});

afterEach(() => {
    console.error = originalError;
});

describe("reportRejectedEntries", () => {
    it("an accepted response logs nothing and returns 0", () => {
        const n = reportRejectedEntries("NodeRunCompleted", {
            FailedEntryCount: 0,
            Entries: [{ EventId: "eb-1" }],
        });
        assert.equal(n, 0);
        assert.deepEqual(errors, []);
    });

    it("a missing verdict (stub transport) counts as accepted", () => {
        assert.equal(reportRejectedEntries("NodeRunCompleted", undefined), 0);
        assert.equal(reportRejectedEntries("NodeRunCompleted", {}), 0);
        assert.deepEqual(errors, []);
    });

    it("a rejected entry is logged at error level with its ErrorCode", () => {
        const n = reportRejectedEntries("NodeRunCompleted", {
            FailedEntryCount: 1,
            Entries: [{ ErrorCode: "ThrottlingException", ErrorMessage: "slow down" }],
        });
        assert.equal(n, 1);
        assert.equal(errors.length, 1);
        assert.match(errors[0], /NodeRunCompleted/);
        assert.match(errors[0], /ThrottlingException/);
        assert.match(errors[0], /slow down/);
    });

    it("only the entries carrying an ErrorCode are reported", () => {
        const n = reportRejectedEntries("NodeRunStarted", {
            FailedEntryCount: 1,
            Entries: [{ EventId: "ok" }, { ErrorCode: "InternalFailure" }],
        });
        assert.equal(n, 1);
        assert.equal(errors.length, 1);
        assert.match(errors[0], /InternalFailure/);
    });

    it("never throws, whatever the verdict looks like", () => {
        assert.doesNotThrow(() =>
            reportRejectedEntries("NodeRunCompleted", { FailedEntryCount: 2, Entries: undefined }),
        );
        assert.doesNotThrow(() => reportRejectedEntries("NodeRunCompleted", { FailedEntryCount: 1 }));
    });
});
