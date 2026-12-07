/**
 * Contract error classes for Media Lake pipeline nodes (JS/TS).
 *
 * The error taxonomy is defined once in `contracts/errors/` and
 * implemented per-runtime. These are the six canonical classes plus the
 * `NodeExecutionError` fallback used for unclassified failures
 * (transient-capped, honestly labeled `classified: false`).
 *
 * CRITICAL: every class sets `error.name` explicitly in its constructor.
 * The Node Lambda runtime serialises a thrown error's `name` into the
 * `errorType` field, which Step Functions surfaces as the `Error` field
 * that Retry/Catch matchers key on. A default `"Error"` name never
 * matches a class-specific Retry rule — so relying on `constructor.name`
 * (which minifiers/bundlers can mangle) is not enough.
 *
 * Retryability parity (mirrors contracts/errors + the Python middleware):
 *
 * | Class                | Retryable | SFN policy                     |
 * |----------------------|-----------|--------------------------------|
 * | NodeThrottledError   | yes       | long backoff + jitter          |
 * | NodeTransientError   | yes       | standard backoff               |
 * | NodeTimeoutError     | yes       | standard backoff               |
 * | NodePermanentError   | no        | zero retries                   |
 * | NodeContractError    | no        | zero retries                   |
 * | NodeCredentialError  | no        | zero retries                   |
 * | NodeExecutionError   | yes       | transient-capped (3 attempts)  |
 *
 * Classification tables live below and equal `contracts/errors/error-classes.json`;
 * `errors.test.mjs` fails when they drift.
 */

// ---------------------------------------------------------------------------
// Contract error classes — error.name MUST be set explicitly so Step
// Functions can match on it in Catch/Retry blocks.
// ---------------------------------------------------------------------------

/** Downstream service throttled the node (rate/quota). Retryable, long backoff. */
export class NodeThrottledError extends Error {
    constructor(message: string) {
        super(message);
        this.name = "NodeThrottledError"; // Explicit — survives to SFN Error field
    }
}

/** Transient infrastructure failure (network blip, 5xx). Retryable. */
export class NodeTransientError extends Error {
    constructor(message: string) {
        super(message);
        this.name = "NodeTransientError";
    }
}

/** Deterministic failure — re-running the same input always fails. Not retryable. */
export class NodePermanentError extends Error {
    constructor(message: string) {
        super(message);
        this.name = "NodePermanentError";
    }
}

/** The node ran out of time (Lambda deadline or downstream timeout). Retryable. */
export class NodeTimeoutError extends Error {
    constructor(message: string) {
        super(message);
        this.name = "NodeTimeoutError";
    }
}

/** The node violated the execution contract (bad I/O shape, prefix escape). Not retryable. */
export class NodeContractError extends Error {
    constructor(message: string) {
        super(message);
        this.name = "NodeContractError";
    }
}

/** Credentials/secrets could not be resolved or were rejected. Not retryable. */
export class NodeCredentialError extends Error {
    constructor(message: string) {
        super(message);
        this.name = "NodeCredentialError";
    }
}

/**
 * Fallback for failures the classifier does not recognize.
 * Retryable, capped at the platform default (3 attempts), and honestly
 * labeled `classified: false` on the wire.
 */
export class NodeExecutionError extends Error {
    constructor(message: string) {
        super(message);
        this.name = "NodeExecutionError";
    }
}

// ---------------------------------------------------------------------------
// Classification
// ---------------------------------------------------------------------------

/** The six canonical contract classes plus the unclassified fallback. */
export const CONTRACT_ERROR_NAMES: readonly string[] = [
    "NodeThrottledError",
    "NodeTransientError",
    "NodePermanentError",
    "NodeTimeoutError",
    "NodeContractError",
    "NodeCredentialError",
    "NodeExecutionError",
];

/** Contract classes whose failures Step Functions should retry. */
export const RETRYABLE_ERROR_CLASSES: ReadonlySet<string> = new Set([
    "NodeThrottledError",
    "NodeTransientError",
    "NodeTimeoutError",
    "NodeExecutionError",
]);

// ---------------------------------------------------------------------------
// Classification tables — the same tables as contracts/errors/error-classes.json
// (`aliases` / `awsErrorCodes` / `httpStatus` / `syscallCodes` per class, plus
// the top-level `classification` block). `errors.test.mjs` fails when this code
// and the contract file disagree; the Python middleware has the same test.
// ---------------------------------------------------------------------------

