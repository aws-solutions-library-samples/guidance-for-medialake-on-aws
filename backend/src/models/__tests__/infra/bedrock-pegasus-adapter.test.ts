/**
 * TwelveLabs Pegasus on Amazon Bedrock — request shape, normalization, errors.
 *
 * The request and response shapes asserted here are the ones live probes against
 * `us.twelvelabs.pegasus-1-5-v1:0` established on 2026-10-09, not only the model
 * card, which differs from the service in several places.
 *
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('@aws-lambda-powertools/logger', () => ({
    Logger: class {
        info = vi.fn();
        warn = vi.fn();
        error = vi.fn();
    },
}));

const {
    _setBedrockPegasusClient,
    _setBedrockPegasusFetch,
    buildBedrockPegasusBody,
    invokeBedrockPegasus,
    normalizeBedrockPegasusResponse,
} = await import('../../infra/bedrock-pegasus-adapter.js');
const { PegasusError } = await import('../../infra/pegasus-adapter.js');

const OWNER = '111122223333';

function model(overrides: Record<string, unknown> = {}) {
    return {
        modelId: 'bedrock/twelvelabs.pegasus-1-5-v1:0',
        type: 'model',
        tenantId: 't',
        providerId: 'bedrock',
        providerModelId: 'twelvelabs.pegasus-1-5-v1:0',
        region: 'us-east-1',
        displayName: 'Pegasus v1.5',
        description: '',
        capabilities: ['chat'],
        inputModalities: ['TEXT', 'VIDEO'],
        outputModalities: ['TEXT'],
        supportsStreaming: true,
        supportsAsyncJobs: false,
        inferenceTypesSupported: ['INFERENCE_PROFILE'],
        geoInferenceProfileId: 'us.twelvelabs.pegasus-1-5-v1:0',
        globalInferenceProfileId: 'global.twelvelabs.pegasus-1-5-v1:0',
        inferenceProfileRegion: 'us-east-1',
        status: 'active',
        tags: [],
        metadata: {},
        deprecation: null,
        createdBy: 'u',
        createdAt: '',
        updatedAt: '',
        version: 1,
        ...overrides,
    } as never;
}

const VIDEO = { name: 'main', url: 's3://m2-dev-derived/tenant/t/proxy.mp4', type: 'video' as const };

const STORY = {
    name: 'news_story',
    prompt: 'One segment per news item.',
    fields: {
        headline: { type: 'string', description: 'Ticker headline.' },
        sentiment: { type: 'string', description: 'Tone.', enum: ['positive', 'negative', 'mixed', 'neutral'] },
        keywords: { type: 'array', description: 'Keywords.', items: { type: 'string' } },
    },
    timeRanges: [],
};
const SPEAKER = {
    name: 'speaker_turn',
    prompt: 'One segment per speaker turn.',
    fields: { speaker: { type: 'string', description: 'Name.' } },
    timeRanges: [],
};

function request(overrides: Record<string, unknown> = {}) {
    return {
        model: model(),
        credentials: {},
        prompt: 'Summarize this clip.',
        mediaSources: [VIDEO],
        ...overrides,
    } as never;
}

const send = vi.fn();

beforeEach(() => {
    send.mockReset();
    _setBedrockPegasusClient({ send } as never);
});

afterEach(() => {
    _setBedrockPegasusClient(null);
    _setBedrockPegasusFetch(null);
});

function jsonBody(value: unknown) {
    return { body: new TextEncoder().encode(JSON.stringify(value)) };
}

/** The request body the adapter sent, decoded. */
function sentBody(): Record<string, unknown> {
    const command = send.mock.calls[0][0] as { input: { body: Uint8Array; modelId: string } };
    return JSON.parse(new TextDecoder().decode(command.input.body)) as Record<string, unknown>;
}

