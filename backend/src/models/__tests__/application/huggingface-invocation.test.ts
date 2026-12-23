/**
 * Hugging Face wiring, errors and invoke-time checks.
 */
import { describe, expect, it, vi } from 'vitest';
import type { Provider, ProviderModel } from '../../domain/models.js';
import {
    huggingFaceCall,
    HuggingFaceMediaError,
    toHuggingFaceMediaError,
    type HuggingFaceCall,
} from '../../application/huggingface-invocation.js';
import { HuggingFaceRouterError } from '../../infra/huggingface-transport.js';
import { toErrorOutcome } from '../../application/error-outcome.js';
import {
    fromQueuedHandle,
    huggingFaceQueuedAdapter,
    toMediaResult,
    toQueuedHandle,
} from '../../workers/async-job-worker/huggingface-queued-adapter.js';
import {
    huggingFaceTranscribeTask,
    transcriptionSubmitArgs,
} from '../../workers/async-job-worker/processors/huggingface-transcribe.js';
import { effectiveInvocationType } from '../../application/enqueue-job.js';
import { artifactHostsFor } from '../../infra/provider-artifact-hosts.js';
import { withSpeechCharacters } from '../../workers/async-job-worker/media-generator.js';

vi.mock('../../infra/catalog-repository.js', () => ({ getProvider: vi.fn(), getProviderModel: vi.fn() }));
vi.mock('../../infra/integration-client.js', () => ({ resolveProviderCredentials: vi.fn() }));

const TOKEN = 'hf_' + 'Qr45St67Uv'.repeat(3) + 'xyz';

const spec = {
    repo: 'black-forest-labs/FLUX.1-schnell',
    downstream: 'fal-ai',
    mappedId: 'fal-ai/flux/schnell',
    task: 'text-to-image' as const,
    trust: 'reviewed' as const,
    license: 'Apache-2.0',
};

function provider(huggingface: NonNullable<Provider['config']['huggingface']>, over: Partial<Provider> = {}): Provider {
    return {
        providerId: 'huggingface',
        tenantId: 't1',
        displayName: 'HF',
        type: 'huggingface',
        status: 'active',
        credentialRef: 'integration/hf',
        config: { autoSyncModels: true, huggingface },
        healthBand: 'unknown',
        lastHealthCheck: null,
        lastSyncedAt: null,
        modelCount: 0,
        autoPopulated: false,
        createdBy: 'a',
        createdAt: '',
        updatedAt: '',
        version: 1,
        ...over,
    };
}

const allowFal = { allowedDownstream: ['fal-ai'], allowedModels: [], billingMode: 'personal' as const };

function deps(p: Provider | null, token: string | undefined = TOKEN, row?: Partial<ProviderModel>) {
    return {
        loadProvider: vi.fn(async () => p),
        loadRow: vi.fn(async () => (row ? ({ status: 'active', huggingface: spec, ...row } as ProviderModel) : null)),
        resolveToken: vi.fn(async () => token),
    };
}

