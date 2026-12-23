/**
 * The one place a domain error becomes a decision.
 *
 * The invocation pipeline has two transports. The route needs a status code; the
 * worker needs a code and message to persist on a job record and publish in an
 * event, plus whether the failure is worth retrying. Before this existed the
 * route made those judgements inline in its catch block, which meant the worker
 * could not reuse them — and a failure would have classified one way over HTTP
 * and a different way over SQS.
 *
 * Statuses here reproduce EXACTLY what `routes/invoke.ts` returned before the
 * extraction, including the places it hardcoded a status rather than reading
 * `error.statusCode`. That fidelity is deliberate: the route's own test suite is
 * the parity gate for the refactor, and it asserts these numbers.
 *
 * ## Why this dispatches on `error.name` and not `instanceof`
 *
 * Two reasons, one of which is not theoretical.
 *
 * 1. Importing the error classes here would make this module fail under test.
 *    Suites mock the modules those classes live in — `__tests__/routes/invoke.
 *    test.ts` mocks `infra/prompt-resolver.js` and exports `PromptVariableError`
 *    but not `PromptVariableError`. Vitest's ESM mocks THROW on access to an export
 *    the mock does not define, so merely reading the symbol is enough to crash;
 *    a `typeof x === 'function'` guard cannot save it, because evaluating the
 *    operand is the failure. The old catch block escaped this only by returning
 *    on an earlier branch and never reaching the missing one — which is luck, not
 *    design, and it would have broken the moment the branch order changed.
 *
 * 2. `instanceof` compares constructor identity, which is not stable across
 *    module boundaries. The same class loaded through two bundles produces two
 *    identities and one silently stops matching. Every error class in this
 *    service assigns `this.name` to a string literal, which survives bundling
 *    and minification intact.
 *
 * The cost is that a foreign error coincidentally named `NotFoundError` would be
 * classified as ours. Inside this pipeline that is an acceptable trade for a
 * classifier that cannot crash, and the fallthrough is a 500 either way.
 */

// A pure domain constant with no imports of its own, so it carries none of the
// mocking hazard described above.
import { redactHuggingFaceTokens } from '../domain/huggingface.js';
import { ELEVENLABS_QUOTA_CODES } from '../domain/elevenlabs-errors.js';
// Same: pure, import-free of AWS, never mocked.
import { DATA_RESIDENCY_REFUSED, MODEL_LOCATION_REFUSED } from '../domain/location-refused.js';
import { MODEL_UNAVAILABLE, unavailableStatusOf } from '../domain/model-unavailable.js';

/** One failure, described in terms every transport can render. */
export interface ErrorOutcome {
    /** Status the HTTP route answers with. */
    httpStatus: number;
    /** Stable machine code, persisted on job records and published in events. */
    code: string;
    message: string;
    /**
     * Structured detail the error carries, passed through untouched.
     *
     * Typed `unknown` on purpose. `GateError.details` and
     * `PromptSlotError.details` are both `Record<string, unknown>` — a gate's
     * unmet-requirement payload, not a list of field errors — while a Zod
     * failure produces `{field, message}[]`. The route always forwarded whatever
     * was there, so narrowing this to an array would silently drop the gate and
     * slot payloads that a UI renders the actual failure from.
     */
    details?: unknown;
    /** Per-route failure detail; only `AllRoutesFailedError` has this. */
    routesTried?: { modelId: string; error: string; retries: number }[];
    /**
     * Whether retrying could plausibly succeed. Read by the async job worker to
     * decide between failing a job outright and letting SQS redeliver it. The
     * HTTP route ignores it — a caller retries or does not on its own terms.
     */
    retryable: boolean;
    /**
     * True when the failure came FROM the provider (or an in-account model) after the
     * call was made: a refusal, a transport error, a timeout. Such a failure is an
     * invocation and is recorded and announced as one; a refusal before any provider
     * call (not found, policy, gate, bad input) is not.
     */
    providerFailure?: boolean;
    /**
     * False when nothing matched. The caller logs the raw error and answers with
     * a generic 500, exactly as the route's final fallthrough did.
     */
    recognised: boolean;
}

/** Narrow an unknown error to a record so optional fields can be read. */
function fields(error: unknown): Record<string, unknown> {
    return (error ?? {}) as Record<string, unknown>;
}