describe('buildBedrockPegasusBody', () => {
    it('builds a general request from an S3 video with the bucket owner Bedrock requires', async () => {
        const { body, maxOutputTokens } = await buildBedrockPegasusBody(
            request({ temperature: 0.2, maxTokens: 128 }),
            OWNER,
        );
        expect(body).toEqual({
            mediaSource: { s3Location: { uri: VIDEO.url, bucketOwner: OWNER } },
            inputPrompt: 'Summarize this clip.',
            temperature: 0.2,
            // Bedrock's floor is 512: a smaller value is raised, not sent and refused.
            maxOutputTokens: 512,
        });
        expect(maxOutputTokens).toBe(512);
    });

    it('sends a JSON schema with the type Bedrock requires', async () => {
        const schema = { type: 'object', properties: { title: { type: 'string' } } };
        const { body } = await buildBedrockPegasusBody(request({ responseSchema: schema }), OWNER);
        // The model card's bare `responseFormat.jsonSchema` is refused by the service
        // ("The responseFormat.type parameter is invalid. Field required").
        expect(body.responseFormat).toEqual({ type: 'json_schema', jsonSchema: schema });
    });

    it('puts reference images in prompt_v2: S3 by location, HTTPS inline', async () => {
        _setBedrockPegasusFetch(
            vi.fn().mockResolvedValue(new Response(new Uint8Array([1, 2, 3]), { status: 200 })) as never,
        );
        const { body } = await buildBedrockPegasusBody(
            request({
                mediaSources: [
                    VIDEO,
                    { name: 'anchor', url: 's3://m2-dev-derived/face.jpg', type: 'image' },
                    { name: 'guest', url: 'https://example.com/portrait.jpg', type: 'image' },
                ],
            }),
            OWNER,
        );
        expect(body.inputPrompt).toBeUndefined();
        expect(body.prompt_v2).toEqual({
            input_text: 'Summarize this clip.',
            media_sources: [
                {
                    name: 'anchor',
                    media_type: 'image',
                    s3Location: { uri: 's3://m2-dev-derived/face.jpg', bucketOwner: OWNER },
                },
                { name: 'guest', media_type: 'image', base64String: 'AQID' },
            ],
        });
    });

    it('builds a time-based-metadata request with top-level definitions and the token ceiling', async () => {
        const { body } = await buildBedrockPegasusBody(
            request({
                prompt: undefined,
                segmentDefinitions: [STORY],
                startTime: 10,
                endTime: 600,
                minSegmentDuration: 5,
            }),
            OWNER,
        );
        expect(body).toMatchObject({
            analysis_mode: 'time_based_metadata',
            maxOutputTokens: 98_304,
            start_time: 10,
            end_time: 600,
            min_segment_duration: 5,
        });
        expect(body.segment_definitions).toEqual([
            {
                id: 'news_story',
                description: 'One segment per news item.',
                fields: [
                    { name: 'headline', type: 'string', description: 'Ticker headline.' },
                    {
                        name: 'sentiment',
                        type: 'string',
                        description: 'Tone.',
                        enum: ['positive', 'negative', 'mixed', 'neutral'],
                    },
                    { name: 'keywords', type: 'array', description: 'Keywords.', items: { type: 'string' } },
                ],
            },
        ]);
        expect(body.inputPrompt).toBeUndefined();
    });

    it('folds one range shared by every definition into the window Bedrock honours', async () => {
        const range = [{ start_time: 30, end_time: 90 }];
        const { body } = await buildBedrockPegasusBody(
            request({
                prompt: undefined,
                segmentDefinitions: [
                    { ...STORY, timeRanges: range },
                    { ...SPEAKER, timeRanges: range },
                ],
            }),
            OWNER,
        );
        expect(body.start_time).toBe(30);
        expect(body.end_time).toBe(90);
        expect(JSON.stringify(body.segment_definitions)).not.toContain('time_ranges');
    });

    it('refuses per-definition ranges Bedrock would silently ignore', async () => {
        await expect(
            buildBedrockPegasusBody(
                request({
                    prompt: undefined,
                    segmentDefinitions: [
                        { ...STORY, timeRanges: [{ start_time: 0, end_time: 60 }] },
                        { ...SPEAKER, timeRanges: [{ start_time: 60, end_time: 120 }] },
                    ],
                }),
                OWNER,
            ),
        ).rejects.toMatchObject({ code: 'PEGASUS_UNSUPPORTED_PARAMETER', statusCode: 422 });
    });

    it('refuses what Bedrock cannot read or does not accept', async () => {
        await expect(
            buildBedrockPegasusBody(
                request({ mediaSources: [{ name: 'main', url: 'https://example.com/v.mp4', type: 'video' }] }),
                OWNER,
            ),
        ).rejects.toMatchObject({ code: 'PEGASUS_MEDIA_SOURCE_UNSUPPORTED' });
        await expect(
            buildBedrockPegasusBody(request({ mediaSources: [], videoId: 'tl-asset' }), OWNER),
        ).rejects.toMatchObject({ code: 'PEGASUS_MEDIA_SOURCE_UNSUPPORTED' });
        await expect(buildBedrockPegasusBody(request(), undefined)).rejects.toMatchObject({
            code: 'PEGASUS_CONFIGURATION',
        });
        await expect(buildBedrockPegasusBody(request({ temperature: 1.5 }), OWNER)).rejects.toMatchObject({
            code: 'PEGASUS_UNSUPPORTED_PARAMETER',
        });
    });
});