describe('invoke-time checks', () => {
    const model = { tenantId: 't1', providerModelId: `${spec.repo}:fal-ai`, huggingface: spec };

    it('passes an allowed downstream and model, and resolves the per-downstream artifact hosts', async () => {
        const call = await huggingFaceCall(model, deps(provider(allowFal)));
        expect(call.creds).toEqual({ token: TOKEN, billingMode: 'personal' });
        expect(call.artifactHosts).toEqual(artifactHostsFor('huggingface:fal-ai'));
    });

    it('refuses the next call once the downstream leaves the allowlist', async () => {
        await expect(
            huggingFaceCall(model, deps(provider({ ...allowFal, allowedDownstream: ['deepinfra'] }))),
        ).rejects.toMatchObject({ hfCode: 'PROVIDER_NOT_ALLOWED' });
    });

    it('refuses an admin-added model once it leaves allowedModels', async () => {
        const custom = { ...model, huggingface: { ...spec, repo: 'acme/model' } };
        await expect(huggingFaceCall(custom, deps(provider(allowFal)))).rejects.toMatchObject({
            hfCode: 'PROVIDER_NOT_ALLOWED',
        });
        await expect(
            huggingFaceCall(custom, deps(provider({ ...allowFal, allowedModels: ['acme/model'] }))),
        ).resolves.toBeDefined();
    });

    it('refuses a downstream whose posture acceptance was withdrawn', async () => {
        const rep = { ...model, huggingface: { ...spec, downstream: 'replicate' } };
        const allowed = { ...allowFal, allowedDownstream: ['replicate'] };
        await expect(huggingFaceCall(rep, deps(provider(allowed)))).rejects.toMatchObject({
            hfCode: 'PROVIDER_NOT_ALLOWED',
        });
        const accepted = {
            ...allowed,
            postureAcceptances: { replicate: { acceptedBy: 'a', acceptedAt: '', trainsOnInput: 'unknown' as const } },
        };
        await expect(huggingFaceCall(rep, deps(provider(accepted)))).resolves.toBeDefined();
    });

    it('fails closed with no provider, an inactive one, or no token', async () => {
        await expect(huggingFaceCall(model, deps(null))).rejects.toMatchObject({ hfCode: 'PROVIDER_NOT_ALLOWED' });
        await expect(
            huggingFaceCall(model, deps(provider(allowFal, { status: 'inactive' }))),
        ).rejects.toMatchObject({ hfCode: 'PROVIDER_NOT_ALLOWED' });
        await expect(huggingFaceCall(model, deps(provider(allowFal), 'sk-wrong'))).rejects.toMatchObject({
            hfCode: 'PROVIDER_AUTH_FAILED',
        });
    });

    it('reads the pinned pair from the catalog row when a job carries only the id, and refuses a removed row', async () => {
        const bare = { tenantId: 't1', providerModelId: `${spec.repo}:fal-ai` };
        await expect(huggingFaceCall(bare, deps(provider(allowFal), TOKEN, {}))).resolves.toMatchObject({ spec });
        await expect(
            huggingFaceCall(bare, deps(provider(allowFal), TOKEN, { status: 'removed' })),
        ).rejects.toMatchObject({ hfCode: 'PROVIDER_NOT_ALLOWED' });
    });

    it('sends the billing organization in organization mode', async () => {
        const call = await huggingFaceCall(
            model,
            deps(provider({ ...allowFal, billingMode: 'organization', billTo: 'acme' })),
        );
        expect(call.creds).toMatchObject({ billingMode: 'organization', billTo: 'acme' });
    });
});

