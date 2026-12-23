/**
 * Tests for the single domain-error → outcome mapping.
 *
 * The statuses asserted here are not arbitrary: they are the ones
 * `routes/invoke.ts` returned before the invocation pipeline was extracted, and
 * the route's own suite is the parity gate for that refactor. If a row here
 * changes, an API contract changed with it.
 *
 */

import { DataResidencyRefusedError, ModelLocationRefusedError } from '../../domain/location-refused.js';
import { HuggingFaceMediaError } from '../../application/huggingface-invocation.js';
import { describe, it, expect } from 'vitest';
import { APICallError, LoadAPIKeyError, RetryError } from 'ai';
import {
    CLASSIFIED_ERROR_NAMES,
    toErrorOutcome,
} from '../../application/error-outcome.js';
import {
    CapabilityNotDeclaredError,
    InvocationInputError,
    JobBudgetExceededError,
    MissingCredentialsError,
    ModelAccessRequiredError,
    ModelCapabilityUnsupportedError,
    ModelNotInvocableError,
    ModelRemovedError,
} from '../../application/errors.js';
import { AliasUnavailableError, AllRoutesFailedError, NotFoundError } from '../../domain/catalog-resolver.js';
import { GateError } from '../../domain/destination-profile.js';
import { EmbeddingShapeError } from '../../domain/embed-normalizer.js';
import {
    AsyncRequiredError,
    InvalidEmbedItemError,
    NotEmbeddableError,
} from '../../domain/embed-routing.js';
import { JobEnqueueFailedError } from '../../application/enqueue-job.js';
import { ForbiddenError } from '../../domain/policy-checker.js';
import { InvalidCursorError } from '../../infra/invocation-repository.js';
import { PegasusError } from '../../infra/pegasus-adapter.js';
import { TwelveLabsApiError } from '../../infra/twelvelabs-client.js';
import { AudioShakeApiError } from '../../infra/audioshake-client.js';
import { StreamTransferError } from '../../infra/s3-stream-upload.js';
import { WavFormatError } from '../../infra/wav-pcm.js';
import { PromptNotFoundError, PromptVariableError } from '../../infra/prompt-resolver.js';
import { AssetResolveError } from '../../infra/asset-resolver.js';
import { TranscriptionError } from '../../infra/transcription-adapters.js';
import { ElevenLabsError } from '../../infra/elevenlabs-adapter.js';
import { MediaGenerationError } from '../../infra/fal-media-adapter.js';
import { InternalLambdaTimeoutError } from '../../infra/internal-lambda.js';
import { ModelUnavailableError } from '../../domain/model-unavailable.js';
import {
    PipelineMismatchError,
    RunGenerationLimitError,
    RunIdRequiredError,
} from '../../application/run-generation-cap.js';
import { TenantSettingsUnavailableError } from '../../infra/tenants-client.js';