describe('normalizeBedrockPegasusResponse', () => {
    it('labels each segment with _definition_id when there were several definitions', () => {
        const { result } = normalizeBedrockPegasusResponse(
            {
                segments: [
                    { start_sec: 0, end_sec: 13, headline: 'Intro', _definition_id: 'news_story' },
                    { start_sec: 14.16, end_sec: 55.68, speaker: 'Anchor', _definition_id: 'speaker_turn' },
                ],
                definition_errors: [],
                input_tokens: 113_872,
                output_tokens: 12_362,
                stopReason: 'stop',
                finish_reason: 'stop',
            },
            { mode: 'segments', definitionNames: ['news_story', 'speaker_turn'], passCount: 2 },
        );
        expect(result.segments).toEqual([
            { startSeconds: 0, endSeconds: 13, definitionName: 'news_story', fields: { headline: 'Intro' } },
            {
                startSeconds: 14.16,
                endSeconds: 55.68,
                definitionName: 'speaker_turn',
                fields: { speaker: 'Anchor' },
            },
        ]);
        expect(result.finishReason).toBe('stop');
        expect(result.usage.completionTokens).toBe(12_362);
    });

    it('labels every segment with the sole definition when there was one (no _definition_id)', () => {
        const { result } = normalizeBedrockPegasusResponse(
            { segments: [{ start_sec: 14, end_sec: 57, speaker: 'Anchor' }], stopReason: 'stop' },
            { mode: 'segments', definitionNames: ['speaker_turn'], passCount: 1 },
        );
        expect(result.segments[0].definitionName).toBe('speaker_turn');
    });

    it('reports unmeasured token counts as unmeasured', () => {
        const normalized = normalizeBedrockPegasusResponse(
            { message: 'hi', stopReason: 'stop' },
            { mode: 'general', definitionNames: [], passCount: 1 },
        );
        expect(normalized.result.text).toBe('hi');
        expect(normalized.inputTokensMeasured).toBe(false);
        expect(normalized.outputTokensMeasured).toBe(false);
    });
});