function codeOf(error: unknown, fallback: string): string {
    const code = fields(error).code;
    return typeof code === 'string' && code.length > 0 ? code : fallback;
}

function messageOf(error: unknown, fallback: string): string {
    return error instanceof Error && error.message ? error.message : fallback;
}

function statusOf(error: unknown, fallback: number): number {
    const status = fields(error).statusCode;
    return typeof status === 'number' ? status : fallback;
}

/** Shape of a per-class classifier. */
type Classify = (error: unknown) => Omit<ErrorOutcome, 'recognised'>;

/**
 * One entry per error class the invocation pipeline can raise.
 *
 * Keyed by the `name` each class assigns to itself in its constructor.
 */
const BY_NAME: Record<string, Classify> = {
    // ── Resolution ────────────────────────────────────────────────────
    // 404 and 503 are hardcoded, as the route hardcoded them.
    NotFoundError: (error) => ({
        httpStatus: 404,
        code: codeOf(error, 'NOT_FOUND'),
        message: messageOf(error, 'Not found'),
        retryable: false,
    }),

    AliasUnavailableError: (error) => ({
        httpStatus: statusOf(error, 410),
        code: codeOf(error, 'ALIAS_UNAVAILABLE'),
        message: messageOf(error, 'Alias unavailable'),
        retryable: false,
    }),

    AllRoutesFailedError: (error) => {
        const tried = fields(error).routesTried;
        return {
            httpStatus: 503,
            code: codeOf(error, 'ALL_ROUTES_FAILED'),
            message: messageOf(error, 'All routes failed'),
            // Flattened to the event's shape here so neither transport has to
            // know how the error stores it.
            routesTried: Array.isArray(tried)
                ? (tried as { modelId: string; error: string }[]).map((r) => ({
                      modelId: r.modelId,
                      error: r.error,
                      retries: 0,
                  }))
                : [],
            // Every route was already tried and every one failed; retrying the
            // same job would just spend the same money again.
            retryable: false,
        };
    },

    // ── Authorization ─────────────────────────────────────────────────
    ForbiddenError: (error) => ({
        httpStatus: 403,
        // The policy refusal keeps its historical code; any other forbidden reason
        // (the safety-checker permission) names itself.
        code: codeOf(error, 'MODEL_NOT_ALLOWED'),
        message: messageOf(error, 'Model not allowed by policy'),
        retryable: false,
    }),

    // ── Model lifecycle ───────────────────────────────────────────────
    ModelRemovedError: (error) => ({
        httpStatus: 410,
        code: codeOf(error, 'MODEL_REMOVED'),
        message: messageOf(error, 'Model has been removed'),
        retryable: false,
    }),

    // Listed, but not invocable here (e.g. WebSocket-only). A request problem the
    // caller fixes by choosing another model, so 422 and never retried.
    ModelNotInvocableError: (error) => ({
        httpStatus: 422,
        code: codeOf(error, 'MODEL_NOT_INVOCABLE'),
        message: messageOf(error, 'Model cannot be invoked by this service'),
        retryable: false,
    }),

    // Listed and callable, but the provider has not entitled this account to it
    // (AudioShake's gated models). Classified exactly like the arm above: an admin
    // must act — in the provider's console — before a retry could differ.
    ModelAccessRequiredError: (error) => ({
        httpStatus: 422,
        code: codeOf(error, 'MODEL_ACCESS_REQUIRED'),
        message: messageOf(error, 'The provider account has not been granted access to this model'),
        retryable: false,
    }),

    // Invocable and allowed, but asked for a capability the model does not have
    // (`diarize` against a `diarization: 'none'` model). A request problem the caller
    // fixes by dropping the option or choosing a capable model, so 422 and never
    // retried — re-running the same request cannot make the model diarize.
    ModelCapabilityUnsupportedError: (error) => ({
        httpStatus: 422,
        code: codeOf(error, 'MODEL_CAPABILITY_UNSUPPORTED'),
        message: messageOf(error, 'The model does not support the requested capability'),
        retryable: false,
    }),

    // ── Runtime models ("Unavailable") ───────────────
    // No eligible Deployment, or the endpoint/function it names is not there or not
    // InService. 503 and retryable (the error says when it is not): every one of these
    // clears by itself or by an operator action, and the details name the blocking
    // status so the job record says `waiting_for_capacity` rather than "unavailable".
    ModelUnavailableError: (error) => ({
        httpStatus: 503,
        code: MODEL_UNAVAILABLE,
        message: messageOf(error, 'The model has no Deployment that can take the call'),
        details: fields(error).details,
        retryable: fields(error).retryable !== false,
    }),

    // Candidates exist but the tenant's location policy or the input's residency excludes
    // every one. Not retryable: neither clears by itself.
    ModelLocationRefusedError: (error) => ({
        httpStatus: 403,
        code: MODEL_LOCATION_REFUSED,
        message: messageOf(error, "The tenant's location policy allows no Deployment of the model"),
        details: fields(error).details,
        retryable: false,
    }),
    DataResidencyRefusedError: (error) => ({
        httpStatus: 403,
        code: DATA_RESIDENCY_REFUSED,
        message: messageOf(error, "The input's jurisdiction allows no Deployment of the model"),
        details: fields(error).details,
        retryable: false,
    }),

    // ── Destination capability gates ──────────────────────────────────
    // A gate refusal is the designed outcome for an incompatible pairing, so it
    // carries its structured payload (`unmet`, `missing`, `awaitingBindings`,
    // `passCount`) rather than collapsing to a bare string. Reads the error's own
    // status because a binding gate is a 400 and the rest are 422.
    GateError: (error) => ({
        httpStatus: statusOf(error, 422),
        code: codeOf(error, 'GATE_REFUSED'),
        message: messageOf(error, 'Destination cannot honour the prompt'),
        details: fields(error).details,
        retryable: false,
    }),

    // ── Prompt compilation ────────────────────────────────────────────
    // The Asset Service's own decision code rides in `code`
    // (REPRESENTATION_UNAVAILABLE / ASSET_RESOLVE_ARCHIVED / ...), so the two
    // caller-actionable cases — restore it vs. re-ingest it — stay
    // distinguishable through both transports. Not retryable: re-running the
    // job cannot make a representation appear.
    AssetResolveError: (error) => ({
        httpStatus: statusOf(error, 404),
        code: codeOf(error, 'ASSET_RESOLVE_FAILED'),
        message: messageOf(error, 'Asset could not be resolved for model input'),
        details: fields(error).details as Record<string, unknown> | undefined,
        retryable: false,
    }),

    PromptNotFoundError: (error) => ({
        httpStatus: 400,
        code: codeOf(error, 'PROMPT_NOT_FOUND'),
        message: messageOf(error, 'Prompt not found'),
        retryable: false,
    }),

    PromptVariableError: (error) => ({
        httpStatus: (fields(error).statusCode as number | undefined) ?? 400,
        code: codeOf(error, 'PROMPT_VARIABLE_ERROR'),
        message: messageOf(error, 'Prompt variable error'),
        details: fields(error).details,
        retryable: false,
    }),

    // ── Model timeouts ────────────────────────────────────────────────
    // An in-account inference function that ran past its own timeout, or a queued call
    // the async worker abandoned to stay alive (its Lambda budget). 504 because this
    // service is a gateway to a model that did not answer in time. Not retried: the
    // same input takes the same time; the message tells the caller what to change.
    // Unclassified, both were a retryable 500 "Model invocation failed" that named
    // neither the model nor the cause.
    InternalLambdaTimeoutError: (error) => ({
        httpStatus: 504,
        code: 'MODEL_TIMEOUT',
        message: messageOf(error, 'The model did not complete in time'),
        retryable: false,
    }),
    JobBudgetExceededError: (error) => ({
        httpStatus: 504,
        code: 'MODEL_TIMEOUT',
        message: messageOf(error, 'The model did not complete in time'),
        retryable: false,
    }),

    // ── Request completeness for the selected mode ────────────────────
    InvocationInputError: (error) => ({
        httpStatus: 422,
        code: codeOf(error, 'VALIDATION_ERROR'),
        message: messageOf(error, 'Invalid request'),
        retryable: false,
    }),

    CapabilityNotDeclaredError: (error) => ({
        httpStatus: 422,
        code: codeOf(error, 'CAPABILITY_NOT_DECLARED'),
        message: messageOf(error, 'The model does not declare the capability this mode needs'),
        retryable: false,
    }),

    MissingCredentialsError: (error) => ({
        httpStatus: 422,
        code: codeOf(error, 'MISSING_CREDENTIALS'),
        message: messageOf(error, 'Provider credentials are not configured'),
        retryable: false,
    }),

    // ── Embedding request shape ───────────────────────────────────────
    // 409 rather than 422: the request is well-formed and the model exists — the
    // COMBINATION is what conflicts, and the caller fixes it by retrying with
    // async rather than by correcting a field.
    AsyncRequiredError: (error) => ({
        httpStatus: 409,
        code: codeOf(error, 'ASYNC_REQUIRED'),
        message: messageOf(error, 'Model supports asynchronous invocation only'),
        retryable: false,
    }),

    NotEmbeddableError: (error) => ({
        httpStatus: 422,
        code: codeOf(error, 'MODEL_NOT_EMBEDDABLE'),
        message: messageOf(error, 'Model cannot serve this embed request'),
        retryable: false,
    }),

    InvalidEmbedItemError: (error) => ({
        httpStatus: 422,
        code: codeOf(error, 'INVALID_EMBED_ITEM'),
        message: messageOf(error, 'Embed item is not embeddable'),
        retryable: false,
    }),

    // 502: the provider answered, but in a shape this service cannot read. That
    // is an upstream contract problem, not a caller mistake.
    EmbeddingShapeError: (error) => ({
        httpStatus: 502,
        code: codeOf(error, 'EMBEDDING_SHAPE_UNRECOGNIZED'),
        message: messageOf(error, 'Provider returned an unrecognized embedding shape'),
        retryable: false,
    }),

    // ── Job submission ────────────────────────────────────────────────
    // 503, not 500: the job row exists and has been marked failed, and the
    // correct caller behaviour is to submit again.
    JobEnqueueFailedError: (error) => ({
        httpStatus: 503,
        code: codeOf(error, 'JOB_ENQUEUE_FAILED'),
        message: messageOf(error, 'Could not queue the job. Retry the request.'),
        retryable: true,
    }),

    // ── Per-run generation cap (`run-generation-cap.ts`) ──────────────
    // The run has started every generation job its tenant allows. 429, and not
    // retryable: the same run stays at its limit. `{limit, used}` goes through.
    RunGenerationLimitError: (error) => ({
        httpStatus: 429,
        code: codeOf(error, 'RUN_GENERATION_LIMIT'),
        message: messageOf(error, 'This pipeline run has reached its generation limit.'),
        details: fields(error).details,
        retryable: false,
    }),
    // A pipeline generation call that names no run cannot be counted: a caller bug.
    RunIdRequiredError: (error) => ({
        httpStatus: 400,
        code: codeOf(error, 'RUN_ID_REQUIRED'),
        message: messageOf(error, 'A pipeline generation call must carry callerContext.executionId.'),
        retryable: false,
    }),
    // A pipeline node named another pipeline than its signed role: a caller bug or forgery.
    PipelineMismatchError: (error) => ({
        httpStatus: 403,
        code: codeOf(error, 'PIPELINE_MISMATCH'),
        message: messageOf(error, 'callerContext.pipelineId does not match the signed caller pipeline.'),
        retryable: false,
    }),
    // The limit could not be read (`infra/tenants-client.ts`). Refused, not guessed;
    // 503 and retryable because the next read may succeed.
    TenantSettingsUnavailableError: (error) => ({
        httpStatus: 503,
        code: codeOf(error, 'TENANT_SETTINGS_UNAVAILABLE'),
        message: messageOf(error, "Could not read the tenant's generation limit."),
        retryable: true,
    }),

    // ── Pagination ────────────────────────────────────────────────────
    // The cursor round-trips through the client, so a malformed one is a caller
    // mistake (400) rather than a server fault. Code is VALIDATION_ERROR, not
    // the error's own name, matching what the route returned.
    InvalidCursorError: (error) => ({
        httpStatus: 400,
        code: 'VALIDATION_ERROR',
        message: messageOf(error, 'Invalid cursor'),
        retryable: false,
    }),

    // ── Transports ────────────────────────────────────────────────────
    PegasusError: (error) => {
        const httpStatus = statusOf(error, 502);
        return {
            httpStatus,
            code: codeOf(error, 'PEGASUS_ERROR'),
            message: messageOf(error, 'Video analysis failed'),
            // A 5xx from the provider may well succeed on a second attempt.
            retryable: httpStatus >= 500,
        };
    },

    // TwelveLabs SaaS transport (Marengo 3.5 embeddings). Its own status and
    // retryable flag are authoritative: 429/5xx from the platform are retryable,
    // a 4xx will fail identically on a retry.
    TwelveLabsApiError: (error) => ({
        httpStatus: statusOf(error, 502),
        code: codeOf(error, 'TWELVELABS_API_ERROR'),
        message: messageOf(error, 'TwelveLabs request failed'),
        retryable: fields(error).retryable === true,
    }),

    // AudioShake SaaS transport (`infra/audioshake-client.ts`), and the refusals
    // `provider-adapters.ts` raises for a surface AudioShake does not have. As for
    // TwelveLabs, the error's own status, code and retryable flag are authoritative:
    // the client has already classified the answer (a revoked key is a 422 an admin
    // fixes, a 429 or 5xx a retryable 503), and the message is already redacted.
    AudioShakeApiError: (error) => ({
        httpStatus: statusOf(error, 502),
        code: codeOf(error, 'AUDIOSHAKE_API_ERROR'),
        message: messageOf(error, 'AudioShake request failed'),
        retryable: fields(error).retryable === true,
    }),

    // A provider artifact streamed into S3 (`infra/s3-stream-copy.ts`,
    // `infra/s3-stream-upload.ts`): AudioShake's stems. The transfer has already
    // classified itself — a 5xx, a 429, a dropped connection or a timeout is worth a
    // later attempt; a refused host, an artifact over the size cap and any other 4xx
    // fail identically — so its flags are authoritative. Without this arm every copy
    // failure became a retryable INTERNAL_ERROR, and a link to a host the allowlist
    // refuses would have been redelivered until the job's deadline. The message names
    // a host at most, never the presigned link.
    StreamTransferError: (error) => ({
        httpStatus: statusOf(error, 502),
        code: codeOf(error, 'ARTIFACT_TRANSFER_FAILED'),
        message: messageOf(error, 'Copying a provider artifact into storage failed'),
        retryable: fields(error).retryable === true,
    }),

    // The WAV analysis master could not be read or cut (`infra/wav-pcm.ts`): not PCM,
    // malformed, or a requested region that holds no audio. The same bytes fail the
    // same way, so it is never retried — re-running it would only re-read the header.
    WavFormatError: (error) => ({
        httpStatus: statusOf(error, 422),
        code: codeOf(error, 'WAV_UNREADABLE'),
        message: messageOf(error, 'The audio is not a readable PCM WAV'),
        retryable: false,
    }),

    TranscriptionError: (error) => {
        // Retryable provider trouble maps to 503 so the caller's retry policy
        // (and Step Functions' Retry block) engages; everything else is a
        // caller-visible 422. The CODE is a literal rather than `error.code`,
        // matching what the route returned.
        const retryable = fields(error).retryable === true;
        return {
            httpStatus: retryable ? 503 : statusOf(error, 422),
            code: retryable ? 'PROVIDER_UNAVAILABLE' : 'TRANSCRIPTION_FAILED',
            message: messageOf(error, 'Transcription failed'),
            retryable,
        };
    },

    // The Vercel AI SDK's transport error for any non-2xx from a provider.
    //
    // Without this arm every provider refusal fell through to the unrecognised
    // branch and answered `500 INTERNAL_ERROR "Model invocation failed"`, which
    // discards the one thing the caller needs. Observed live against Meta: the
    // provider said "Billing verification failed. Please check your payment
    // method." and an operator could only find it in CloudWatch. Meanwhile the
    // transcription path — which has its own arm above — reported the same class
    // of failure as an actionable 422, so the two paths disagreed about the same
    // provider being unreachable.
    //
    // The status is chosen from the PROVIDER's status, because who must act
    // differs: an auth or billing refusal is this deployment's configuration
    // problem (502 — we are a broken gateway to the provider), a 429 or 5xx is
    // transient (503, retryable), and any other 4xx means the provider rejected
    // the request we built (502, not the caller's 400 — the caller's request was
    // valid at our contract).
    // The AI SDK's give-up wrapper: "Failed after N attempts. Last error: ...". It says
    // nothing itself; the provider error it gave up on does. Unclassified, a Bedrock
    // throttle under load ("Too many tokens") answered 500 INTERNAL_ERROR and a queued
    // job failed outright instead of waiting (dev bulk run, 33 programmes at once).
    AI_RetryError: (error) => {
        const last = fields(error).lastError;
        if (last instanceof Error && last.name !== 'AI_RetryError') {
            const inner = toErrorOutcome(last);
            if (inner.recognised) {
                const { recognised: _recognised, ...rest } = inner;
                return rest;
            }
        }
        return {
            httpStatus: 502,
            code: 'PROVIDER_UNAVAILABLE',
            message: redactSecrets(messageOf(error, 'The provider failed after retries')).slice(0, 500),
            retryable: true,
        };
    },

    AI_APICallError: (error) => {
        const status = statusOf(error, 502);
        const retryable = fields(error).isRetryable === true || status === 429 || status >= 500;
        const code =
            status === 401 || status === 403
                ? 'PROVIDER_AUTH_FAILED'
                : status === 402
                  ? 'PROVIDER_BILLING_REQUIRED'
                  : status === 429
                    ? 'PROVIDER_RATE_LIMITED'
                    : status >= 500
                      ? 'PROVIDER_UNAVAILABLE'
                      : 'PROVIDER_REJECTED_REQUEST';
        return {
            httpStatus: retryable ? 503 : 502,
            code,
            // The provider's own message, redacted and capped. Its text is the
            // actionable part; the raw `responseBody` is deliberately NOT included,
            // because it can echo the request and is not needed to act.
            message: `Provider returned ${status}: ${redactSecrets(apiCallMessage(error)).slice(0, 500)}`,
            retryable,
        };
    },

    // ElevenLabs audio generation (TTS / sound effects / music). Transcription errors
    // from the same adapter are re-thrown as `TranscriptionError` by the dispatcher,
    // so this arm sees generation failures. Classified by the PROVIDER's status with
    // the same vocabulary as `AI_APICallError`: an unrecognised name fell through to
    // 500 INTERNAL_ERROR with `retryable: true`, so a revoked key (401), a paid-plan
    // refusal (402, observed live on the Music API) or a rejected request (422) was
    // redelivered by the worker and its actionable message was hidden.
    //
    // One refinement before the status: ElevenLabs reports an exhausted character
    // quota as 401 `quota_exceeded`. Classified by status alone that read as
    // PROVIDER_AUTH_FAILED and sent an operator to rotate a key that was fine. Only
    // the quota code is lifted out; every other 401/403 stays an auth failure.
    ElevenLabsError: (error) => {
        const providerCode = fields(error).providerCode;
        if (typeof providerCode === 'string' && ELEVENLABS_QUOTA_CODES.has(providerCode)) {
            return {
                httpStatus: 502,
                code: 'PROVIDER_QUOTA_EXCEEDED',
                message: redactSecrets(messageOf(error, 'ElevenLabs quota exceeded')).slice(0, 400),
                retryable: false,
            };
        }
        return providerTransportOutcome(error, 'ElevenLabs rejected the request');
    },

    // A provider whose credential never resolved. Distinct from an auth REFUSAL:
    // nothing was sent, so this is a configuration gap the caller can fix by
    // attaching a credential, not a provider-side decision.
    AI_LoadAPIKeyError: (error) => ({
        httpStatus: 422,
        code: 'PROVIDER_CREDENTIAL_MISSING',
        message: redactSecrets(messageOf(error, 'the provider has no credential configured')),
        retryable: false,
    }),

    // fal / Higgsfield media adapters (`infra/fal-media-adapter.ts`,
    // `infra/higgsfield-media-adapter.ts`). Both raise `MediaGenerationError` with
    // the provider's HTTP status and their own retry decision. Without this arm
    // every media failure — out of credits, bad key, a rejected parameter, an NSFW
    // refusal — fell through to `500 INTERNAL_ERROR`, so the job record named
    // nothing an operator could act on (observed live: a Higgsfield
    // `400 resolution: 'not-a-resolution' is not one of [...]` reported as
    // INTERNAL_ERROR), and the adapter's `retryable` verdict was discarded.
    //
    // Codes follow the `AI_APICallError` mapping above so the provider paths agree,
    // with two media-specific refinements: a 403 is a billing state for both media
    // providers (Higgsfield "not_enough_credits", fal's account balance lock), and a
    // missing key is the caller's configuration (422). Unclassified, a fal 401 or 422
    // was a retried 500 and the worker burned its redelivery budget on it. A missing status (a terminal `failed`/`nsfw`/`canceled` generation,
    // or a malformed response) is the provider's own outcome, not a transport
    // fault, and is reported as GENERATION_FAILED.
    // Hugging Face router calls (`application/huggingface-invocation.ts`), classified by
    // the Hugging Face error table before they get here. Unlike fal, a 403 is an auth failure, and an
    // accepted request that returned neither output nor a durable handle is not retried:
    // resubmitting could bill twice. An allowlist or posture refusal at invoke
    // time is MODEL_NOT_ALLOWED, the policy gate's own code.
    HuggingFaceMediaError: (error) => {
        const code = String(fields(error).hfCode ?? 'PROVIDER_UNAVAILABLE');
        const retryable = fields(error).retryable === true;
        const message = redactSecrets(messageOf(error, 'Hugging Face call failed')).slice(0, 400);
        if (code === 'PROVIDER_NOT_ALLOWED') {
            return { httpStatus: 403, code: 'MODEL_NOT_ALLOWED', message, retryable: false };
        }
        return { httpStatus: retryable ? 503 : 502, code, message, retryable };
    },

    MediaGenerationError: (error) => {
        const status = fields(error).statusCode as number | undefined;
        const retryable = fields(error).retryable === true;
        const code =
            status === undefined
                ? retryable
                    ? 'PROVIDER_UNAVAILABLE'
                    : 'GENERATION_FAILED'
                : status === 401
                  ? 'PROVIDER_AUTH_FAILED'
                  : status === 402 || status === 403
                    ? 'PROVIDER_BILLING_REQUIRED'
                    : status === 422 && /requires an API key/i.test(messageOf(error, ''))
                      ? 'PROVIDER_CREDENTIAL_MISSING'
                      : status === 429
                        ? 'PROVIDER_RATE_LIMITED'
                        : status >= 500 || retryable
                          ? 'PROVIDER_UNAVAILABLE'
                          : 'PROVIDER_REJECTED_REQUEST';
        return {
            httpStatus: retryable ? 503 : code === 'PROVIDER_CREDENTIAL_MISSING' ? 422 : 502,
            code,
            message: redactSecrets(messageOf(error, 'Media generation failed')).slice(0, 400),
            retryable,
        };
    },
};