describe('toErrorOutcome', () => {
    // ── One row per error class ───────────────────────────────────────

    const cases: {
        name: string;
        error: unknown;
        httpStatus: number;
        code: string;
        retryable: boolean;
    }[] = [
        {
            name: 'NotFoundError',
            error: new NotFoundError('missing-model'),
            httpStatus: 404,
            code: 'NOT_FOUND',
            retryable: false,
        },
        {
            name: 'AllRoutesFailedError',
            error: new AllRoutesFailedError('r-1', [
                { modelId: 'm-a', error: 'model_not_active' },
            ]),
            httpStatus: 503,
            code: 'ALL_ROUTES_FAILED',
            retryable: false,
        },
        {
            name: 'ForbiddenError',
            error: new ForbiddenError(),
            httpStatus: 403,
            code: 'MODEL_NOT_ALLOWED',
            retryable: false,
        },
        {
            name: 'ModelRemovedError',
            error: new ModelRemovedError('old-model'),
            httpStatus: 410,
            code: 'MODEL_REMOVED',
            retryable: false,
        },
        {
            name: 'GateError (default 422)',
            error: new GateError('CAPABILITY_UNMET', 'destination cannot do this'),
            httpStatus: 422,
            code: 'CAPABILITY_UNMET',
            retryable: false,
        },
        {
            name: 'GateError (binding gate is a 400)',
            error: new GateError('AWAITING_BINDINGS', 'prompt incomplete', {}, 400),
            httpStatus: 400,
            code: 'AWAITING_BINDINGS',
            retryable: false,
        },
        {
            name: 'PromptNotFoundError',
            error: new PromptNotFoundError('p-1', 'live'),
            httpStatus: 400,
            code: 'PROMPT_NOT_FOUND',
            retryable: false,
        },
        {
            name: 'PromptVariableError',
            error: new PromptVariableError('variable missing'),
            httpStatus: 400,
            code: 'PROMPT_VARIABLE_ERROR',
            retryable: false,
        },
        {
            name: 'InvocationInputError',
            error: new InvocationInputError("mode 'audio-transcribe' requires input.audioUrl"),
            httpStatus: 422,
            code: 'VALIDATION_ERROR',
            retryable: false,
        },
        {
            name: 'MissingCredentialsError',
            error: new MissingCredentialsError('fireworks'),
            httpStatus: 422,
            code: 'MISSING_CREDENTIALS',
            retryable: false,
        },
        {
            // Mirrors MODEL_NOT_INVOCABLE: a non-retryable 422 an admin must act on —
            // here in the provider's console, which the message says.
            name: 'ModelAccessRequiredError',
            error: new ModelAccessRequiredError('audioshake/music', 'audioshake'),
            httpStatus: 422,
            code: 'MODEL_ACCESS_REQUIRED',
            retryable: false,
        },
        {
            name: 'AudioShakeApiError (a revoked key is the deployment’s to fix)',
            error: new AudioShakeApiError('AudioShake list models returned 401', {
                statusCode: 422,
                retryable: false,
                code: 'AUDIOSHAKE_UNAUTHORIZED',
            }),
            httpStatus: 422,
            code: 'AUDIOSHAKE_UNAUTHORIZED',
            retryable: false,
        },
        {
            name: 'AudioShakeApiError (throttling is retryable)',
            error: new AudioShakeApiError('AudioShake create task returned 429', {
                statusCode: 503,
                retryable: true,
                code: 'AUDIOSHAKE_THROTTLED',
                throttled: true,
            }),
            httpStatus: 503,
            code: 'AUDIOSHAKE_THROTTLED',
            retryable: true,
        },
        {
            // A dropped stream or a 5xx from the artifact host: a later pickup can copy it.
            name: 'StreamTransferError (a failed fetch is retryable)',
            error: new StreamTransferError('Fetching the artifact from cdn.example failed', {
                code: 'ARTIFACT_FETCH_FAILED',
                retryable: true,
            }),
            httpStatus: 503,
            code: 'ARTIFACT_FETCH_FAILED',
            retryable: true,
        },
        {
            // A link to a host the allowlist refuses never becomes fetchable.
            name: 'StreamTransferError (a refused host is not retryable)',
            error: new StreamTransferError('The artifact link host is not on the allowlist', {
                code: 'ARTIFACT_HOST_NOT_ALLOWED',
                retryable: false,
            }),
            httpStatus: 422,
            code: 'ARTIFACT_HOST_NOT_ALLOWED',
            retryable: false,
        },
        {
            name: 'WavFormatError',
            error: new WavFormatError('WAV_NOT_PCM', 'The WAV audio format is 0x0003 (IEEE float), not PCM'),
            httpStatus: 422,
            code: 'WAV_NOT_PCM',
            retryable: false,
        },
        {
            name: 'PegasusError (4xx is not retryable)',
            error: new PegasusError('bad request', 400, false),
            httpStatus: 400,
            code: 'PEGASUS_ERROR',
            retryable: false,
        },
        {
            name: 'PegasusError (5xx is retryable)',
            error: new PegasusError('upstream down', 502, true),
            httpStatus: 502,
            code: 'PEGASUS_ERROR',
            retryable: true,
        },
        {
            name: 'TranscriptionError (retryable → 503 PROVIDER_UNAVAILABLE)',
            error: new TranscriptionError('provider down', { retryable: true }),
            httpStatus: 503,
            code: 'PROVIDER_UNAVAILABLE',
            retryable: true,
        },
        {
            name: 'TranscriptionError (terminal → TRANSCRIPTION_FAILED)',
            error: new TranscriptionError('bad audio', { statusCode: 415 }),
            httpStatus: 415,
            code: 'TRANSCRIPTION_FAILED',
            retryable: false,
        },
        {
            name: 'TranscriptionError (terminal, no status → 422)',
            error: new TranscriptionError('bad audio'),
            httpStatus: 422,
            code: 'TRANSCRIPTION_FAILED',
            retryable: false,
        },
        {
            // 409, not 422: the request is well-formed and the model exists —
            // the combination conflicts, and the fix is a retry with async.
            name: 'AsyncRequiredError',
            error: new AsyncRequiredError('marengo'),
            httpStatus: 409,
            code: 'ASYNC_REQUIRED',
            retryable: false,
        },
        {
            name: 'NotEmbeddableError',
            error: new NotEmbeddableError('m', 'no video input'),
            httpStatus: 422,
            code: 'MODEL_NOT_EMBEDDABLE',
            retryable: false,
        },
        {
            name: 'InvalidEmbedItemError',
            error: new InvalidEmbedItemError('i-1', 'empty content'),
            httpStatus: 422,
            code: 'INVALID_EMBED_ITEM',
            retryable: false,
        },
        {
            // The provider answered in a shape we cannot read: upstream contract
            // problem, not a caller mistake.
            name: 'EmbeddingShapeError',
            error: new EmbeddingShapeError('unknown shape', {}),
            httpStatus: 502,
            code: 'EMBEDDING_SHAPE_UNRECOGNIZED',
            retryable: false,
        },
        {
            // 503 and retryable: the job row exists and has been marked failed, so
            // resubmitting is the correct caller response — not a 500, which would
            // read as "this is broken" for something the caller can fix by retrying.
            name: 'JobEnqueueFailedError',
            error: new JobEnqueueFailedError('job-1'),
            httpStatus: 503,
            code: 'JOB_ENQUEUE_FAILED',
            retryable: true,
        },
        {
            // Code is VALIDATION_ERROR rather than the class name, matching what
            // the route returned before the mapper existed.
            name: 'InvalidCursorError',
            error: new InvalidCursorError('not base64url-encoded JSON'),
            httpStatus: 400,
            code: 'VALIDATION_ERROR',
            retryable: false,
        },
        {
            // The pipeline run has started all the generation jobs its tenant allows.
            // Not retryable: the same run stays at its limit.
            name: 'RunGenerationLimitError',
            error: new RunGenerationLimitError(2, 2),
            httpStatus: 429,
            code: 'RUN_GENERATION_LIMIT',
            retryable: false,
        },
        {
            name: 'RunIdRequiredError',
            error: new RunIdRequiredError(),
            httpStatus: 400,
            code: 'RUN_ID_REQUIRED',
            retryable: false,
        },
        {
            name: 'PipelineMismatchError',
            error: new PipelineMismatchError(),
            httpStatus: 403,
            code: 'PIPELINE_MISMATCH',
            retryable: false,
        },
        {
            // The limit could not be read; the call is refused, and a retry may pass.
            name: 'TenantSettingsUnavailableError',
            error: new TenantSettingsUnavailableError('HTTP 500'),
            httpStatus: 503,
            code: 'TENANT_SETTINGS_UNAVAILABLE',
            retryable: true,
        },
    ];

    it('carries limit and used on RUN_GENERATION_LIMIT', () => {
        expect(toErrorOutcome(new RunGenerationLimitError(5, 5)).details).toEqual({
            limit: 5,
            used: 5,
        });
    });

    for (const c of cases) {
        it(`maps ${c.name}`, () => {
            const outcome = toErrorOutcome(c.error);
            expect(outcome.httpStatus).toBe(c.httpStatus);
            expect(outcome.code).toBe(c.code);
            expect(outcome.retryable).toBe(c.retryable);
            expect(outcome.recognised).toBe(true);
        });
    }

    // ── Guard: every domain error type has a row above ─────────────────

    it('has a mapping for every error class the invocation pipeline can raise', () => {
        // Fails loudly when someone adds an error class to the pipeline without
        // teaching the mapper about it — the alternative is that the new failure
        // silently becomes a generic 500 in production.
        //
        // Asserted through real INSTANCES rather than by comparing name strings,
        // because that is what catches the subtler mistake: a class whose
        // constructor forgets `this.name`, or sets it to something other than the
        // key the mapper is keyed on, would leave the row unreachable while the
        // name list still looked complete.
        const raisable: Error[] = [
            new NotFoundError('m'),
            new AliasUnavailableError('a', 'disabled'),
            new AllRoutesFailedError('r', []),
            new ForbiddenError(),
            new ModelRemovedError('m'),
            new GateError('CODE', 'msg'),
            new PromptNotFoundError('p', 'live'),
            new PromptVariableError('msg'),
            new InvocationInputError('msg'),
            new CapabilityNotDeclaredError('msg'),
            new MissingCredentialsError('p'),
            new PegasusError('msg', 500, true),
            new TwelveLabsApiError('msg', { statusCode: 503, retryable: true }),
            new TranscriptionError('msg'),
            new ElevenLabsError('msg', { statusCode: 422 }),
            new ModelNotInvocableError('m', 'websocket only'),
            new ModelAccessRequiredError('m', 'audioshake'),
            new ModelCapabilityUnsupportedError('m', 'diarization', 'does not diarize'),
            new AudioShakeApiError('msg', { statusCode: 422, retryable: false, code: 'X' }),
            new StreamTransferError('msg', { code: 'ARTIFACT_TOO_LARGE', retryable: false }),
            new WavFormatError('WAV_UNREADABLE', 'msg'),
            new MediaGenerationError('msg', { statusCode: 422 }),
            new HuggingFaceMediaError('msg', 'PROVIDER_REJECTED_REQUEST', { statusCode: 422 }),
            new AsyncRequiredError('m'),
            new NotEmbeddableError('m', 'no video input'),
            new InvalidEmbedItemError('i-1', 'empty'),
            new EmbeddingShapeError('unknown shape', {}),
            new InvalidCursorError('not base64url-encoded JSON'),
            new JobEnqueueFailedError('job-1'),
            new RunGenerationLimitError(2, 2),
            new RunIdRequiredError(),
            new PipelineMismatchError(),
            new TenantSettingsUnavailableError('HTTP 500'),
            new AssetResolveError('a-1', 'REPRESENTATION_UNAVAILABLE', 404, 'no match'),
            // Thrown by the AI SDK rather than by this service, but classified for
            // the same reason: without a row these fell through to a generic 500 and
            // discarded the provider's own message. Real instances, so the same
            // constructor-forgot-`this.name` mistake is caught here too.
            new APICallError({
                message: 'Billing verification failed.',
                url: 'https://api.meta.ai/v1/chat/completions',
                requestBodyValues: {},
                statusCode: 402,
            }),
            new LoadAPIKeyError({ message: 'Meta provider requires an API key' }),
            new RetryError({
                message: 'Failed after 3 attempts.',
                reason: 'maxRetriesExceeded',
                errors: [new Error('x')],
            }),
            new InternalLambdaTimeoutError('internal/whisper-large-v3-turbo-ct2'),
            new JobBudgetExceededError('internal/whisper-large-v3-turbo-ct2', 900_000),
            new ModelUnavailableError('no eligible Deployment', { blockingStatus: 'updating' }),
            new ModelLocationRefusedError('excluded by policy', { refused: [] }),
            new DataResidencyRefusedError('excluded by residency', { refused: [] }),
        ];

        const unrecognised = raisable
            .filter((error) => !toErrorOutcome(error).recognised)
            .map((error) => error.constructor.name);
        expect(unrecognised).toEqual([]);

        // And nothing in the table is dead weight: every key must be produced by
        // one of the classes above, or it is a typo nothing will ever match.
        const actualNames = new Set(raisable.map((e) => e.name));
        const unreachable = CLASSIFIED_ERROR_NAMES.filter((n) => !actualNames.has(n));
        expect(unreachable).toEqual([]);
    });

    it('marks provider-side failures, and only those, as providerFailure', () => {
        // A provider failure is an invocation: recorded on the ledger and announced.
        const refused = toErrorOutcome(
            new APICallError({
                message: 'Forbidden',
                url: 'https://bedrock-runtime.us-east-1.amazonaws.com/model/x/converse',
                requestBodyValues: {},
                statusCode: 403,
            }),
        );
        expect(refused.providerFailure).toBe(true);
        const slow = toErrorOutcome(new JobBudgetExceededError('internal/m', 900_000));
        expect(slow).toMatchObject({ code: 'MODEL_TIMEOUT', httpStatus: 504, retryable: false, providerFailure: true });
        expect(toErrorOutcome(new InternalLambdaTimeoutError('internal/m'))).toMatchObject({
            code: 'MODEL_TIMEOUT',
            providerFailure: true,
        });
        // Refused before any provider call: not an invocation.
        expect(toErrorOutcome(new NotFoundError('nope')).providerFailure).toBeUndefined();
        expect(toErrorOutcome(new InvocationInputError('bad')).providerFailure).toBeUndefined();
        expect(toErrorOutcome(new Error('boom')).providerFailure).toBeUndefined();
    });

    // ── AI SDK provider refusals ──────────────────────────────────────
    // Bedrock's IAM-layer 403 says why in `Message` (capital M); the SDK's schema reads
    // `message`, so its own message falls back to the status text "Forbidden".
    it('keeps the provider reason the SDK could not parse on an AI_APICallError', () => {
        const reason =
            'User: arn:aws:sts::111122223333:assumed-role/ml-dev-models-api/fn is not authorized to ' +
            'perform: bedrock:InvokeModel on resource: arn:aws:bedrock:us-east-1::foundation-model/' +
            'amazon.nova-2-lite-v1:0 with an explicit deny in a service control policy';
        const outcome = toErrorOutcome(
            new APICallError({
                message: 'Forbidden',
                url: 'https://bedrock-runtime.us-east-1.amazonaws.com/model/x/converse',
                requestBodyValues: {},
                statusCode: 403,
                responseBody: JSON.stringify({ Message: reason }),
            }),
        );
        expect(outcome.code).toBe('PROVIDER_AUTH_FAILED');
        expect(outcome.httpStatus).toBe(502);
        expect(outcome.message).toBe(`Provider returned 403: Forbidden: ${reason}`);
    });

    it('does not repeat a reason the SDK already parsed, and ignores a non-JSON body', () => {
        const parsed = toErrorOutcome(
            new APICallError({
                message: 'Billing verification failed.',
                url: 'https://api.example.test',
                requestBodyValues: {},
                statusCode: 402,
                responseBody: JSON.stringify({ message: 'Billing verification failed.' }),
            }),
        );
        expect(parsed.message).toBe('Provider returned 402: Billing verification failed.');

        const html = toErrorOutcome(
            new APICallError({
                message: 'Forbidden',
                url: 'https://api.example.test',
                requestBodyValues: {},
                statusCode: 403,
                responseBody: '<html>denied</html>',
            }),
        );
        expect(html.message).toBe('Provider returned 403: Forbidden');
    });

    it('names the model, the provider and the fix for MODEL_ACCESS_REQUIRED', () => {
        // The job record and the HTTP error keep only the message, so the hint has to
        // be in it: the fix is in the provider's console, not in Media Lake.
        const outcome = toErrorOutcome(new ModelAccessRequiredError('audioshake/music', 'audioshake'));
        expect(outcome.message).toContain("Model 'audioshake/music'");
        expect(outcome.message).toContain("provider 'audioshake'");
        expect(outcome.message).toContain(
            'Request access in the provider account, then run Sync models on the provider.',
        );
    });

    it('maps TwelveLabsApiError with the transport retryable flag and status intact', () => {
        const throttled = toErrorOutcome(
            new TwelveLabsApiError('TwelveLabs embed returned 429', { statusCode: 503, retryable: true }),
        );
        expect(throttled.httpStatus).toBe(503);
        expect(throttled.retryable).toBe(true);
        expect(throttled.code).toBe('TWELVELABS_API_ERROR');

        const invalid = toErrorOutcome(
            new TwelveLabsApiError('bad option', {
                statusCode: 422,
                retryable: false,
                code: 'EMBED_OPTION_UNSUPPORTED',
            }),
        );
        expect(invalid.httpStatus).toBe(422);
        expect(invalid.retryable).toBe(false);
        expect(invalid.code).toBe('EMBED_OPTION_UNSUPPORTED');
    });

    // ── Media generation (fal / Higgsfield adapters) ──────────────────

    it.each([
        // [statusCode, retryable, expected code, expected httpStatus]
        [400, false, 'PROVIDER_REJECTED_REQUEST', 502],
        [401, false, 'PROVIDER_AUTH_FAILED', 502],
        [403, false, 'PROVIDER_BILLING_REQUIRED', 502],
        [429, true, 'PROVIDER_RATE_LIMITED', 503],
        [503, true, 'PROVIDER_UNAVAILABLE', 503],
        [undefined, false, 'GENERATION_FAILED', 502],
        [undefined, true, 'PROVIDER_UNAVAILABLE', 503],
    ] as const)(
        'maps MediaGenerationError status=%s retryable=%s to %s',
        (statusCode, retryable, code, httpStatus) => {
            // Regression: these all used to fall through to 500 INTERNAL_ERROR, so a
            // live Higgsfield validation failure named nothing an operator could act on.
            const outcome = toErrorOutcome(
                new MediaGenerationError('Higgsfield said no', {
                    ...(statusCode !== undefined ? { statusCode } : {}),
                    retryable,
                }),
            );
            expect(outcome.recognised).toBe(true);
            expect(outcome.code).toBe(code);
            expect(outcome.httpStatus).toBe(httpStatus);
            expect(outcome.retryable).toBe(retryable);
            expect(outcome.message).toContain('Higgsfield said no');
        },
    );

    it('maps a media adapter missing-key error to PROVIDER_CREDENTIAL_MISSING', () => {
        const outcome = toErrorOutcome(
            new MediaGenerationError(
                'Higgsfield provider requires an API key from the Integration Service',
                { statusCode: 422 },
            ),
        );
        expect(outcome.code).toBe('PROVIDER_CREDENTIAL_MISSING');
        expect(outcome.httpStatus).toBe(422);
    });

    // ── Structured payloads ───────────────────────────────────────────

    it('maps AssetResolveError with the Asset Service decision code intact', () => {
        const outcome = toErrorOutcome(
            new AssetResolveError('a-1', 'ASSET_RESOLVE_ARCHIVED', 409, 'restore first', {
                archivedComponentIds: ['c-1'],
            }),
        );
        expect(outcome.httpStatus).toBe(409);
        // The service's own decision code survives so "restore it" stays
        // distinguishable from "re-ingest it" through both transports.
        expect(outcome.code).toBe('ASSET_RESOLVE_ARCHIVED');
        // Re-running a job cannot make a representation appear.
        expect(outcome.retryable).toBe(false);
        expect(outcome.recognised).toBe(true);
    });

    it('carries routesTried in the shape the failure event needs', () => {
        const outcome = toErrorOutcome(
            new AllRoutesFailedError('r-1', [
                { modelId: 'm-a', error: 'timeout' },
                { modelId: 'm-b', error: 'not_found' },
            ]),
        );
        expect(outcome.routesTried).toEqual([
            { modelId: 'm-a', error: 'timeout', retries: 0 },
            { modelId: 'm-b', error: 'not_found', retries: 0 },
        ]);
    });

    it('passes a gate payload through untouched', () => {
        // `GateError.details` is an object, not a list of field errors. Narrowing
        // it to an array would drop the unmet requirement a UI renders.
        const outcome = toErrorOutcome(
            new GateError('CAPABILITY_UNMET', 'no video input', {
                unmet: ['video_input'],
                passCount: 2,
            }),
        );
        expect(outcome.details).toEqual({ unmet: ['video_input'], passCount: 2 });
    });

    it('reports routesTried as an empty list rather than undefined when absent', () => {
        // The route distinguishes "announce this failure" from "reject the
        // request" by whether routesTried is defined at all, so an
        // AllRoutesFailedError without routes must still be announceable.
        const outcome = toErrorOutcome(new AllRoutesFailedError('r-1', []));
        expect(outcome.routesTried).toEqual([]);
    });

    // ── Unrecognised ──────────────────────────────────────────────────

    it('marks an unknown error unrecognised and retryable', () => {
        const outcome = toErrorOutcome(new Error('kaboom'));
        expect(outcome.recognised).toBe(false);
        expect(outcome.httpStatus).toBe(500);
        expect(outcome.code).toBe('INTERNAL_ERROR');
        // Preserved for logging; the route substitutes a fixed string in the body.
        expect(outcome.message).toBe('kaboom');
        expect(outcome.retryable).toBe(true);
    });

    it('does not throw on a non-Error value', () => {
        expect(() => toErrorOutcome('a string')).not.toThrow();
        expect(() => toErrorOutcome(undefined)).not.toThrow();
        expect(() => toErrorOutcome(null)).not.toThrow();
        expect(toErrorOutcome(null).recognised).toBe(false);
    });
});