/**
 * Error class name → contract class. Matched against the error's `name` and
 * every prototype constructor's name, most specific first, so a subclass of a
 * recognised error classifies the same way. Includes the Python spellings; they
 * never occur in JS and are listed so both runtimes hold one table.
 */
export const NAME_ALIASES: Readonly<Record<string, string>> = Object.freeze({
    // NodeThrottledError
    ThrottlingError: "NodeThrottledError",
    ThrottlingException: "NodeThrottledError",
    TooManyRequestsException: "NodeThrottledError",
    Http429: "NodeThrottledError",
    StateConflictExhausted: "NodeThrottledError",
    // NodeTransientError
    ConnectionError: "NodeTransientError",
    ServiceUnavailableError: "NodeTransientError",
    Http5xx: "NodeTransientError",
    SubjectServiceError: "NodeTransientError",
    EndpointConnectionError: "NodeTransientError",
    TransientFetchError: "NodeTransientError",
    StateRevisionConflict: "NodeTransientError",
    StateUnavailable: "NodeTransientError",
    // NodePermanentError
    ValueError: "NodePermanentError",
    NotFoundError: "NodePermanentError",
    UnsupportedMediaError: "NodePermanentError",
    AssetNotFoundError: "NodePermanentError",
    SubjectUnavailableError: "NodePermanentError",
    SubjectUnresolvedError: "NodePermanentError",
    SubjectArchivedError: "NodePermanentError",
    SubjectAmbiguousError: "NodePermanentError",
    SubjectDeniedError: "NodePermanentError",
    SubjectUnavailable: "NodePermanentError",
    SubjectUnresolved: "NodePermanentError",
    SubjectArchived: "NodePermanentError",
    SubjectAmbiguous: "NodePermanentError",
    SubjectDenied: "NodePermanentError",
    SubjectResolutionError: "NodePermanentError",
    // The asset service refused a storage placement or retrieval (asset-storage-tiering):
    // a connector that has not opted in, a read-only bucket, a conflicting change.
    StorageTierRefusedError: "NodePermanentError",
    StorageTierRefused: "NodePermanentError",
    PurposeForbidden: "NodePermanentError",
    PrevReferenceError: "NodePermanentError",
    UnresolvedReferenceError: "NodePermanentError",
    SubjectRefError: "NodePermanentError",
    AssetRefError: "NodePermanentError",
    FetchRefusedError: "NodePermanentError",
    SecretTooShortError: "NodePermanentError",
    StateTooLarge: "NodePermanentError",
    // NodeTimeoutError
    TimeoutError: "NodeTimeoutError",
    NodeTimeout: "NodeTimeoutError",
    AbortError: "NodeTimeoutError",
    Timeout: "NodeTimeoutError",
    ReadTimeout: "NodeTimeoutError",
    ReadTimeoutError: "NodeTimeoutError",
    ConnectTimeoutError: "NodeTimeoutError",
    // NodeContractError
    ValidationError: "NodeContractError",
    SchemaValidationError: "NodeContractError",
    OutputContractError: "NodeContractError",
    PrefixViolationError: "NodeContractError",
    MetadataValidationError: "NodeContractError",
    StateAccessDenied: "NodeContractError",
    StateGroupRequired: "NodeContractError",
    StateNotEnabled: "NodeContractError",
    StateKindMismatch: "NodeContractError",
    // NodeCredentialError
    SecretResolutionError: "NodeCredentialError",
    Http401: "NodeCredentialError",
    Http403: "NodeCredentialError",
    AccessDeniedException: "NodeCredentialError",
});

/** AWS error code (SDK v3 error `name`, or `Code`) → contract class. */
export const AWS_ERROR_CODES: Readonly<Record<string, string>> = Object.freeze({
    ThrottlingException: "NodeThrottledError",
    Throttling: "NodeThrottledError",
    TooManyRequestsException: "NodeThrottledError",
    RequestLimitExceeded: "NodeThrottledError",
    ProvisionedThroughputExceededException: "NodeThrottledError",
    SlowDown: "NodeThrottledError",
    ServiceUnavailable: "NodeTransientError",
    ServiceUnavailableException: "NodeTransientError",
    InternalError: "NodeTransientError",
    InternalServerError: "NodeTransientError",
    AccessDenied: "NodeCredentialError",
    AccessDeniedException: "NodeCredentialError",
    UnauthorizedException: "NodeCredentialError",
    ExpiredTokenException: "NodeCredentialError",
    InvalidClientTokenId: "NodeCredentialError",
});