describe('invokeBedrockPegasus', () => {
    const deadline = () => Date.now() + 60_000;

    it('invokes the discovered inference profile and returns the answer', async () => {
        send.mockResolvedValue(
            jsonBody({ message: 'A market update.', stopReason: 'stop', input_tokens: 420, output_tokens: 111 }),
        );
        const result = await invokeBedrockPegasus({
            request: request(),
            bucketOwner: OWNER,
            deadlineAt: deadline(),
            stream: false,
        });
        const command = send.mock.calls[0][0] as { input: { modelId: string } };
        expect(command.input.modelId).toBe('us.twelvelabs.pegasus-1-5-v1:0');
        expect(sentBody().inputPrompt).toBe('Summarize this clip.');
        expect(result).toMatchObject({
            text: 'A market update.',
            finishReason: 'stop',
            invokedModelId: 'us.twelvelabs.pegasus-1-5-v1:0',
            inferenceRoute: 'geo',
            outputTokensMeasured: true,
        });
    });

    it('reassembles a streamed segmentation answer from its keep-alive and final chunks', async () => {
        const encode = (value: unknown) => ({ chunk: { bytes: new TextEncoder().encode(JSON.stringify(value)) } });
        async function* stream() {
            yield encode({ message: '', stopReason: '' });
            yield encode({ message: '', stopReason: '' });
            yield encode({
                message: '',
                stopReason: 'stop',
                segments: [
                    { start_sec: 0, end_sec: 23, headline: 'Intro', _definition_id: 'news_story' },
                    { start_sec: 5, end_sec: 9, speaker: 'Anchor', _definition_id: 'speaker_turn' },
                ],
                definition_errors: [],
                finish_reason: 'stop',
                output_tokens: 37_275,
                'amazon-bedrock-invocationMetrics': { outputTokenCount: 37_275 },
            });
        }
        send.mockResolvedValue({ body: stream() });

        const result = await invokeBedrockPegasus({
            request: request({ prompt: undefined, segmentDefinitions: [STORY, SPEAKER] }),
            bucketOwner: OWNER,
            deadlineAt: deadline(),
            stream: true,
        });
        expect(result.segments.map((s) => s.definitionName)).toEqual(['news_story', 'speaker_turn']);
        expect(result.finishReason).toBe('stop');
        expect(result.passCount).toBe(2);
        expect(result.usage.completionTokens).toBe(37_275);
    });

    it('fails a call whose definitions were cut off rather than returning empty lanes', async () => {
        // Verified live: maxOutputTokens 512 on a 24-minute programme answered
        // `stopReason: "stop"` with NO segments and the reason only here.
        send.mockResolvedValue(
            jsonBody({
                segments: [],
                definition_errors: [
                    {
                        definition_id: 'speaker_turn',
                        chunk_start: 0,
                        chunk_end: 1432.56,
                        error: 'JSON parse failed: Unterminated string starting at: line 1 column 3783',
                    },
                ],
                stopReason: 'stop',
                finish_reason: 'stop',
            }),
        );
        const call = invokeBedrockPegasus({
            request: request({ prompt: undefined, segmentDefinitions: [SPEAKER], maxTokens: 512 }),
            bucketOwner: OWNER,
            deadlineAt: deadline(),
            stream: false,
        });
        await expect(call).rejects.toBeInstanceOf(PegasusError);
        await expect(call).rejects.toMatchObject({ code: 'PEGASUS_DEFINITION_FAILED', retryable: false });
        await expect(call).rejects.toThrow(/speaker_turn.*cut off.*maxTokens/s);
    });

    it.each([
        [
            'ValidationException',
            'Provided S3Location is in a different region then the inference profile!',
            'PEGASUS_MEDIA_REGION_MISMATCH',
            422,
            false,
        ],
        [
            'ValidationException',
            'Your S3 input size for resource probe/x.mp4 has exceeded the quota 2147483648 bytes.',
            'PEGASUS_MEDIA_TOO_LARGE',
            422,
            false,
        ],
        [
            'ValidationException',
            'Unprocessable video, please check the video codec or duration',
            'PEGASUS_MEDIA_UNPROCESSABLE',
            422,
            false,
        ],
        [
            'ValidationException',
            'Invocation of model ID twelvelabs.pegasus-1-5-v1:0 with on-demand throughput isn’t supported.',
            'INFERENCE_PROFILE_UNAVAILABLE',
            422,
            false,
        ],
        ['ThrottlingException', 'Too many requests', 'PEGASUS_RATE_LIMITED', 429, true],
        ['ServiceUnavailableException', 'Unavailable', 'PEGASUS_UNAVAILABLE', 503, true],
        ['InternalServerException', 'boom', 'PEGASUS_PROVIDER_ERROR', 502, false],
        ['AccessDeniedException', 'denied', 'PEGASUS_ACCESS_DENIED', 403, false],
    ])('maps %s (%s) to %s', async (name, message, code, statusCode, retryable) => {
        send.mockRejectedValue(Object.assign(new Error(message), { name }));
        await expect(
            invokeBedrockPegasus({ request: request(), bucketOwner: OWNER, deadlineAt: deadline(), stream: false }),
        ).rejects.toMatchObject({ code, statusCode, retryable });
    });

    it('abandons the call at the deadline with a typed timeout', async () => {
        send.mockImplementation(
            (_command: unknown, options: { abortSignal: AbortSignal }) =>
                new Promise((_resolve, reject) => {
                    options.abortSignal.addEventListener('abort', () =>
                        reject(Object.assign(new Error('aborted'), { name: 'AbortError' })),
                    );
                }),
        );
        await expect(
            invokeBedrockPegasus({
                request: request(),
                bucketOwner: OWNER,
                deadlineAt: Date.now() + 5_050,
                stream: false,
            }),
        ).rejects.toMatchObject({ code: 'PEGASUS_TIMEOUT', statusCode: 504, retryable: false });
    }, 10_000);

    it('refuses an over-length video before anything is billed', async () => {
        await expect(
            invokeBedrockPegasus({
                request: request(),
                bucketOwner: OWNER,
                deadlineAt: deadline(),
                stream: false,
                mediaDurationSec: 3 * 3600,
            }),
        ).rejects.toMatchObject({ code: 'PEGASUS_MEDIA_TOO_LONG' });
        expect(send).not.toHaveBeenCalled();
    });

    it('accepts an over-length video when the window is within two hours', async () => {
        send.mockResolvedValue(jsonBody({ message: 'ok', stopReason: 'stop' }));
        await invokeBedrockPegasus({
            request: request({ startTime: 3600, endTime: 7200 }),
            bucketOwner: OWNER,
            deadlineAt: deadline(),
            stream: false,
            mediaDurationSec: 3 * 3600,
        });
        expect(sentBody()).toMatchObject({ start_time: 3600, end_time: 7200 });
    });
});
