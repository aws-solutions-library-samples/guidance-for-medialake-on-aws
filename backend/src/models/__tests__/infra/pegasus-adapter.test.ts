/**
 * Unit tests for infra/pegasus-adapter.ts — TwelveLabs Pegasus transport.
 *
 * Pegasus is the destination that breaks every chat-API assumption: no messages,
 * no roles, two mutually-exclusive request shapes, and a pass count that is
 * billed per segment definition. These tests pin the parts that cost money or
 * fail opaquely.
 *
 */

import { describe, it, expect, afterEach, vi } from 'vitest';
import {
    buildAnalyzeBody,
    getPegasusTask,
    invokePegasus,
    passCountOf,
    SEGMENTATION_DEFAULT_MAX_TOKENS,
    submitPegasusTask,
    toSegmentField,
    MAX_ENUM_VALUES_PER_SEGMENT,
    MAX_FIELDS_PER_SEGMENT,
    MAX_SEGMENT_DEFINITIONS,
    normalizePegasusResponse,
    transcriptSegmentsOf,
    PegasusError,
    validateSegmentDefinitions,
    _resetFetchFn,
    _setFetchFn,
    type PegasusRequest,
} from '../../infra/pegasus-adapter.js';
import {
    _resetTwelveLabsPresignFn,
    _setTwelveLabsPresignFn,
    TWELVELABS_MEDIA_URL_TTL_SECONDS,
} from '../../infra/twelvelabs-client.js';
import type { ProviderCredentials, ResolvedModel } from '../../domain/models.js';
import type { PegasusSegmentDefinition as SegmentDefinition } from '../../domain/prompt-ir.js';

// ── Fixtures ──────────────────────────────────────────────────────────

const MODEL = {
    modelId: 'pegasus',
    providerId: 'twelvelabs',
    providerModelId: 'pegasus1.5',
    region: 'us-east-1',
    status: 'active',
    capabilities: ['video-analyze'],
    inputModalities: ['video', 'text'],
    outputModalities: ['text'],
    supportsStreaming: false,
} as unknown as ResolvedModel;

const CREDENTIALS: ProviderCredentials = { apiKey: 'tl-key' };

function makeDefinition(overrides: Partial<SegmentDefinition> = {}): SegmentDefinition {
    return {
        name: 'action',
        prompt: 'Describe the action',
        fields: {},
        timeRanges: [],
        maxTokens: null,
        ...overrides,
    };
}

function makeRequest(overrides: Partial<PegasusRequest> = {}): PegasusRequest {
    return {
        model: MODEL,
        credentials: CREDENTIALS,
        prompt: 'What happens in this clip?',
        mediaSources: [{ name: 'main', url: 'https://x/clip.mp4', type: 'video' }],
        ...overrides,
    };
}

/** Install a fetch that records its call and returns `body` with `status`. */
function stubFetch(body: unknown, status = 200) {
    const calls: { url: string; init: RequestInit }[] = [];
    const fn = vi.fn(async (url: unknown, init: unknown) => {
        calls.push({ url: String(url), init: init as RequestInit });
        return {
            ok: status >= 200 && status < 300,
            status,
            statusText: 'stub',
            json: async () => body,
            text: async () => (typeof body === 'string' ? body : JSON.stringify(body)),
        } as unknown as Response;
    });
    _setFetchFn(fn as unknown as typeof globalThis.fetch);
    return { calls, fn };
}

/** The JSON body of the single recorded request. */
function sentBody(calls: { init: RequestInit }[]): Record<string, unknown> {
    return JSON.parse(String(calls[0].init.body));
}

afterEach(() => {
    _resetFetchFn();
    _resetTwelveLabsPresignFn();
    vi.restoreAllMocks();
});

// ── Limit validation ──────────────────────────────────────────────────