describe('error mapping', () => {
    const cases: Array<[HuggingFaceRouterError, string, number, boolean]> = [
        [new HuggingFaceRouterError('x', 401, 'bad'), 'PROVIDER_AUTH_FAILED', 502, false],
        [new HuggingFaceRouterError('x', 403, 'forbidden'), 'PROVIDER_AUTH_FAILED', 502, false],
        [new HuggingFaceRouterError('x', 402, 'credits'), 'PROVIDER_BILLING_REQUIRED', 502, false],
        [new HuggingFaceRouterError('x', 404, 'not served'), 'PROVIDER_REJECTED_REQUEST', 502, false],
        [new HuggingFaceRouterError('x', 422, 'bad input'), 'PROVIDER_REJECTED_REQUEST', 502, false],
        [new HuggingFaceRouterError('x', 429, 'slow down'), 'PROVIDER_RATE_LIMITED', 503, true],
        [new HuggingFaceRouterError('x', 503, 'down'), 'PROVIDER_UNAVAILABLE', 503, true],
        [new HuggingFaceRouterError('x', null, 'socket'), 'PROVIDER_UNAVAILABLE', 503, true],
        [new HuggingFaceRouterError('x', null, 'no handle', true), 'PROVIDER_INCOMPLETE_RESPONSE', 502, false],
        [new HuggingFaceRouterError('x', 422, 'nsfw', true), 'GENERATION_FAILED', 502, false],
    ];
    it.each(cases)('%s maps to %s', (error, code, httpStatus, retryable) => {
        const outcome = toErrorOutcome(toHuggingFaceMediaError(error));
        expect(outcome).toMatchObject({ code, httpStatus, retryable });
    });

    it('maps an invoke-time refusal to MODEL_NOT_ALLOWED (403)', () => {
        const outcome = toErrorOutcome(new HuggingFaceMediaError('no', 'PROVIDER_NOT_ALLOWED'));
        expect(outcome).toMatchObject({ code: 'MODEL_NOT_ALLOWED', httpStatus: 403, retryable: false });
    });

    it('strips presigned query strings that a downstream echoes back', () => {
        const url =
            'https://b.s3.amazonaws.com/a.wav?AWSAccessKeyId=ASIAEXAMPLE&Signature=abc%2B&x-amz-security-token=FwoGZXIvYXdzEJr';
        const outcome = toErrorOutcome(
            toHuggingFaceMediaError(new HuggingFaceRouterError('x', 422, `Failed to download file from ${url}`)),
        );
        expect(outcome.message).toContain('https://b.s3.amazonaws.com/a.wav?[REDACTED]');
        expect(outcome.message).not.toMatch(/ASIAEXAMPLE|Signature|security-token/);
    });

    it('keeps the token out of the outcome message', () => {
        const outcome = toErrorOutcome(
            toHuggingFaceMediaError(new HuggingFaceRouterError(`bad ${TOKEN}`, 401, `bad ${TOKEN}`)),
        );
        expect(outcome.message).not.toContain(TOKEN);
    });
});

describe('queued media adapter', () => {
    const call: HuggingFaceCall = {
        spec,
        creds: { token: TOKEN, billingMode: 'personal' },
        artifactHosts: artifactHostsFor('huggingface:fal-ai'),
    };

    it('round-trips a router handle through the stored queued handle', () => {
        const handle = { kind: 'fal-queue' as const, requestId: 'r', statusUrl: 'https://router.huggingface.co/s', resultUrl: 'https://router.huggingface.co/r' };
        expect(fromQueuedHandle(toQueuedHandle(handle))).toEqual(handle);
        const rep = { kind: 'replicate' as const, requestId: 'p', statusUrl: null, resultUrl: 'https://router.huggingface.co/replicate/v1/predictions/p' };
        expect(fromQueuedHandle(toQueuedHandle(rep))).toEqual(rep);
    });

    it('returns fal outputs with the downstream artifact hosts, and inline bytes as a data URI', () => {
        const fal = toMediaResult(call, 'image', {
            kind: 'json',
            status: 200,
            requestId: null,
            body: { images: [{ url: 'https://v3b.fal.media/files/x.jpg', content_type: 'image/jpeg' }] },
        });
        expect(fal.items[0].url).toBe('https://v3b.fal.media/files/x.jpg');
        expect(fal.extraArtifactHosts).toEqual(['.fal.media']);
        const bytes = toMediaResult({ ...call, spec: { ...spec, downstream: 'hf-inference' } }, 'image', {
            kind: 'bytes',
            status: 200,
            requestId: null,
            bytes: new Uint8Array([1, 2]),
            contentType: 'image/jpeg',
        });
        expect(bytes.items[0].url).toBe('data:image/jpeg;base64,AQI=');
    });

    it('treats a finished answer with no output as incomplete, never resubmitted', () => {
        expect(() =>
            toMediaResult({ ...call, spec: { ...spec, downstream: 'wavespeed' } }, 'image', {
                kind: 'json',
                status: 200,
                requestId: null,
                body: { data: { status: 'completed', outputs: [] } },
            }),
        ).toThrow(expect.objectContaining({ hfCode: 'PROVIDER_INCOMPLETE_RESPONSE' }));
    });

    it('re-runs the invoke-time checks on every poll', async () => {
        const getCall = vi
            .fn()
            .mockResolvedValueOnce(call)
            .mockRejectedValueOnce(new HuggingFaceMediaError('removed', 'PROVIDER_NOT_ALLOWED'));
        const fetchImpl = vi.fn().mockResolvedValue(
            new Response(
                JSON.stringify({
                    request_id: 'r1',
                    response_url: 'https://queue.fal.run/fal-ai/flux/requests/r1',
                    status: 'IN_QUEUE',
                }),
                { status: 200, headers: { 'content-type': 'application/json' } },
            ),
        );
        const adapter = huggingFaceQueuedAdapter(
            { tenantId: 't1', providerModelId: 'x', huggingface: spec } as never,
            'image',
            async () => ({ kind: 'image', prompt: 'a cat' }),
            { call: getCall, fetchImpl: fetchImpl as unknown as typeof fetch },
        );
        const started = await adapter.start({ webhookUrl: null, idempotencyKey: 'k' });
        expect(started.state).toBe('queued');
        // The fal body comes from buildFalMediaBody, so the prompt survives.
        expect(JSON.parse(fetchImpl.mock.calls[0][1].body)).toMatchObject({ prompt: 'a cat' });
        if (started.state !== 'queued') throw new Error('unreachable');
        await expect(adapter.check(started.handle)).rejects.toMatchObject({ hfCode: 'PROVIDER_NOT_ALLOWED' });
        expect(fetchImpl).toHaveBeenCalledTimes(1);
    });
});

