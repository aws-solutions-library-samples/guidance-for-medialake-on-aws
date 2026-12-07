/**
 * Keeping credential values out of everything a node run writes — peer of
 * Python's `medialake_node_core/redaction.py`.
 *
 * A node that uses a secret holds it in memory for one invocation. It must not
 * reach log lines, `error.json`, `output.json` or any other S3 document, events,
 * the error the wrapper throws (which becomes the Step Functions `Cause`), or a
 * serialised context.
 *
 * One `Redactor` per invocation, held process-wide (`activate` / `deactivate`):
 * a Lambda runs one invocation at a time, and module scope is what helpers that
 * have no `ctx` can reach.
 *
 * `register` derives every form a secret is likely to appear in: the raw value,
 * its JSON-escaped forms, and its URL-encoded forms (Python's `quote` and
 * `quote_plus`, character for character). A JSON secret contributes each string
 * leaf. Values shorter than `MIN_SECRET_LENGTH` are refused: a two-letter "key"
 * would be scrubbed out of every word it occurs in.
 *
 * Sinks: the structured logger and `process.stdout`/`stderr` writes (scrubbed),
 * S3 writes (`assertNoSecret` REFUSES — a node putting its own key in its output
 * has a bug), the documents and events the middleware composes, and the thrown
 * error (`scrub` / `redact` / `scrubbedError`).
 */

import { NodeContractError } from "./errors.ts";

export const MIN_SECRET_LENGTH = 6;

/** A credential too short to be scrubbed safely — refused rather than half-hidden. */
export class SecretTooShortError extends Error {
    constructor(message: string) {
        super(message);
        this.name = "SecretTooShortError";
    }
}

/** A node tried to persist a credential. The write is refused; the step fails. */
export class CredentialLeakError extends NodeContractError {
    constructor(message: string) {
        super(message);
        this.name = "CredentialLeakError";
    }
}

const replacement = (label: string): string => `[REDACTED:${label}]`;