describe('validateSegmentDefinitions', () => {
    it('accepts a definition set inside every limit', () => {
        expect(validateSegmentDefinitions([makeDefinition()])).toEqual([]);
    });

    it('mirrors the Prompt Service limits exactly', () => {
        // Duplicated deliberately across the two services; if either side drifts
        // the destination rejects a prompt the author was told was valid.
        expect(MAX_SEGMENT_DEFINITIONS).toBe(20);
        expect(MAX_ENUM_VALUES_PER_SEGMENT).toBe(100);
        expect(MAX_FIELDS_PER_SEGMENT).toBe(20);
    });

    it('rejects more than 20 definitions', () => {
        const many = Array.from({ length: MAX_SEGMENT_DEFINITIONS + 1 }, (_, i) =>
            makeDefinition({ name: `d${i}` }),
        );
        const errors = validateSegmentDefinitions(many);
        expect(errors).toHaveLength(1);
        expect(errors[0]).toContain('21 segment definitions');
    });

    it('allows exactly 20 definitions', () => {
        const exactly = Array.from({ length: MAX_SEGMENT_DEFINITIONS }, (_, i) =>
            makeDefinition({ name: `d${i}` }),
        );
        expect(validateSegmentDefinitions(exactly)).toEqual([]);
    });

    it('rejects more than 20 fields in one definition', () => {
        const fields: Record<string, unknown> = {};
        for (let i = 0; i <= MAX_FIELDS_PER_SEGMENT; i += 1) fields[`f${i}`] = { type: 'string' };
        const errors = validateSegmentDefinitions([makeDefinition({ fields })]);
        expect(errors[0]).toContain('21 fields');
    });

    it('rejects more than 100 enum values, in either spelling', () => {
        const tooMany = Array.from({ length: MAX_ENUM_VALUES_PER_SEGMENT + 1 }, (_, i) => `v${i}`);

        // JSON Schema spelling.
        expect(
            validateSegmentDefinitions([makeDefinition({ fields: { k: { enum: tooMany } } })])[0],
        ).toContain('101 enum values');

        // Pegasus field-syntax spelling.
        expect(
            validateSegmentDefinitions([makeDefinition({ fields: { k: { values: tooMany } } })])[0],
        ).toContain('101 enum values');
    });

    it('reports every problem in one pass', () => {
        // An author fixing a 20-definition contract should not have to submit
        // twenty times to discover twenty errors.
        const tooMany = Array.from({ length: 101 }, (_, i) => `v${i}`);
        const wideFields: Record<string, unknown> = {};
        for (let i = 0; i <= MAX_FIELDS_PER_SEGMENT; i += 1) wideFields[`f${i}`] = {};
        const errors = validateSegmentDefinitions([
            makeDefinition({ name: 'a', fields: { k: { enum: tooMany } } }),
            makeDefinition({ name: 'b', fields: wideFields }),
        ]);
        expect(errors).toHaveLength(2);
    });

    it('ignores a field spec that declares no enum', () => {
        expect(
            validateSegmentDefinitions([
                makeDefinition({ fields: { k: { type: 'string' }, j: null, i: 'string' } }),
            ]),
        ).toEqual([]);
    });
});

// ── Request construction (TwelveLabs v1.3) ────────────────────────────