describe('speech-to-text', () => {
    const asr = { ...spec, repo: 'openai/whisper-large-v3', task: 'automatic-speech-recognition' as const };
    const call = (downstream: string): HuggingFaceCall => ({
        spec: { ...asr, downstream, mappedId: downstream === 'fal-ai' ? 'fal-ai/whisper' : 'openai/whisper-large-v3' },
        creds: { token: TOKEN, billingMode: 'personal' },
        artifactHosts: [],
    });
    const request = { input: { audioUrl: 'https://bucket.s3.amazonaws.com/a.wav?X-Amz-Signature=x', language: 'en', diarize: true } };

    it('sends fal the audio URL, never the bytes', async () => {
        const download = vi.fn();
        const out = await transcriptionSubmitArgs(call('fal-ai'), request, download as never);
        expect(out.body).toMatchObject({ audio_url: request.input.audioUrl, task: 'transcribe', language: 'en', diarize: true });
        expect(download).not.toHaveBeenCalled();
    });

    it('refuses diarization on a downstream that does not diarize', async () => {
        await expect(transcriptionSubmitArgs(call('deepinfra'), request, vi.fn() as never)).rejects.toThrow(
            /does not diarize/,
        );
    });

    it('reads the bytes inline for DeepInfra (as a Blob) and hf-inference (raw)', async () => {
        const download = vi.fn(async (_url?: string, _options?: unknown) => ({
            bytes: Buffer.from([1, 2, 3]),
            contentType: 'audio/wav',
        }));
        const plain = { input: { ...request.input, diarize: false } };
        const deep = await transcriptionSubmitArgs(call('deepinfra'), plain, download as never);
        expect(deep.args.data).toBeInstanceOf(Blob);
        const hf = await transcriptionSubmitArgs(call('hf-inference'), plain, download as never);
        expect(hf.args.data).toBeInstanceOf(Uint8Array);
        expect(download.mock.calls[0][1]).toMatchObject({ maxBytes: 40 * 1024 * 1024 });
    });

    it('reports an unreadable audio URL as an input error without its query string', async () => {
        const fail = vi.fn(async () => {
            throw new Error('bucket.s3.amazonaws.com answered 403');
        });
        const err = (await transcriptionSubmitArgs(
            call('deepinfra'),
            { input: { audioUrl: 'https://bucket.s3.amazonaws.com/a.wav?X-Amz-Signature=secret' } },
            fail as never,
        ).catch((e: unknown) => e as { message: string; statusCode?: number })) as {
            message: string;
            statusCode?: number;
        };
        expect(err.message).toMatch(/could not be read from bucket\.s3\.amazonaws\.com/);
        expect(err.message).not.toContain('secret');
        expect(toErrorOutcome(err)).toMatchObject({ httpStatus: 422 });
    });

    it('refuses a non-https audio URL and a non-audio answer', async () => {
        await expect(
            transcriptionSubmitArgs(call('fal-ai'), { input: { audioUrl: 's3://b/k' } }),
        ).rejects.toThrow(/https URL/);
        const html = vi.fn(async () => ({ bytes: Buffer.from('x'), contentType: 'text/html' }));
        await expect(
            transcriptionSubmitArgs(call('deepinfra'), { input: { ...request.input, diarize: false } }, html as never),
        ).rejects.toThrow(/not audio/);
    });

    it('normalizes a synchronous DeepInfra answer with segments into the transcript shape', async () => {
        const fetchImpl = vi.fn().mockResolvedValue(
            new Response(JSON.stringify({ text: 'hello world', segments: [{ start: 0, end: 1.5, text: 'hello world' }] }), {
                status: 200,
                headers: { 'content-type': 'application/json' },
            }),
        );
        const task = huggingFaceTranscribeTask(
            { tenantId: 't1', providerModelId: 'x', requestPayload: { input: { ...request.input, diarize: false } } } as never,
            {
                call: async () => call('deepinfra'),
                fetchImpl: fetchImpl as unknown as typeof fetch,
                download: (async () => ({ bytes: Buffer.from([1]), contentType: 'audio/wav' })) as never,
            },
        );
        const started = await task.start(0, { webhookUrl: null, idempotencyKey: 'k' });
        expect(started.state).toBe('done');
        if (started.state !== 'done') throw new Error('unreachable');
        expect(started.result.text).toBe('hello world');
        expect(started.result.segments.length).toBe(1);
        // verbose_json is requested so DeepInfra returns timings and a duration.
        const form = fetchImpl.mock.calls[0][1].body as FormData;
        expect(form.get('response_format')).toBe('verbose_json');
        expect(fetchImpl.mock.calls[0][0]).toBe('https://router.huggingface.co/deepinfra/v1/openai/audio/transcriptions');
    });

    it('records audio seconds from the reply, else from the WAV header', async () => {
        // A 1-second 16 kHz mono 16-bit WAV.
        const pcm = 16000 * 2;
        const wav = Buffer.alloc(44 + pcm);
        wav.write('RIFF', 0); wav.writeUInt32LE(36 + pcm, 4); wav.write('WAVE', 8);
        wav.write('fmt ', 12); wav.writeUInt32LE(16, 16); wav.writeUInt16LE(1, 20); wav.writeUInt16LE(1, 22);
        wav.writeUInt32LE(16000, 24); wav.writeUInt32LE(32000, 28); wav.writeUInt16LE(2, 32); wav.writeUInt16LE(16, 34);
        wav.write('data', 36); wav.writeUInt32LE(pcm, 40);
        const run = async (reply: Record<string, unknown>) => {
            const task = huggingFaceTranscribeTask(
                { tenantId: 't1', providerModelId: 'x', requestPayload: { input: { audioUrl: 'https://h/a.wav' } } } as never,
                {
                    call: async () => call('deepinfra'),
                    fetchImpl: (async () =>
                        new Response(JSON.stringify(reply), { status: 200, headers: { 'content-type': 'application/json' } })) as never,
                    download: (async () => ({ bytes: wav, contentType: 'audio/wav' })) as never,
                },
            );
            const out = await task.start(0, { webhookUrl: null, idempotencyKey: 'k' });
            if (out.state !== 'done') throw new Error('unreachable');
            return out.result.durationSeconds;
        };
        expect(await run({ text: 'hi', duration: 61.5 })).toBe(61.5);
        expect(await run({ text: 'hi' })).toBeCloseTo(1, 3);
    });

    it('routes an HF audio-transcribe job to the transcription processor', () => {
        expect(effectiveInvocationType('chat', 'audio-transcribe', 'huggingface')).toBe('audio_transcription');
    });
});