/**
 * Strip anything key-shaped from a third-party message before it is returned.
 *
 * A provider's error text is its own, not ours, and none of the providers here
 * echo a credential — but this message crosses an API boundary, and "the upstream
 * almost certainly does not do that" is not a control. Covers the shapes that
 * would matter: Hugging Face `hf_` tokens, Meta's `LLM|<id>|<secret>` / `LLM_<id>_<secret>` keys, and long
 * opaque runs that look like a bearer token.
 */
function redactSecrets(text: string): string {
    // A URL's query string is where presigned signatures and session tokens live (a
    // downstream that fails to fetch an input echoes the whole URL). The host and path
    // stay, so the message still says which file failed.
    return redactHuggingFaceTokens(text)
        .replace(/(https?:\/\/[^\s"'?]+)\?[^\s"']*/g, '$1?[REDACTED]')
        .replace(/LLM[|_][^\s"']{6,}/g, '[REDACTED]')
        .replace(/\b[A-Za-z0-9_-]{40,}\b/g, '[REDACTED]');
}

/**
 * The message of an AI SDK `APICallError`, with the provider's own reason when the
 * SDK could not read it.
 *
 * The SDK parses an error body against each provider's schema and, when that fails,
 * falls back to the bare HTTP status text. Bedrock's IAM-layer refusals (an explicit
 * deny from an SCP or a permissions boundary, or no identity-based allow) carry the
 * reason as `Message` with a capital M, which the Bedrock schema (`message`) does not
 * match, so every such refusal surfaced as "Provider returned 403: Forbidden" — and
 * the one sentence naming the denying policy was lost (observed live: every
 * generative Bedrock model refused this way while embeddings succeeded).
 *
 * Only the reason field is lifted, never the raw body: the body can echo the request.
 */
function apiCallMessage(error: unknown): string {
    const own = messageOf(error, 'the provider rejected the request');
    const body = fields(error).responseBody;
    if (typeof body !== 'string' || body.length === 0) return own;
    let parsed: unknown;
    try {
        parsed = JSON.parse(body);
    } catch {
        return own;
    }
    if (!parsed || typeof parsed !== 'object') return own;
    const record = parsed as Record<string, unknown>;
    const reason = [record.Message, record.message].find(
        (v): v is string => typeof v === 'string' && v.trim().length > 0,
    );
    if (!reason || own.includes(reason.trim())) return own;
    return `${own}: ${reason.trim()}`;
}

/**
 * Classify a provider-transport error that carries `statusCode` and `retryable`.
 *
 * The PROVIDER's status picks the code, with the vocabulary `AI_APICallError` uses;
 * the adapter's own `retryable` decides whether it is a 503 the caller (and the
 * worker) should retry or a 502 it should not. Never the provider's status as the
 * caller's: a provider 401 is this deployment's credential problem, not the caller's.
 */
function providerTransportOutcome(error: unknown, fallback: string): Omit<ErrorOutcome, 'recognised'> {
    const status = statusOf(error, 502);
    const retryable = fields(error).retryable === true;
    const code =
        status === 401 || status === 403
            ? 'PROVIDER_AUTH_FAILED'
            : status === 402
              ? 'PROVIDER_BILLING_REQUIRED'
              : status === 429
                ? 'PROVIDER_RATE_LIMITED'
                : status >= 500
                  ? 'PROVIDER_UNAVAILABLE'
                  : 'PROVIDER_REJECTED_REQUEST';
    return {
        httpStatus: retryable ? 503 : 502,
        code,
        message: redactSecrets(messageOf(error, fallback)).slice(0, 400),
        retryable,
    };
}

/** Error names this mapper knows about. Exported so a test can assert coverage. */
export const CLASSIFIED_ERROR_NAMES = Object.keys(BY_NAME);

/** Error classes raised after a provider call was made: the provider refused or failed. */
const PROVIDER_FAILURE_NAMES: ReadonlySet<string> = new Set([
    'AI_APICallError',
    'AI_RetryError',
    'ElevenLabsError',
    'MediaGenerationError',
    'HuggingFaceMediaError',
    'PegasusError',
    'TwelveLabsApiError',
    'AudioShakeApiError',
    'TranscriptionError',
    'EmbeddingShapeError',
    'InternalLambdaTimeoutError',
    'JobBudgetExceededError',
]);

/** Classify a thrown value. */
export function toErrorOutcome(error: unknown): ErrorOutcome {
    const name = error instanceof Error ? error.name : '';

    // A raw SDK answer that the target does not exist or is not InService (SageMaker
    // `ValidationException` "Could not find endpoint" / `ResourceNotFound`, Lambda
    // `ResourceNotFoundException`) is MODEL_UNAVAILABLE wherever it surfaces unwrapped.
    // Checked by name AND wording, so every other validation failure keeps its own path.
    const blockingStatus = unavailableStatusOf(error);
    if (blockingStatus !== null) {
        return {
            httpStatus: 503,
            code: MODEL_UNAVAILABLE,
            message: `The model is unavailable (${blockingStatus}): ${messageOf(error, name)}`,
            details: { blockingStatus },
            retryable: true,
            recognised: true,
        };
    }

    const classify = Object.prototype.hasOwnProperty.call(BY_NAME, name)
        ? BY_NAME[name]
        : undefined;

    if (classify) {
        return {
            ...classify(error),
            recognised: true,
            ...(PROVIDER_FAILURE_NAMES.has(name) ? { providerFailure: true } : {}),
        };
    }

    // ── Unrecognised ──────────────────────────────────────────────────
    // The message is preserved for the caller to LOG, never to return: the
    // route answers a fixed string so an internal failure cannot leak detail.
    return {
        httpStatus: 500,
        code: 'INTERNAL_ERROR',
        message: messageOf(error, String(error)),
        // An unknown failure might be transient; the worker's redelivery budget
        // is the thing that bounds it.
        retryable: true,
        recognised: false,
    };
}