describe('invokePegasus request', () => {
    it('sends the v1.3 general-analysis shape with the x-api-key header', async () => {
        const { calls } = stubFetch({ data: 'A dog runs.', finish_reason: 'stop' });
        await invokePegasus(makeRequest());

        expect(calls[0].url).toBe('https://api.twelvelabs.io/v1.3/analyze');
        const headers = calls[0].init.headers as Record<string, string>;
        // A bare key, not a bearer token — TwelveLabs rejects the Authorization form.
        expect(headers['x-api-key']).toBe('tl-key');
        expect(headers.Authorization).toBeUndefined();

        const body = sentBody(calls);
        expect(body.model_name).toBe('pegasus1.5');
        expect(body.video).toEqual({ type: 'url', url: 'https://x/clip.mp4' });
        expect(body.prompt).toBe('What happens in this clip?');
        // Non-streaming: the adapter reads one JSON body, not NDJSON.
        expect(body.stream).toBe(false);
        expect(body).not.toHaveProperty('media_sources');
        expect(body).not.toHaveProperty('analysis_mode');
    });

    it('switches to prompt_v2 when reference images accompany the prompt', async () => {
        const { calls } = stubFetch({ data: 'yes' });
        await invokePegasus(
            makeRequest({
                prompt: 'Is <@anchor> on screen?',
                mediaSources: [
                    { name: 'main', url: 'https://x/clip.mp4', type: 'video' },
                    { name: 'anchor', url: 'https://x/anchor.jpg', type: 'image' },
                ],
            }),
        );
        const body = sentBody(calls);
        expect(body).not.toHaveProperty('prompt');
        expect(body.prompt_v2).toEqual({
            input_text: 'Is <@anchor> on screen?',
            media_sources: [{ name: 'anchor', media_type: 'image', url: 'https://x/anchor.jpg' }],
        });
    });

    it('presigns an s3:// video reference before it leaves the service', async () => {
        const presign = vi.fn(async (uri: string, ttl: number) => `https://signed/${uri.slice(5)}?ttl=${ttl}`);
        _setTwelveLabsPresignFn(presign);
        const { calls } = stubFetch({ data: 'x' });
        await invokePegasus(
            makeRequest({ mediaSources: [{ name: 'main', url: 's3://bucket/news.mp4', type: 'video' }] }),
        );
        // Long enough for a task queued at TwelveLabs, not the resolver's 15 minutes.
        expect(presign).toHaveBeenCalledWith('s3://bucket/news.mp4', TWELVELABS_MEDIA_URL_TTL_SECONDS);
        expect((sentBody(calls).video as Record<string, unknown>).url).toMatch(/^https:\/\/signed\//);
    });

    it('references a TwelveLabs asset id when no video URL is supplied', async () => {
        const { calls } = stubFetch({ data: 'x' });
        await invokePegasus(makeRequest({ mediaSources: [], videoId: 'asset_1', temperature: 0.2, maxTokens: 512 }));
        const body = sentBody(calls);
        expect(body.video).toEqual({ type: 'asset_id', asset_id: 'asset_1' });
        expect(body.temperature).toBe(0.2);
        expect(body.max_tokens).toBe(512);
    });

    it('carries the analysis window', async () => {
        const { calls } = stubFetch({ data: 'x' });
        await invokePegasus(makeRequest({ startTime: 5, endTime: 30 }));
        expect(sentBody(calls)).toMatchObject({ start_time: 5, end_time: 30 });
    });

    it('refuses a request with no video before spending a call', async () => {
        const { fn } = stubFetch({ data: 'x' });
        await expect(invokePegasus(makeRequest({ mediaSources: [] }))).rejects.toMatchObject({
            code: 'PEGASUS_NO_VIDEO',
        });
        expect(fn).not.toHaveBeenCalled();
    });

    it('refuses segmentation inline, because TwelveLabs serves it only as a task', async () => {
        const { fn } = stubFetch({ data: 'x' });
        await expect(
            invokePegasus(makeRequest({ prompt: undefined, segmentDefinitions: [makeDefinition()] })),
        ).rejects.toMatchObject({ code: 'PEGASUS_ASYNC_REQUIRED', statusCode: 409 });
        expect(fn).not.toHaveBeenCalled();
    });

    it('honours a tenant-configured endpoint override and strips its trailing slash', async () => {
        const { calls } = stubFetch({ data: 'x' });
        await invokePegasus(
            makeRequest({ credentials: { apiKey: 'k', endpoint: 'https://proxy.internal/v1/' } }),
        );
        expect(calls[0].url).toBe('https://proxy.internal/v1/analyze');
    });
});

describe('buildAnalyzeBody — segmentation', () => {
    it('builds the time_based_metadata shape TwelveLabs documents', async () => {
        const body = await buildAnalyzeBody(
            makeRequest({
                prompt: undefined,
                segmentDefinitions: [
                    makeDefinition({
                        name: 'story',
                        prompt: 'A distinct news story',
                        fields: {
                            headline: { type: 'string', description: 'The story headline' },
                            topics: { type: 'array', items: { type: 'string' }, description: 'Topics' },
                            sentiment: { type: 'string', enum: ['positive', 'neutral', 'negative'] },
                            summary: 'One-sentence summary',
                        },
                    }),
                ],
            }),
        );

        expect(body.analysis_mode).toBe('time_based_metadata');
        // TwelveLabs' own segmentation default; a failed task returns no partial output.
        expect(body.max_tokens).toBe(SEGMENTATION_DEFAULT_MAX_TOKENS);
        expect(body).not.toHaveProperty('prompt');
        expect(body.response_format).toEqual({
            type: 'segment_definitions',
            segment_time_format: 'seconds',
            segment_definitions: [
                {
                    id: 'story',
                    description: 'A distinct news story',
                    fields: [
                        { name: 'headline', type: 'string', description: 'The story headline' },
                        { name: 'topics', type: 'array', description: 'Topics', items: { type: 'string' } },
                        {
                            name: 'sentiment',
                            type: 'string',
                            description: 'sentiment',
                            enum: ['positive', 'neutral', 'negative'],
                        },
                        { name: 'summary', type: 'string', description: 'One-sentence summary' },
                    ],
                },
            ],
        });
    });

    it('sends per-definition time ranges and then omits the conflicting top-level window', async () => {
        const body = await buildAnalyzeBody(
            makeRequest({
                prompt: undefined,
                startTime: 0,
                endTime: 60,
                minSegmentDuration: 4,
                segmentDefinitions: [makeDefinition({ timeRanges: [{ start: 0, end: 10 }] })],
            }),
        );
        const definition = (body.response_format as { segment_definitions: Record<string, unknown>[] })
            .segment_definitions[0];
        expect(definition.time_ranges).toEqual([{ start_time: 0, end_time: 10 }]);
        expect(body).not.toHaveProperty('start_time');
        expect(body).not.toHaveProperty('min_segment_duration');
    });

    it('sends the window and segment bounds when no definition narrows itself', async () => {
        const body = await buildAnalyzeBody(
            makeRequest({
                prompt: undefined,
                startTime: 0,
                endTime: 60,
                minSegmentDuration: 4,
                maxSegmentDuration: 120,
                segmentDefinitions: [makeDefinition()],
            }),
        );
        expect(body).toMatchObject({
            start_time: 0,
            end_time: 60,
            min_segment_duration: 4,
            max_segment_duration: 120,
        });
    });

    it('defaults a timestamp field to seconds, and never sends enum on one', () => {
        expect(toSegmentField('at', { type: 'timestamp', enum: ['x'] })).toEqual({
            name: 'at',
            type: 'timestamp',
            description: 'at',
            format: 'seconds',
        });
    });

    it('reads an unknown field type as string rather than sending a value TwelveLabs rejects', () => {
        expect(toSegmentField('x', { type: 'object' }).type).toBe('string');
    });
});

describe('Pegasus analysis tasks', () => {
    it('submits to /analyze/tasks with an idempotency key', async () => {
        const { calls } = stubFetch({ task_id: 'task-1', status: 'queued' }, 202);
        const submitted = await submitPegasusTask(
            makeRequest({ prompt: undefined, segmentDefinitions: [makeDefinition(), makeDefinition({ name: 'b', fields: { x: 'y' } })] }),
            'job-123',
        );
        expect(calls[0].url).toBe('https://api.twelvelabs.io/v1.3/analyze/tasks');
        expect((calls[0].init.headers as Record<string, string>)['Idempotency-Key']).toBe('job-123');
        expect(submitted).toEqual({ taskId: 'task-1', status: 'pending', passCount: 2 });
    });

    it('reads a ready segmentation task into labelled, time-coded segments', async () => {
        stubFetch({
            task_id: 'task-1',
            status: 'ready',
            result: {
                generation_id: 'g',
                finish_reason: 'stop',
                usage: { output_tokens: 40 },
                data: JSON.stringify({
                    story: [
                        { start_time: 0, end_time: 12.5, metadata: { headline: 'Markets open higher' } },
                        { start_time: 12.5, end_time: 40, metadata: { headline: 'Rate decision' } },
                    ],
                }),
            },
        });
        const state = await getPegasusTask('task-1', CREDENTIALS, 1, 'segments');
        expect(state.status).toBe('ready');
        expect(state.result?.segments).toEqual([
            { startSeconds: 0, endSeconds: 12.5, definitionName: 'story', fields: { headline: 'Markets open higher' } },
            { startSeconds: 12.5, endSeconds: 40, definitionName: 'story', fields: { headline: 'Rate decision' } },
        ]);
        expect(state.result?.text).toBe('');
    });

    it('reports a failed task with TwelveLabs own reason', async () => {
        stubFetch({ task_id: 't', status: 'failed', error: { message: 'reached max_tokens' } });
        const state = await getPegasusTask('t', CREDENTIALS, 1, 'segments');
        expect(state).toMatchObject({ status: 'failed', failureMessage: 'reached max_tokens' });
    });

    it('folds queued and pending into pending, and keeps processing distinct', async () => {
        stubFetch({ task_id: 't', status: 'queued' });
        expect((await getPegasusTask('t', CREDENTIALS, 1, 'general')).status).toBe('pending');
        stubFetch({ task_id: 't', status: 'processing' });
        expect((await getPegasusTask('t', CREDENTIALS, 1, 'general')).status).toBe('processing');
    });
});

// ── Refusals ──────────────────────────────────────────────────────────

describe('invokePegasus refusals', () => {
    it('refuses without an API key and never calls out', async () => {
        const { fn } = stubFetch({ data: 'x' });
        await expect(
            invokePegasus(makeRequest({ credentials: {} as ProviderCredentials })),
        ).rejects.toMatchObject({ code: 'MISSING_CREDENTIALS', statusCode: 422, retryable: false });
        expect(fn).not.toHaveBeenCalled();
    });

    it('refuses when both a prompt and definitions are given', async () => {
        // Sending both would let the provider pick, and the caller would be billed
        // for a pass count it did not request.
        const { fn } = stubFetch({ data: 'x' });
        await expect(
            invokePegasus(makeRequest({ segmentDefinitions: [makeDefinition()] })),
        ).rejects.toMatchObject({ code: 'PEGASUS_MODE_CONFLICT' });
        expect(fn).not.toHaveBeenCalled();
    });

    it('refuses when neither a prompt nor definitions are given', async () => {
        await expect(
            invokePegasus(makeRequest({ prompt: '   ', segmentDefinitions: [] })),
        ).rejects.toThrow(/either a prompt or segment definitions/);
    });

    it('refuses an over-limit definition set before spending a request', async () => {
        const { fn } = stubFetch({ data: [] });
        const many = Array.from({ length: 21 }, (_, i) => makeDefinition({ name: `d${i}` }));
        await expect(
            invokePegasus(makeRequest({ prompt: undefined, segmentDefinitions: many })),
        ).rejects.toMatchObject({ code: 'PEGASUS_LIMIT_EXCEEDED', retryable: false });
        expect(fn).not.toHaveBeenCalled();
    });
});

// ── Transport errors ──────────────────────────────────────────────────

describe('invokePegasus transport errors', () => {
    it('marks a 500 retryable so alias failover advances', async () => {
        stubFetch('upstream exploded', 500);
        await expect(invokePegasus(makeRequest())).rejects.toMatchObject({
            retryable: true,
            statusCode: 503,
        });
    });

    it('marks a 429 retryable', async () => {
        stubFetch('slow down', 429);
        await expect(invokePegasus(makeRequest())).rejects.toMatchObject({ retryable: true });
    });

    it('marks a 400 non-retryable — another route would fail identically', async () => {
        stubFetch('bad request', 400);
        await expect(invokePegasus(makeRequest())).rejects.toMatchObject({
            retryable: false,
            statusCode: 422,
        });
    });

    it('includes the provider detail in the message', async () => {
        stubFetch('index not found', 404);
        await expect(invokePegasus(makeRequest())).rejects.toThrow(/404: index not found/);
    });

    it('still reports the status when the error body cannot be read', async () => {
        _setFetchFn((async () =>
            ({
                ok: false,
                status: 502,
                statusText: 'Bad Gateway',
                text: async () => {
                    throw new Error('stream closed');
                },
            }) as unknown as Response) as unknown as typeof globalThis.fetch);

        await expect(invokePegasus(makeRequest())).rejects.toThrow(/502: Bad Gateway/);
    });

    it('is a PegasusError, so the route maps it to a status rather than a 500', async () => {
        stubFetch('nope', 400);
        await expect(invokePegasus(makeRequest())).rejects.toBeInstanceOf(PegasusError);
    });
});

// ── Pass count ────────────────────────────────────────────────────────

describe('pass count', () => {
    it('reports one pass for general analysis', async () => {
        stubFetch({ data: 'x' });
        expect((await invokePegasus(makeRequest())).passCount).toBe(1);
    });

    it('reports one pass per segment definition, because each is billed fully', () => {
        expect(
            passCountOf({
                segmentDefinitions: [
                    makeDefinition({ name: 'a' }),
                    makeDefinition({ name: 'b' }),
                    makeDefinition({ name: 'c' }),
                ],
            }),
        ).toBe(3);
    });
});

// ── Response normalization ────────────────────────────────────────────

describe('normalizePegasusResponse', () => {
    it('reads a string data field as free text', () => {
        const result = normalizePegasusResponse({ data: 'A dog runs.' }, 1);
        expect(result.text).toBe('A dog runs.');
        expect(result.segments).toEqual([]);
    });

    it('reads an array data field as segments', () => {
        const result = normalizePegasusResponse(
            { data: [{ start: 1.5, end: 4, name: 'action', mood: 'tense' }] },
            2,
        );
        expect(result.segments).toEqual([
            {
                startSeconds: 1.5,
                endSeconds: 4,
                definitionName: 'action',
                fields: { mood: 'tense' },
            },
        ]);
        expect(result.passCount).toBe(2);
    });

    it('reads a top-level segments array', () => {
        const result = normalizePegasusResponse(
            { segments: [{ start_sec: 0, end_sec: 2, definition_name: 'd', label: 'x' }] },
            1,
        );
        expect(result.segments[0]).toEqual({
            startSeconds: 0,
            endSeconds: 2,
            definitionName: 'd',
            fields: { label: 'x' },
        });
    });

    it('falls back to a top-level text field', () => {
        expect(normalizePegasusResponse({ text: 'answer' }, 1).text).toBe('answer');
    });

    it('prefers data over text when both are present', () => {
        expect(normalizePegasusResponse({ data: 'from data', text: 'from text' }, 1).text).toBe(
            'from data',
        );
    });

    it('keeps author field names verbatim rather than filtering to a fixed list', () => {
        const result = normalizePegasusResponse(
            { data: [{ start: 0, weird_custom_field: 42, nested: { a: 1 } }] },
            1,
        );
        expect(result.segments[0].fields).toEqual({ weird_custom_field: 42, nested: { a: 1 } });
    });

    it('nulls out non-numeric time bounds instead of coercing them', () => {
        const result = normalizePegasusResponse({ data: [{ start: 'soon', end: null }] }, 1);
        expect(result.segments[0].startSeconds).toBeNull();
        expect(result.segments[0].endSeconds).toBeNull();
    });

    it('tolerates a non-object segment', () => {
        const result = normalizePegasusResponse({ data: [null, 'garbage'] }, 1);
        expect(result.segments).toHaveLength(2);
        expect(result.segments[0].fields).toEqual({});
    });

    it('accepts both usage spellings TwelveLabs has shipped', () => {
        expect(
            normalizePegasusResponse({ usage: { input_tokens: 10, output_tokens: 3 } }, 1).usage,
        // total derived from the parts when the provider omits it
        ).toEqual({ promptTokens: 10, completionTokens: 3, totalTokens: 13 });

        expect(
            normalizePegasusResponse(
                { usage: { prompt_tokens: 7, completion_tokens: 2, total_tokens: 9 } },
                1,
            ).usage,
        ).toEqual({ promptTokens: 7, completionTokens: 2, totalTokens: 9 });
    });

    it('zeroes usage rather than emitting NaN when the provider omits it', () => {
        // A NaN would flow into the cost calculator and poison the invocation record.
        expect(normalizePegasusResponse({}, 1).usage).toEqual({
            promptTokens: 0,
            completionTokens: 0,
            totalTokens: 0,
        });
    });

    it('retains the raw body for audit', () => {
        const body = { data: 'x', something_new: true };
        expect(normalizePegasusResponse(body, 1).raw).toBe(body);
    });
});

describe('Pegasus refusals before the provider is called', () => {
    it('maps a presign failure to a typed PegasusError without echoing the reference', async () => {
        _setTwelveLabsPresignFn(async () => null);
        const { fn } = stubFetch({ data: 'x' });
        const error = await invokePegasus(
            makeRequest({ mediaSources: [{ name: 'main', url: 's3://tenant-bucket/secret/key.mp4', type: 'video' }] }),
        ).catch((e: unknown) => e);
        expect(error).toBeInstanceOf(PegasusError);
        expect(error).toMatchObject({ statusCode: 422, code: 'MEDIA_REFERENCE_UNSIGNABLE' });
        expect((error as Error).message).not.toMatch(/secret\/key/);
        expect(fn).not.toHaveBeenCalled();
    });

    it('maps a presign failure on the task path the same way', async () => {
        _setTwelveLabsPresignFn(async () => null);
        await expect(
            submitPegasusTask(
                makeRequest({ mediaSources: [{ name: 'main', url: 's3://b/k.mp4', type: 'video' }] }),
                'job-1',
            ),
        ).rejects.toMatchObject({ code: 'MEDIA_REFERENCE_UNSIGNABLE', statusCode: 422 });
    });

    it('refuses a task submit with no credential before presigning anything', async () => {
        const presign = vi.fn(async () => 'https://signed');
        _setTwelveLabsPresignFn(presign);
        const { fn } = stubFetch({ task_id: 't' });
        await expect(
            submitPegasusTask(
                makeRequest({
                    credentials: {} as ProviderCredentials,
                    mediaSources: [{ name: 'main', url: 's3://b/k.mp4', type: 'video' }],
                }),
            ),
        ).rejects.toMatchObject({ code: 'MISSING_CREDENTIALS', statusCode: 422, retryable: false });
        expect(presign).not.toHaveBeenCalled();
        expect(fn).not.toHaveBeenCalled();
    });
});

describe('transcriptSegmentsOf', () => {
    it('normalizes a text model\'s transcript-method answer as the Pegasus shape, with cue timecodes as seconds', () => {
        const answer = {
            news_story: [
                { start_time: '00:00:05.000', end_time: '00:01:30.500', metadata: { headline: 'Floods' } },
            ],
            interview: [],
        };
        expect(transcriptSegmentsOf(answer)).toEqual([
            { definitionName: 'news_story', startSeconds: 5, endSeconds: 90.5, fields: { headline: 'Floods' } },
        ]);
        expect(transcriptSegmentsOf(JSON.stringify(answer))).toHaveLength(1);
    });

    it('returns null for prose, a list, or an object that is not a segment map', () => {
        expect(transcriptSegmentsOf('The programme opens with the floods.')).toBeNull();
        expect(transcriptSegmentsOf(['a'])).toBeNull();
        expect(transcriptSegmentsOf({ summary: 'x', news_story: [] })).toBeNull();
        expect(transcriptSegmentsOf(null)).toBeNull();
    });
});