describe('the token never leaves the router call', () => {
    it('is absent from logs, stored handles and job results across a full queued run', async () => {
        const written: string[] = [];
        const outSpy = vi.spyOn(process.stdout, 'write').mockImplementation((chunk: unknown) => {
            written.push(String(chunk));
            return true;
        });
        const errSpy = vi.spyOn(process.stderr, 'write').mockImplementation((chunk: unknown) => {
            written.push(String(chunk));
            return true;
        });
        const logSpies = (['log', 'info', 'warn', 'error', 'debug'] as const).map((m) =>
            vi.spyOn(console, m).mockImplementation((...args: unknown[]) => {
                written.push(args.map(String).join(' '));
            }),
        );
        try {
            const responses = [
                { request_id: 'r1', response_url: 'https://queue.fal.run/fal-ai/flux/requests/r1', status: 'IN_QUEUE' },
                { status: 'COMPLETED' },
                { images: [{ url: 'https://v3b.fal.media/files/out.jpg', content_type: 'image/jpeg' }] },
            ];
            const fetchImpl = vi.fn(async () => {
                const body = responses.shift();
                return new Response(JSON.stringify(body), { status: 200, headers: { 'content-type': 'application/json' } });
            });
            const call: HuggingFaceCall = {
                spec,
                creds: { token: TOKEN, billingMode: 'organization', billTo: 'acme' },
                artifactHosts: artifactHostsFor('huggingface:fal-ai'),
            };
            const adapter = huggingFaceQueuedAdapter(
                { tenantId: 't1', providerModelId: 'x', huggingface: spec } as never,
                'image',
                async () => ({ kind: 'image', prompt: 'a cat' }),
                { call: async () => call, fetchImpl: fetchImpl as unknown as typeof fetch },
            );
            const started = await adapter.start({ webhookUrl: null, idempotencyKey: 'k' });
            if (started.state !== 'queued') throw new Error('expected queued');
            const done = await adapter.check(started.handle);
            const record = JSON.stringify({ handle: started.handle, done });
            expect(record).not.toContain(TOKEN);
            expect(record).not.toContain('acme'); // no billing header value in records
            expect(written.join('\n')).not.toContain(TOKEN);
            // The token went only in the Authorization header to the router.
            for (const [url, init] of fetchImpl.mock.calls as unknown as Array<[string, RequestInit]>) {
                expect(new URL(url).hostname).toBe('router.huggingface.co');
                expect(new Headers(init.headers).get('authorization')).toBe(`Bearer ${TOKEN}`);
            }
        } finally {
            outSpy.mockRestore();
            errSpy.mockRestore();
            logSpies.forEach((s) => s.mockRestore());
        }
    });
});

describe('usage units', () => {
    const done = (usage: Record<string, number>) =>
        ({ outcome: 'done', generated: { result: {}, mediaOutputs: [], usage, latencyMs: 1 } }) as never;
    it('records the characters of a text-to-speech prompt and keeps the seconds', () => {
        const out = withSpeechCharacters(done({ outputs: 1, audioSeconds: 2 }), 'audio', { prompt: 'héllo' });
        expect((out as { generated: { usage: unknown } }).generated.usage).toEqual({
            outputs: 1,
            audioSeconds: 2,
            characters: 5,
        });
    });
    it('leaves video and pending steps alone', () => {
        const video = done({ outputs: 1, videoSeconds: 5 });
        expect(withSpeechCharacters(video, 'video', { prompt: 'x' })).toBe(video);
        const pending = { outcome: 'pending', providerInvocations: [], requeueDelaySeconds: 5 } as never;
        expect(withSpeechCharacters(pending, 'audio', { prompt: 'x' })).toBe(pending);
    });
});