/**
 * HTTP status → contract class. An exact code, or `"5xx"` for a class. 404 and
 * 409 are deliberately absent: a 404 can be read-after-write lag and a 409 an
 * optimistic-concurrency conflict, both of which a retry can clear.
 */
export const HTTP_STATUS: Readonly<Record<string, string>> = Object.freeze({
    "400": "NodePermanentError",
    "401": "NodeCredentialError",
    "403": "NodeCredentialError",
    "408": "NodeTimeoutError",
    "422": "NodePermanentError",
    "429": "NodeThrottledError",
    "5xx": "NodeTransientError",
});

/**
 * Node.js system / undici error codes → contract class. Read from the error and
 * from its `cause`: Node's `fetch` reports a dropped connection as
 * `TypeError("fetch failed")` with the code on `cause`, so this runs BEFORE the
 * name rules — otherwise a network blip would classify as a handler bug.
 */
export const SYSCALL_CODES: Readonly<Record<string, string>> = Object.freeze({
    ECONNRESET: "NodeTransientError",
    ECONNREFUSED: "NodeTransientError",
    EPIPE: "NodeTransientError",
    EAI_AGAIN: "NodeTransientError",
    ENOTFOUND: "NodeTransientError",
    UND_ERR_SOCKET: "NodeTransientError",
    ETIMEDOUT: "NodeTimeoutError",
    UND_ERR_CONNECT_TIMEOUT: "NodeTimeoutError",
    UND_ERR_HEADERS_TIMEOUT: "NodeTimeoutError",
    UND_ERR_BODY_TIMEOUT: "NodeTimeoutError",
});

/**
 * Names the classifier deliberately cannot attribute to a cause. Reported
 * `classified: false` either way. `KeyError` / `TypeError` / `AttributeError`
 * are almost always handler bugs, which fail identically on every attempt, so
 * they are not retried; `JSONDecodeError` is more often a truncated response.
 */
export const UNCLASSIFIED_RETRYABLE: ReadonlySet<string> = new Set(["JSONDecodeError"]);
export const UNCLASSIFIED_NON_RETRYABLE: ReadonlySet<string> = new Set([
    "KeyError",
    "TypeError",
    "AttributeError",
]);

/**
 * The Models Service answers a 4xx only for a request it will refuse again, so
 * for its client error any 4xx `HTTP_STATUS` does not name is permanent.
 */
export const MODELS_ERROR_NAME = "ModelInvocationError";
export const MODELS_OTHER_CLIENT_ERROR = "NodePermanentError";

export interface ClassifiedError {
    /** Contract class name — the SFN-matchable `Error` field / `error.code`. */
    errorClass: string;
    /** False for the catch-all and the `UNCLASSIFIED_*` names. */
    classified: boolean;
    /** Whether SFN Retry should re-run the node for this class. */
    retryable: boolean;
}

function result(errorClass: string, classified = true): ClassifiedError {
    return { errorClass, classified, retryable: RETRYABLE_ERROR_CLASSES.has(errorClass) };
}

const UNCLASSIFIED: ClassifiedError = Object.freeze({
    errorClass: "NodeExecutionError",
    classified: false,
    retryable: true,
});

/** The error's name plus every prototype constructor's name, most specific first. */
function errorNames(err: Error): string[] {
    const names = [err.name];
    let proto: unknown = Object.getPrototypeOf(err);
    while (proto && proto !== Object.prototype) {
        const ctorName = (proto as { constructor?: { name?: string } }).constructor?.name;
        if (ctorName && !names.includes(ctorName)) names.push(ctorName);
        if (proto === Error.prototype) break;
        proto = Object.getPrototypeOf(proto);
    }
    return names;
}