/** Python's `urllib.parse.quote(s, safe="")`: everything but `A-Za-z0-9_.-~` escaped. */
export function pythonQuote(value: string): string {
    return encodeURIComponent(value).replace(
        /[!'()*]/g,
        (c) => `%${c.charCodeAt(0).toString(16).toUpperCase()}`,
    );
}

/** Python's `urllib.parse.quote_plus(s)`: `quote` with spaces as `+`. */
export function pythonQuotePlus(value: string): string {
    return pythonQuote(value).replace(/%20/g, "+");
}

/** JSON-escaped body of a string, as Python's `json.dumps` (ASCII-only) writes it. */
function jsonAsciiEscaped(value: string): string {
    return JSON.stringify(value)
        .slice(1, -1)
        .replace(/[\u007f-\uffff]/g, (c) => `\\u${c.charCodeAt(0).toString(16).padStart(4, "0")}`);
}

function stringLeaves(value: unknown): string[] {
    if (typeof value === "string") return [value];
    if (Array.isArray(value)) return value.flatMap(stringLeaves);
    if (value !== null && typeof value === "object") return Object.values(value).flatMap(stringLeaves);
    return [];
}

export class Redactor {
    private forms = new Map<string, string>();
    private ordered: Array<[string, string]> = [];
    private byteForms: Buffer[] = [];

    get active(): boolean {
        return this.forms.size > 0;
    }

    /** Record `value` (and its derived forms) as a secret labelled `label`. */
    register(value: string, opts: { label: string }): void {
        if (typeof value !== "string") throw new TypeError("a secret must be a string");
        const candidates = [value];
        const stripped = value.trim();
        if (stripped.startsWith("{") || stripped.startsWith("[")) {
            try {
                candidates.push(...stringLeaves(JSON.parse(stripped)));
            } catch {
                /* not JSON */
            }
        }
        for (const [index, candidate] of candidates.entries()) {
            if (candidate.length < MIN_SECRET_LENGTH) {
                if (index === 0) {
                    throw new SecretTooShortError(
                        `the credential for '${opts.label}' is shorter than ${MIN_SECRET_LENGTH} ` +
                            "characters and cannot be handled safely",
                    );
                }
                continue;
            }
            for (const form of [
                candidate,
                JSON.stringify(candidate).slice(1, -1),
                jsonAsciiEscaped(candidate),
                pythonQuote(candidate),
                pythonQuotePlus(candidate),
                encodeURIComponent(candidate),
            ]) {
                if (form && !this.forms.has(form)) this.forms.set(form, replacement(opts.label));
            }
        }
        // Longest first, so a secret that contains another is replaced whole.
        this.ordered = [...this.forms.entries()].sort((a, b) => b[0].length - a[0].length);
        this.byteForms = this.ordered.map(([form]) => Buffer.from(form, "utf8"));
    }

    /** Take on every form `other` scrubs (an abandoned invocation's secrets). */
    adopt(other: Redactor): void {
        for (const [form, repl] of other.forms) if (!this.forms.has(form)) this.forms.set(form, repl);
        this.ordered = [...this.forms.entries()].sort((a, b) => b[0].length - a[0].length);
        this.byteForms = this.ordered.map(([form]) => Buffer.from(form, "utf8"));
    }

    contains(data: string | Uint8Array | null | undefined): boolean {
        if (!this.active || !data || data.length === 0) return false;
        if (typeof data === "string") return this.ordered.some(([form]) => data.includes(form));
        // Bytes: search the UTF-8 encoding of each form in place. A view over the
        // same memory, never a copy: this runs on every S3 write a node makes,
        // and a media artifact can be hundreds of megabytes.
        const view = Buffer.from(data.buffer, data.byteOffset, data.byteLength);
        return this.byteForms.some((form) => view.indexOf(form) !== -1);
    }

    scrub(text: string): string {
        if (!this.active || typeof text !== "string" || text.length === 0) return text;
        let out = text;
        for (const [form, repl] of this.ordered) {
            if (out.includes(form)) out = out.split(form).join(repl);
        }
        return out;
    }

    /** A copy of `value` with every secret scrubbed out of every string in it. */
    redact<T>(value: T): T {
        if (!this.active) return value;
        return redactWith(this, value) as T;
    }
}

function redactWith(red: Redactor, value: unknown): unknown {
    if (typeof value === "string") return red.scrub(value);
    if (Array.isArray(value)) return value.map((v) => redactWith(red, v));
    if (value !== null && typeof value === "object" && !(value instanceof Uint8Array)) {
        const out: Record<string, unknown> = {};
        for (const [k, v] of Object.entries(value)) out[red.scrub(k)] = redactWith(red, v);
        return out;
    }
    return value;
}

// ---------------------------------------------------------------------------
// The invocation's redactor
// ---------------------------------------------------------------------------

let currentRedactor: Redactor | null = null;
let originalWrites: {
    out: typeof process.stdout.write;
    err: typeof process.stderr.write;
    wrappedOut: typeof process.stdout.write;
    wrappedErr: typeof process.stderr.write;
} | null = null;

function wrapStream(stream: NodeJS.WriteStream, original: typeof process.stdout.write): typeof process.stdout.write {
    return function (this: unknown, chunk: unknown, ...rest: unknown[]) {
        const clean = typeof chunk === "string" ? scrub(chunk) : chunk;
        return (original as (...a: unknown[]) => boolean).call(stream, clean, ...rest);
    } as typeof process.stdout.write;
}

/**
 * Install `redactor` (or a fresh one) as the current invocation's, and scrub
 * `process.stdout` / `process.stderr` writes — a node's `console.log` — until
 * `deactivate`.
 */
/**
 * Redactors of invocations that ended while handler code may still be running
 * (the timeout guard stops the WRAPPER waiting, not the handler: JS has no
 * preemption). That code can resume and log during a later invocation, so every
 * later redactor keeps scrubbing these secrets. Bounded: the oldest is dropped
 * first.
 */
const ABANDONED_LIMIT = 16;
const abandoned: Redactor[] = [];

export function activate(redactor?: Redactor): Redactor {
    currentRedactor = redactor ?? new Redactor();
    for (const old of abandoned) currentRedactor.adopt(old);
    if (originalWrites === null) {
        const out = process.stdout.write;
        const err = process.stderr.write;
        const wrappedOut = wrapStream(process.stdout, out);
        const wrappedErr = wrapStream(process.stderr, err);
        originalWrites = { out, err, wrappedOut, wrappedErr };
        process.stdout.write = wrappedOut;
        process.stderr.write = wrappedErr;
    }
    return currentRedactor;
}

/**
 * End an invocation whose handler code may still be running. The redactor stays
 * active (streams stay wrapped) so that code's output is still scrubbed, and its
 * secrets are carried into every later invocation's redactor.
 */
export function abandon(): void {
    if (currentRedactor === null) return;
    abandoned.push(currentRedactor);
    if (abandoned.length > ABANDONED_LIMIT) abandoned.shift();
}

/** Drop the current redactor and restore the streams. */
export function deactivate(): void {
    currentRedactor = null;
    if (originalWrites !== null) {
        // Only undo our own wrapper: something that replaced the stream since (a
        // test's capture, another library) owns it now. Python's
        // `_unwrap_std_streams` does the same.
        if (process.stdout.write === originalWrites.wrappedOut) process.stdout.write = originalWrites.out;
        if (process.stderr.write === originalWrites.wrappedErr) process.stderr.write = originalWrites.err;
        originalWrites = null;
    }
}

/** Forget abandoned redactors (tests). */
export function _resetAbandonedForTests(): void {
    abandoned.length = 0;
}

export function current(): Redactor | null {
    return currentRedactor;
}

export function scrub(text: string): string {
    return currentRedactor ? currentRedactor.scrub(text) : text;
}

export function redact<T>(value: T): T {
    return currentRedactor ? currentRedactor.redact(value) : value;
}

/** Refuse to persist `data` if it contains a registered secret. `where` is never the data. */
export function assertNoSecret(data: string | Uint8Array, opts: { where: string }): void {
    if (currentRedactor?.contains(data)) {
        throw new CredentialLeakError(
            `refusing to write a credential to ${opts.where}: a node's output contained the ` +
                "value of an API key it was given",
        );
    }
}

/**
 * `err` if it carries no secret; otherwise a same-named error with a clean
 * message and stack and no `cause` (an HTTP library's cause is exactly where a
 * URL with `?api_key=` ends up). The name is kept: Step Functions matches on it.
 */
export function scrubbedError(err: unknown): unknown {
    const red = currentRedactor;
    if (!red?.active || !(err instanceof Error)) return err;
    const causeText = (e: unknown, depth = 0): string =>
        e instanceof Error && depth < 8 ? `${e.message}\n${e.stack ?? ""}\n${causeText((e as { cause?: unknown }).cause, depth + 1)}` : "";
    if (!red.contains(causeText(err))) return err;
    const clean = new Error(red.scrub(err.message));
    Object.setPrototypeOf(clean, Object.getPrototypeOf(err));
    clean.name = err.name;
    clean.stack = err.stack ? red.scrub(err.stack) : undefined;
    return clean;
}
