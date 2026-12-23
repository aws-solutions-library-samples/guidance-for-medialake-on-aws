/**
 * The current invocation's logger, reachable from code that has no `ctx`.
 *
 * Peer of the Python middleware's `log_context`. `nodeHandler` runs the whole
 * invocation inside `runWithLogger`, so middleware helpers that log from module
 * scope (the SigV4 fallback warning in `http.ts`) write through the run's
 * structured logger and carry its identity — `node_run_id` above all, which is
 * what the per-step log reader filters on. `AsyncLocalStorage` follows the
 * invocation across awaits and never leaks into the next one.
 */

import { AsyncLocalStorage } from "node:async_hooks";

import type { NodeLogger } from "./node_context.ts";

const storage = new AsyncLocalStorage<NodeLogger>();

/** Run `fn` with `logger` as the current invocation's logger. */
export function runWithLogger<T>(logger: NodeLogger, fn: () => Promise<T>): Promise<T> {
    return storage.run(logger, fn);
}

/** The current invocation's logger, or undefined outside one. */
export function currentLogger(): NodeLogger | undefined {
    return storage.getStore();
}

// ---------------------------------------------------------------------------
// The run this invocation is a step of
// ---------------------------------------------------------------------------

const executionScope = new AsyncLocalStorage<string>();

/**
 * Run `fn` as a step of the pipeline run `executionId`. `signedFetch` reads it to name
 * the run on calls to Media Lake services (`EXECUTION_ID_HEADER` in `http.ts`), so
 * every client a node uses carries it without being handed the context. An empty id
 * sets nothing.
 */
export function runWithExecution<T>(executionId: string | undefined, fn: () => Promise<T>): Promise<T> {
    return executionId ? executionScope.run(executionId, fn) : fn();
}

/** The pipeline run the current invocation is a step of, or undefined outside one. */
export function currentExecutionId(): string | undefined {
    return executionScope.getStore();
}

// ---------------------------------------------------------------------------
// The handler's scope
// ---------------------------------------------------------------------------

/**
 * Raised inside handler code that is still running after the timeout guard ended
 * its invocation, when it tries to write. The step has already failed and its
 * error.json is written; a late write would leave output behind a failed step.
 */
export class HandlerAbandonedError extends Error {
    constructor(what: string) {
        super(`refused ${what}: the timeout guard already ended this invocation`);
        this.name = "HandlerAbandonedError";
    }
}

const handlerScope = new AsyncLocalStorage<AbortSignal>();

/**
 * Run the handler with `signal` as its scope. Everything the handler starts
 * (awaits, timers, callbacks) inherits it; the middleware's own work outside
 * this call does not.
 */
export function runAsHandler<T>(signal: AbortSignal, fn: () => T): T {
    return handlerScope.run(signal, fn);
}

/** Throw `HandlerAbandonedError` when called from a handler the guard ended. */
export function refuseIfAbandoned(what: string): void {
    if (handlerScope.getStore()?.aborted) throw new HandlerAbandonedError(what);
}