/** An AWS error code: `Code`, else the v3 SDK's `name` when `$metadata` is present. */
export function awsErrorCode(err: unknown): string | undefined {
    if (err === null || typeof err !== "object") return undefined;
    const e = err as { Code?: unknown; name?: unknown; $metadata?: unknown };
    if (typeof e.Code === "string" && e.Code) return e.Code;
    if (e.$metadata !== undefined && typeof e.name === "string") return e.name;
    return undefined;
}

/** A system/undici error code on the error, or on its `cause`. */
export function syscallCode(err: unknown): string | undefined {
    for (const candidate of [err, (err as { cause?: unknown } | null)?.cause]) {
        const code = (candidate as { code?: unknown } | null | undefined)?.code;
        if (typeof code === "string" && code in SYSCALL_CODES) return code;
    }
    return undefined;
}

/** Whether a TypeError's `cause` is a coded system/undici error (or a group of them). */
function isNetworkCause(cause: unknown): boolean {
    if (cause instanceof AggregateError) return cause.errors.some(isNetworkCause);
    return typeof (cause as { code?: unknown } | null | undefined)?.code === "string";
}

/**
 * The HTTP status an error carries: `status` / `statusCode`, the v3 SDK's
 * `$metadata.httpStatusCode`, or a fetch-style `response.status`.
 */
export function httpStatus(err: unknown): number | undefined {
    if (err === null || typeof err !== "object") return undefined;
    const e = err as {
        status?: unknown;
        statusCode?: unknown;
        $metadata?: { httpStatusCode?: unknown };
        response?: { status?: unknown };
    };
    for (const candidate of [e.statusCode, e.status, e.$metadata?.httpStatusCode, e.response?.status]) {
        if (typeof candidate === "number" && Number.isInteger(candidate)) return candidate;
    }
    return undefined;
}

/** The contract class for an HTTP status, or undefined when it says nothing. */
export function httpStatusClass(status: number): string | undefined {
    return HTTP_STATUS[String(status)] ?? HTTP_STATUS[`${Math.floor(status / 100)}xx`];
}

const CONTRACT_CTORS = [
    [NodeThrottledError, "NodeThrottledError"],
    [NodeTransientError, "NodeTransientError"],
    [NodePermanentError, "NodePermanentError"],
    [NodeTimeoutError, "NodeTimeoutError"],
    [NodeContractError, "NodeContractError"],
    [NodeCredentialError, "NodeCredentialError"],
] as const;

/**
 * Classify an arbitrary thrown value onto the contract error taxonomy.
 *
 * Order (`classification.description` in the contract file): already a contract
 * class → AWS error code → system/undici code → a fetch TypeError with an
 * unlisted coded cause (unclassified) → names, most specific first
 * (aliases and the unclassified lists) → Models Service rule → HTTP status →
 * `NodeExecutionError` with `classified: false`.
 */
export function classifyError(err: unknown): ClassifiedError {
    if (!(err instanceof Error)) return UNCLASSIFIED;
    // 1. Already a contract class (explicit name, or instance of one). An
    //    explicitly thrown NodeExecutionError is honest about not knowing.
    if (err.name === "NodeExecutionError" || err instanceof NodeExecutionError) return UNCLASSIFIED;
    if (CONTRACT_ERROR_NAMES.includes(err.name)) return result(err.name);
    for (const [cls, name] of CONTRACT_CTORS) {
        if (err instanceof cls) return result(name);
    }
    // 2. AWS SDK error codes.
    const code = awsErrorCode(err);
    if (code !== undefined && AWS_ERROR_CODES[code]) return result(AWS_ERROR_CODES[code]);
    // 3. System / undici codes, on the error or its cause.
    const sys = syscallCode(err);
    if (sys !== undefined) return result(SYSCALL_CODES[sys]);
    // A fetch network failure with a code the table does not list (EHOSTUNREACH,
    // UND_ERR_CLOSED, an AggregateError from address selection) is still a network
    // failure, not the handler bug the TypeError name rule assumes: unclassified,
    // so it stays retryable.
    if (err instanceof TypeError && isNetworkCause(err.cause)) return UNCLASSIFIED;
    // 4. Names, most specific first.
    const names = errorNames(err);
    for (const name of names) {
        if (NAME_ALIASES[name]) return result(NAME_ALIASES[name]);
        if (UNCLASSIFIED_RETRYABLE.has(name)) return UNCLASSIFIED;
        if (UNCLASSIFIED_NON_RETRYABLE.has(name)) return result("NodePermanentError", false);
    }
    const status = httpStatus(err);
    if (status !== undefined) {
        const byStatus = httpStatusClass(status);
        // 5. The Models Service's own failures: any other 4xx is permanent.
        if (byStatus === undefined && names.includes(MODELS_ERROR_NAME) && status >= 400 && status < 500) {
            return result(MODELS_OTHER_CLIENT_ERROR);
        }
        // 6. HTTP status.
        if (byStatus !== undefined) return result(byStatus);
    }
    // 7. Unrecognized — honest fallback: retryable, transient-capped.
    return UNCLASSIFIED;
}