describe('toErrorOutcome — MODEL_UNAVAILABLE (runtime models)', () => {
    const sdk = (name: string, message: string) => Object.assign(new Error(message), { name });

    it('no eligible Deployment: 503, retryable, naming the blocking status', () => {
        const outcome = toErrorOutcome(
            new ModelUnavailableError("Model 'moss' has no eligible Deployment: D1 is 'waiting_for_capacity'", {
                providerModelId: 'moss',
                deploymentId: 'D1',
                blockingStatus: 'waiting_for_capacity',
            }),
        );
        expect(outcome).toMatchObject({
            httpStatus: 503,
            code: 'MODEL_UNAVAILABLE',
            retryable: true,
            recognised: true,
            details: { blockingStatus: 'waiting_for_capacity', deploymentId: 'D1' },
        });
        expect(outcome.message).toContain('waiting_for_capacity');
        // Refused before any provider call: not an invocation.
        expect(outcome.providerFailure).toBeUndefined();
    });

    it('keeps a non-retryable unavailability non-retryable (a removed Model)', () => {
        const outcome = toErrorOutcome(
            new ModelUnavailableError('removed', { blockingStatus: 'removed' }, { retryable: false }),
        );
        expect(outcome).toMatchObject({ code: 'MODEL_UNAVAILABLE', retryable: false });
    });

    it.each([
        ['ValidationException', 'Could not find endpoint "ml-dev-model-moss".', 'endpoint_not_found'],
        ['ResourceNotFound', 'Endpoint ml-dev-model-moss not found', 'endpoint_not_found'],
        [
            'ResourceNotFoundException',
            'Function not found: arn:aws:lambda:eu-west-1:123456789012:function:ml-dev-model-x:live',
            'function_not_found',
        ],
        ['ValidationException', 'Endpoint ml-dev-model-moss is in Updating status', 'Updating'],
    ])('an unwrapped %s ("%s") is MODEL_UNAVAILABLE (%s)', (name, message, blocking) => {
        const outcome = toErrorOutcome(sdk(name, message));
        expect(outcome).toMatchObject({
            httpStatus: 503,
            code: 'MODEL_UNAVAILABLE',
            retryable: true,
            recognised: true,
            details: { blockingStatus: blocking },
        });
    });

    it('leaves every other ValidationException / ResourceNotFoundException on its own path', () => {
        expect(toErrorOutcome(sdk('ValidationException', 'Value at maxResults failed')).code).toBe(
            'INTERNAL_ERROR',
        );
        expect(toErrorOutcome(sdk('ResourceNotFoundException', 'Requested resource not found: Table')).code).toBe(
            'INTERNAL_ERROR',
        );
    });
});


