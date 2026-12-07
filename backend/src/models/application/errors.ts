/**
 * Application-level invocation errors.
 *
 * These exist because the invocation pipeline now has TWO callers — the HTTP
 * route and the async job worker — and the failures below used to be expressed
 * as `errorResponse(...)` returned from the middle of the route handler. An
 * `APIGatewayProxyResult` is meaningless to a worker consuming an SQS message:
 * it cannot be persisted onto a job record and it cannot be published in an
 * event. Raising a typed error instead lets each transport render the same
 * failure in its own terms, and `application/error-outcome.ts` is the single
 * place that decides what those terms are.
 *
 * The status codes and codes carried here reproduce exactly what the route
 * returned before the extraction — see `error-outcome.ts` for the mapping.
 */

import { MODEL_ACCESS_HINT } from '../domain/models.js';

/** A model that resolved successfully but has been withdrawn (410). */
export class ModelRemovedError extends Error {
    readonly code = 'MODEL_REMOVED';
    readonly statusCode = 410;

    constructor(label: string) {
        super(`Model '${label}' has been removed`);
        this.name = 'ModelRemovedError';
    }
}

/**
 * A model the catalog lists but this service cannot invoke (422).
 *
 * Distinct from `ModelRemovedError`: the model exists and the provider still serves
 * it, but only over a surface this service does not speak (a WebSocket-only realtime
 * model, a speech-to-speech voice changer). The reason is the catalog's own.
 */
export class ModelNotInvocableError extends Error {
    readonly code = 'MODEL_NOT_INVOCABLE';
    readonly statusCode = 422;

    constructor(label: string, reason: string) {
        super(`Model '${label}' cannot be invoked by this service: ${reason}`);
        this.name = 'ModelNotInvocableError';
    }
}

/**
 * A model the provider lists but has not entitled this account to invoke (422).
 *
 * Distinct from `ModelNotInvocableError` because the fix is somewhere else entirely:
 * Media Lake can call the model, the PROVIDER will not — AudioShake's gated models
 * answer `requestAccess` in its catalog until the account is granted them. The admin
 * fixes that in the provider's own console and then re-syncs, so the hint is part of
 * the message: the job record and the HTTP error carry only the message.
 */
export class ModelAccessRequiredError extends Error {
    readonly code = 'MODEL_ACCESS_REQUIRED';
    readonly statusCode = 422;
    readonly hint = MODEL_ACCESS_HINT;

    constructor(label: string, providerId: string) {
        super(
            `Model '${label}' is listed by provider '${providerId}', but this provider account ` +
                `has not been granted access to it. ${MODEL_ACCESS_HINT}`,
        );
        this.name = 'ModelAccessRequiredError';
    }
}

/** A key-based provider with no `credentialRef` configured (422). */
export class MissingCredentialsError extends Error {
    readonly code = 'MISSING_CREDENTIALS';
    readonly statusCode = 422;

    constructor(providerId: string) {
        super(`Provider '${providerId}' has no credentialRef configured`);
        this.name = 'MissingCredentialsError';
    }
}

/**
 * A request asking for a capability the resolved model does not have (422).
 *
 * Distinct from `ModelNotInvocableError` (the whole model is unreachable) and from a
 * Zod failure (the request is well-formed): the model is invocable and the request is
 * valid, but it asks for something the model's declared `speech` capability says it
 * cannot do — `diarize: true` against a `diarization: 'none'` model. Refused here,
 * from the catalog descriptor, before any endpoint is invoked, rather than discovered
 * as a transcript with every speaker null. `MODEL_CAPABILITY_UNSUPPORTED` so a caller
 * can tell it apart from both of the above and act on it (choose a diarizing model).
 */
export class ModelCapabilityUnsupportedError extends Error {
    readonly code = 'MODEL_CAPABILITY_UNSUPPORTED';
    readonly statusCode = 422;

    constructor(label: string, capability: string, reason: string) {
        super(`Model '${label}' does not support '${capability}': ${reason}`);
        this.name = 'ModelCapabilityUnsupportedError';
    }
}

/**
 * A request that is schema-valid but incomplete for the mode it selected (422).
 *
 * Distinct from a Zod failure: `mode: 'audio-transcribe'` without
 * `input.audioUrl` satisfies the schema, because the field is optional for every
 * other mode. The requirement is per-mode, so it can only be enforced here.
 */
/** The request's mode needs a capability the resolved model does not declare (422). */
export class CapabilityNotDeclaredError extends Error {
    readonly code = 'CAPABILITY_NOT_DECLARED';
    readonly statusCode = 422;

    constructor(message: string) {
        super(message);
        this.name = 'CapabilityNotDeclaredError';
    }
}

export class InvocationInputError extends Error {
    readonly code = 'VALIDATION_ERROR';
    readonly statusCode = 422;

    constructor(message: string) {
        super(message);
        this.name = 'InvocationInputError';
    }
}

/**
 * A queued job's provider call did not finish inside one worker invocation.
 *
 * Raised by the async worker when it abandons the call to stay alive long enough to
 * record the outcome. Not retryable: the same call would need the same time again.
 */
export class JobBudgetExceededError extends Error {
    readonly code = 'MODEL_TIMEOUT';

    constructor(modelId: string, budgetMs: number) {
        super(
            `'${modelId}' did not answer within this worker's ${Math.round(budgetMs / 1000)} s ` +
                'budget, so the call was abandoned. The model may be cold-starting under load; ' +
                'resubmit, or send less input per request.',
        );
        this.name = 'JobBudgetExceededError';
    }
}

/** The declared speech descriptor a capability check reads (mirror of the catalog shape). */
interface SpeechCapabilityFacts {
    diarization: 'none' | 'native' | 'separate';
    languages?: string[];
}

/** The requested transcription options a capability check evaluates. */
interface RequestedSpeechOptions {
    diarize?: boolean;
    language?: string;
}

/**
 * Refuse a transcription request that asks for a capability the model lacks.
 *
 * Reads the resolved model's declared `speech` descriptor (absent for every model
 * that is not a self-hosted speech model, in which case there is nothing to check and
 * nothing is refused) and throws a typed 422 for the one mismatch that would otherwise
 * surface as silent data loss: `diarize: true` against a `diarization: 'none'` model,
 * which returns a perfectly good transcript with every speaker null. Called from both
 * the sync invoke path and the async enqueue path so the two cannot diverge on what a
 * model can do.
 *
 * Language is NOT enforced here: `speech.languages` is the scored/supported set for
 * this registration, not a hard gate, and the model may transcribe more than it is
 * scored for — refusing an unscored language would reject a legitimate request.
 */
export function assertSpeechCapability(
    model: { modelId?: string; providerModelId?: string; speech?: SpeechCapabilityFacts },
    requested: RequestedSpeechOptions,
): void {
    const speech = model.speech;
    if (!speech) return;
    const label = model.modelId ?? model.providerModelId ?? 'model';
    if (requested.diarize && speech.diarization === 'none') {
        throw new ModelCapabilityUnsupportedError(
            label,
            'diarization',
            "this model does not attribute speech to speakers (diarization: 'none'); " +
                'resubmit without `diarize`, or choose a diarizing model.',
        );
    }
}