/**
 * Classifier evidence for `error.json` / the failure log line — Python's
 * `build_contract_error` context: the original error's name plus any AWS code,
 * system code or HTTP status it carried.
 */
export function errorEvidence(err: unknown): Record<string, unknown> {
    const evidence: Record<string, unknown> = {
        original_error: err instanceof Error ? err.name : typeof err,
    };
    const code = awsErrorCode(err);
    if (code !== undefined) evidence.aws_error_code = code;
    const sys = syscallCode(err);
    if (sys !== undefined) evidence.syscall_code = sys;
    const status = httpStatus(err);
    if (status !== undefined) evidence.http_status = status;
    return evidence;
}

/** Characters of a response body kept in a `raiseForStatus` message. */
const BODY_EXCERPT_CHARS = 500;

/**
 * Throw the contract error an HTTP response's status calls for; return on < 400.
 * Peer of Python's `raise_for_status`.
 *
 * A 429 throws `NodeThrottledError`, a 5xx `NodeTransientError`, a 400
 * `NodePermanentError`, and so on; a status the table does not name (404, 409)
 * throws `NodeExecutionError`. The error carries `status`, and its message the
 * first 500 characters of the body.
 */
export async function raiseForStatus(
    response: { status: number; text?: () => Promise<string> },
    opts: { service?: string; action?: string } = {},
): Promise<void> {
    const status = response.status;
    if (typeof status !== "number" || status < 400) return;
    const errorClass = httpStatusClass(status) ?? "NodeExecutionError";
    let message = `${opts.service || "service"} returned HTTP ${status}`;
    if (opts.action) message += ` ${opts.action}`;
    try {
        const body = typeof response.text === "function" ? (await response.text()).trim() : "";
        if (body) message += `: ${body.slice(0, BODY_EXCERPT_CHARS)}`;
    } catch {
        // A body that cannot be read must not mask the status.
    }
    const Ctor = CONTRACT_ERROR_CLASSES[errorClass] ?? NodeExecutionError;
    const error = new Ctor(message) as Error & { status?: number };
    error.status = status;
    throw error;
}

// ---------------------------------------------------------------------------
// Raising a class-named contract error
// ---------------------------------------------------------------------------

/** Contract class name -> constructor, for raising by classified name. */
export const CONTRACT_ERROR_CLASSES: Readonly<
    Record<string, new (message: string) => Error>
> = Object.freeze({
    NodeThrottledError,
    NodeTransientError,
    NodePermanentError,
    NodeTimeoutError,
    NodeContractError,
    NodeCredentialError,
    NodeExecutionError,
});

/**
 * Throw `original` as a class-named contract error.
 *
 * A port of the Python middleware's `_raise_contract_error`. The thrown
 * error's NAME is what Lambda reports as `errorType` and what Step Functions
 * matches in `ErrorEquals`, so this is the mechanism the generated ASL's
 * Retry/Catch blocks depend on — a node that swallows its failure and returns
 * a success payload instead is invisible to them.
 *
 * When `original` already IS the target class it is rethrown untouched so its
 * stack survives.
 */
export function raiseContractError(
    errorClass: string,
    message: string,
    original?: unknown,
): never {
    const Ctor = CONTRACT_ERROR_CLASSES[errorClass] ?? NodeExecutionError;
    if (original instanceof Error && original.name === errorClass) throw original;
    const contractError = new Ctor(message);
    if (original !== undefined && original !== null) {
        // `cause` preserves the original for a reader without changing the
        // name Step Functions matches on.
        (contractError as Error & { cause?: unknown }).cause = original;
    }
    throw contractError;
}