describe('location refusals', () => {
    it('are 403 and not retryable', () => {
        for (const [error, code] of [
            [new ModelLocationRefusedError('m', { refused: [] }), 'MODEL_LOCATION_REFUSED'],
            [new DataResidencyRefusedError('m', { refused: [] }), 'DATA_RESIDENCY_REFUSED'],
        ] as const) {
            const out = toErrorOutcome(error);
            expect(out.recognised).toBe(true);
            expect(out.code).toBe(code);
            expect(out.httpStatus).toBe(403);
            expect(out.retryable).toBe(false);
        }
    });
});

describe('AI_RetryError', () => {
    function apiCall(statusCode: number, message: string): APICallError {
        return new APICallError({
            message,
            url: 'https://bedrock-runtime.us-east-1.amazonaws.com/model/x/converse',
            requestBodyValues: {},
            statusCode,
        });
    }
    function retryError(last: Error): RetryError {
        return new RetryError({
            message: `Failed after 3 attempts. Last error: ${last.message}`,
            reason: 'maxRetriesExceeded',
            errors: [last, last, last],
        });
    }

    it('takes the outcome of the provider error it gave up on (a Bedrock throttle)', () => {
        const outcome = toErrorOutcome(
            retryError(apiCall(429, 'Too many tokens, please wait before trying again.')),
        );
        expect(outcome.code).toBe('PROVIDER_RATE_LIMITED');
        expect(outcome.httpStatus).toBe(503);
        expect(outcome.retryable).toBe(true);
        expect(outcome.recognised).toBe(true);
        expect(outcome.providerFailure).toBe(true);
    });

    it('keeps a provider refusal non-retryable', () => {
        const outcome = toErrorOutcome(retryError(apiCall(400, 'bad request')));
        expect(outcome.code).toBe('PROVIDER_REJECTED_REQUEST');
        expect(outcome.retryable).toBe(false);
    });

    it('is a retryable provider failure when the cause is unknown', () => {
        const outcome = toErrorOutcome(retryError(new Error('socket hang up')));
        expect(outcome.code).toBe('PROVIDER_UNAVAILABLE');
        expect(outcome.retryable).toBe(true);
    });
});
