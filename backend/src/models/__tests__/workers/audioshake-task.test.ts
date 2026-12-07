/**
 * AudioShake separation as a resumable job (`audioshake-task.ts`), driven pickup by
 * pickup against in-memory fakes (`audioshake-fakes.ts`) injected through the
 * modules' own seams: the AudioShake API (`_setAudioShakeFetchFn`), its output CDN
 * (`_setStreamCopyFetchFn`), one S3 behind the wav, upload and task seams, and the
 * pickup clock. No network and no AWS.
 *
 * What is pinned is what a regression would cost. A second submit is a second
 * charge. A guard that runs late spends credits on a job that cannot succeed. A
 * manifest off its contract strands `separation-collect` 1.1.0 and `stem-register`
 * 1.1.0. A URL in a log line or a stored error is a live credential for tenant media.
 *
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { ProviderInvocationHandle } from '../../infra/invocation-repository.js';
import type { HydratedJobPayload } from '../../infra/sqs-client.js';

const { logged, resolveKeyedProviderCredentials, getProviderModel, mintJobCallback } = vi.hoisted(() => ({
    logged: [] as { level: string; args: unknown[] }[],
    resolveKeyedProviderCredentials: vi.fn(),
    getProviderModel: vi.fn(),
    mintJobCallback: vi.fn(),
}));

vi.mock('@aws-lambda-powertools/logger', () => ({
    Logger: class {
        debug = (...args: unknown[]) => logged.push({ level: 'debug', args });
        info = (...args: unknown[]) => logged.push({ level: 'info', args });
        warn = (...args: unknown[]) => logged.push({ level: 'warn', args });
        error = (...args: unknown[]) => logged.push({ level: 'error', args });
    },
}));
vi.mock('../../application/provider-credentials.js', () => ({
    resolveKeyedProviderCredentials: (...args: unknown[]) => resolveKeyedProviderCredentials(...args),
}));
vi.mock('../../infra/catalog-repository.js', async (importOriginal) => ({
    ...(await importOriginal<typeof import('../../infra/catalog-repository.js')>()),
    getProviderModel: (...args: unknown[]) => getProviderModel(...args),
}));
vi.mock('../../infra/webhook-callbacks.js', async (importOriginal) => ({
    ...(await importOriginal<typeof import('../../infra/webhook-callbacks.js')>()),
    mintJobCallback: (...args: unknown[]) => mintJobCallback(...args),
}));

import { AUDIOSHAKE_MAX_POLL_ATTEMPTS, AUDIOSHAKE_REQUEUE_DELAY_SECONDS } from '../../domain/job-deadlines.js';
import {
    AudioShakeApiError,
    _resetAudioShakeFetchFn,
    _resetAudioShakePresignFn,
    _setAudioShakeFetchFn,
    _setAudioShakePresignFn,
} from '../../infra/audioshake-client.js';
import { _resetStreamCopyFetchFn } from '../../infra/s3-stream-copy.js';
import { StreamTransferError, _resetStreamUploadS3Client } from '../../infra/s3-stream-upload.js';
import { WavFormatError, _resetWavS3Client } from '../../infra/wav-pcm.js';
import { processAudioAnalysis } from '../../workers/async-job-worker/audio-processor.js';
import {
    AUDIOSHAKE_TAIL_RESERVE_MS,
    _resetAudioShakeTaskClock,
    _resetAudioShakeTaskS3Client,
    _setAudioShakeTaskClock,
    processAudioShakeSeparation,
} from '../../workers/async-job-worker/audioshake-task.js';
import {
    FakeAudioShake,
    FakeCdn,
    FakeS3,
    NOT_A_WAV,
    bytes,
    fakePresign,
    json,
    pcmWav,
    rejection,
    sha256,
} from './audioshake-fakes.js';

// ── Constants ─────────────────────────────────────────────────────────

const KEY = 'as-live-key-0123456789';
const CALLBACK = 'https://api.example.test/v1/webhooks/callbacks/cb-CALLBACKSECRET';
const AUDIO = 's3://derived/t-1/master.wav';
const IO = 'audio-models/audioshake/';
const RESULTS = `${IO}async-output/results/t-1/job-1/`;
const FULL_BUDGET_MS = 14 * 60 * 1000;
/** Every value that must never reach a log line, a stored error or the manifest. */
const SECRETS = ['PRESIGNSECRET', 'CALLBACKSECRET', 'SIGSECRET', 'LEAKTOKEN', KEY, 'https://'];

// ── Harness ───────────────────────────────────────────────────────────

let s3: FakeS3;
let cdn: FakeCdn;
let api: FakeAudioShake;
let now: number;
const persisted: ProviderInvocationHandle[][] = [];
const persistHandles = vi.fn(async (handles: ProviderInvocationHandle[]) => {
    persisted.push(structuredClone(handles));
});

/** A queued separation, stored as enqueue stores it: `{ request, caller }`. */
function job(input: Record<string, unknown>, providerModelId = 'vocals'): HydratedJobPayload {
    return {
        jobId: 'job-1',
        tenantId: 't-1',
        userId: 'u-1',
        logicalModelId: `audioshake/${providerModelId}`,
        aliasId: null,
        routeIndex: null,
        provider: 'audioshake',
        providerModelId,
        region: '',
        invocationType: 'audio_separation',
        requestPayload: {
            request: { model: { providerId: 'audioshake', providerModelId }, mode: 'audio-separate', input },
            caller: {},
        },
    };
}

const step = (remainingMs = FULL_BUDGET_MS) => ({ remainingMs, persistHandles });

type Outcome = Awaited<ReturnType<typeof processAudioShakeSeparation>>;

function expectPending(outcome: Outcome) {
    if (outcome.outcome !== 'pending') throw new Error('expected a pending outcome');
    return outcome;
}

function expectDone(outcome: Outcome) {
    if (outcome.outcome !== 'done') throw new Error('expected a done outcome');
    return outcome;
}

const submittedHandle = (index: number, taskId: string): ProviderInvocationHandle => ({
    itemIndex: index,
    itemId: `audioshake-r${index}`,
    invocationArn: taskId,
    outputS3Uri: '',
    status: 'InProgress',
});

/** Run the first pickup and return the handles it left on the job. */
async function submitted(input: Record<string, unknown>, providerModelId?: string): Promise<ProviderInvocationHandle[]> {
    return expectPending(await processAudioShakeSeparation(job(input, providerModelId), [], 0, step()))
        .providerInvocations;
}

const manifest = () => JSON.parse(s3.text(`pipe/${RESULTS}manifest.json`));

const loggedMessages = (level: string) => logged.filter((entry) => entry.level === level).map((entry) => entry.args[0]);

beforeEach(() => {
    logged.length = 0;
    persisted.length = 0;
    vi.clearAllMocks();
    resolveKeyedProviderCredentials.mockResolvedValue({ apiKey: KEY });
    getProviderModel.mockResolvedValue({ audioAnalysis: { modelVersion: 'unversioned', mode: 'audio-separate' } });
    mintJobCallback.mockResolvedValue(CALLBACK);
    process.env.AUDIOSHAKE_IO_PREFIX = 's3://pipe/audio-models/audioshake/';
    delete process.env.AUDIOSHAKE_ARTIFACT_HOSTS;

    s3 = new FakeS3();
    s3.install();
    s3.objects.set('derived/t-1/master.wav', { body: pcmWav(10) });
    cdn = new FakeCdn();
    cdn.install();
    api = new FakeAudioShake(cdn);
    api.install();
    _setAudioShakePresignFn(fakePresign);
    now = 1_760_000_000_000;
    _setAudioShakeTaskClock(() => now);
});

afterEach(() => {
    _resetAudioShakeFetchFn();
    _resetAudioShakePresignFn();
    _resetStreamCopyFetchFn();
    _resetStreamUploadS3Client();
    _resetWavS3Client();
    _resetAudioShakeTaskS3Client();
    _resetAudioShakeTaskClock();
    delete process.env.AUDIOSHAKE_IO_PREFIX;
    delete process.env.AUDIOSHAKE_ARTIFACT_HOSTS;
});

// ── Submission ────────────────────────────────────────────────────────

describe('submission', () => {
    it('submits the whole file as one task: the checked targets, wav only, the job id as metadata and the job callback', async () => {
        const outcome = expectPending(
            await processAudioShakeSeparation(
                job({
                    audioUri: AUDIO,
                    stems: [{ id: 'vocals' }, { id: 'multi_voice', numSpeakers: 2 }, { id: 'drums', residual: true }],
                }),
                [],
                0,
                step(),
            ),
        );

        expect(api.posts).toEqual([
            {
                url: 'https://derived.s3.amazonaws.com/t-1/master.wav?X-Amz-Signature=PRESIGNSECRET',
                targets: [
                    { model: 'vocals', formats: ['wav'] },
                    { model: 'multi_voice', formats: ['wav'], numSpeakers: 2 },
                    { model: 'drums', formats: ['wav'], residual: true },
                ],
                webhookUrl: CALLBACK,
                metadata: 'job-1:r0',
            },
        ]);
        expect(mintJobCallback).toHaveBeenCalledWith({
            tenantId: 't-1',
            jobId: 'job-1',
            ttlSeconds: 6 * 3600,
            provider: 'audioshake',
        });
        // The whole file is sent as it is: nothing is cropped.
        expect(s3.puts.filter((id) => id.includes('async-input'))).toEqual([]);

        // The marker reached the record BEFORE the POST, with the callback and the wake
        // message the wake worker needs; the task id followed it.
        const { requestPayload: _request, ...wake } = job({});
        void _request;
        expect(persisted[0]).toEqual([
            {
                itemIndex: 0,
                itemId: 'audioshake-r0',
                invocationArn: '',
                outputS3Uri: '',
                status: 'InProgress',
                callbackUrl: CALLBACK,
                wake,
            },
        ]);
        expect(persisted[1][0].invocationArn).toBe('task-1');
        expect(outcome.providerInvocations).toEqual([expect.objectContaining({ itemIndex: 0, invocationArn: 'task-1' })]);
        // A task submitted seconds ago is not done; its webhook can wake the job sooner.
        expect(outcome.requeueDelaySeconds).toBe(AUDIOSHAKE_REQUEUE_DELAY_SECONDS);
    });

    it('defaults the targets to the referenced model', async () => {
        await submitted({ audioUri: AUDIO }, 'other-x-guitar');
        expect(api.posts[0].targets).toEqual([{ model: 'other-x-guitar', formats: ['wav'] }]);
    });

    it('submits without webhookUrl when no callback can be minted, and logs AUDIOSHAKE_CALLBACK_UNAVAILABLE', async () => {
        mintJobCallback.mockResolvedValue(null);

        const handles = await submitted({ audioUri: AUDIO, stems: [{ id: 'vocals' }] });

        expect(api.posts).toHaveLength(1);
        expect(api.posts[0]).not.toHaveProperty('webhookUrl');
        expect(api.posts[0].metadata).toBe('job-1:r0');
        expect(handles[0]).not.toHaveProperty('callbackUrl');
        expect(handles[0]).not.toHaveProperty('wake');
        expect(loggedMessages('warn')).toContain('AUDIOSHAKE_CALLBACK_UNAVAILABLE');
    });

    it('crops each region and submits one task per region, sharing the one callback', async () => {
        const handles = await submitted({
            audioUri: AUDIO,
            regions: [
                { startMs: 1000, endMs: 3000 },
                { startMs: 5000, endMs: 8500 },
            ],
            stems: [{ id: 'vocals' }],
        });

        const crop0 = `pipe/${IO}async-input/t-1/job-1/r0.wav`;
        const crop1 = `pipe/${IO}async-input/t-1/job-1/r1.wav`;
        // 1 kHz mono 16-bit: 1000-3000 ms is 2000 frames, bytes 2000..6000 of the audio.
        const master = s3.objects.get('derived/t-1/master.wav')!.body;
        expect(s3.objects.get(crop0)!.body.subarray(44)).toEqual(master.subarray(44 + 2000, 44 + 6000));
        expect(s3.objects.get(crop1)!.body.subarray(44)).toEqual(master.subarray(44 + 10_000, 44 + 17_000));

        expect(api.posts.map((post) => [post.metadata, post.url])).toEqual([
            ['job-1:r0', `https://pipe.s3.amazonaws.com/${IO}async-input/t-1/job-1/r0.wav?X-Amz-Signature=PRESIGNSECRET`],
            ['job-1:r1', `https://pipe.s3.amazonaws.com/${IO}async-input/t-1/job-1/r1.wav?X-Amz-Signature=PRESIGNSECRET`],
        ]);
        expect(api.posts.every((post) => post.webhookUrl === CALLBACK)).toBe(true);
        expect(mintJobCallback).toHaveBeenCalledTimes(1);
        expect(handles.map((handle) => [handle.itemIndex, handle.itemId, handle.invocationArn])).toEqual([
            [0, 'audioshake-r0', 'task-1'],
            [1, 'audioshake-r1', 'task-2'],
        ]);
    });

    it('submits what the budget allows, then resumes with the next region on the next pickup', async () => {
        const input = {
            audioUri: AUDIO,
            regions: [
                { startMs: 0, endMs: 4000 },
                { startMs: 4000, endMs: 9000 },
            ],
            stems: [{ id: 'vocals' }],
        };

        // Too little left for a second region once the first is in.
        const first = expectPending(
            await processAudioShakeSeparation(job(input), [], 0, step(AUDIOSHAKE_TAIL_RESERVE_MS + 10_000)),
        );
        expect(first.requeueDelaySeconds).toBe(0);
        expect(api.posts.map((post) => post.metadata)).toEqual(['job-1:r0']);
        expect(first.providerInvocations.map((handle) => handle.itemIndex)).toEqual([0]);

        const second = expectPending(await processAudioShakeSeparation(job(input), first.providerInvocations, 1, step()));
        expect(api.posts.map((post) => post.metadata)).toEqual(['job-1:r0', 'job-1:r1']);
        expect(second.providerInvocations.map((handle) => handle.invocationArn)).toEqual(['task-1', 'task-2']);
        expect(second.requeueDelaySeconds).toBe(AUDIOSHAKE_REQUEUE_DELAY_SECONDS);
        // The callback stored with region 0 is the job's one callback.
        expect(mintJobCallback).toHaveBeenCalledTimes(1);
        expect(api.posts[1].webhookUrl).toBe(CALLBACK);
        // Guards ran before the first submit only, so the catalog was read once per target.
        expect(getProviderModel).toHaveBeenCalledTimes(1);
    });

    it('parks a submit that AudioShake throttled, keeping the marker for the retry', async () => {
        const fn = vi.fn(async () => json(429, { message: 'Too many requests' }, { 'retry-after': '12' }));
        _setAudioShakeFetchFn(fn as unknown as typeof globalThis.fetch);

        const outcome = expectPending(
            await processAudioShakeSeparation(job({ audioUri: AUDIO, stems: [{ id: 'vocals' }] }), [], 0, step()),
        );

        expect(outcome.requeueDelaySeconds).toBe(12);
        expect(outcome.providerInvocations).toEqual([
            expect.objectContaining({ itemIndex: 0, invocationArn: '', callbackUrl: CALLBACK }),
        ]);
    });
});

// ── Guards ────────────────────────────────────────────────────────────

describe('guards before any submit', () => {
    it('refuses a whole file over 2 GB', async () => {
        s3.sizeOverride.set('derived/t-1/master.wav', 2_100_000_000);

        const error = await rejection(
            processAudioShakeSeparation(job({ audioUri: AUDIO }), [], 0, step()),
        );

        expect(error).toBeInstanceOf(AudioShakeApiError);
        expect((error as AudioShakeApiError).code).toBe('AUDIOSHAKE_INPUT_TOO_LARGE');
        expect((error as AudioShakeApiError).retryable).toBe(false);
        expect(api.posts).toEqual([]);
        expect(mintJobCallback).not.toHaveBeenCalled();
    });

    it('checks a whole file that is not a PCM WAV by size alone, from HEAD', async () => {
        s3.objects.set('derived/t-1/master.wav', { body: NOT_A_WAV });
        s3.sizeOverride.set('derived/t-1/master.wav', 2_000_000_001);
        const tooLarge = await rejection(processAudioShakeSeparation(job({ audioUri: AUDIO }), [], 0, step()));
        expect((tooLarge as AudioShakeApiError).code).toBe('AUDIOSHAKE_INPUT_TOO_LARGE');

        s3.sizeOverride.delete('derived/t-1/master.wav');
        await submitted({ audioUri: AUDIO });
        expect(api.posts).toHaveLength(1);
    });

    it('refuses a region whose crop would be over 2 GB', async () => {
        // A header that leaves the data size unset: the audio runs to the end of a
        // (reported) 3 GB object, and the region asks for 2.2 GB of it.
        s3.objects.set('derived/t-1/master.wav', { body: pcmWav(1, { dataSizeField: 0xffffffff }) });
        s3.sizeOverride.set('derived/t-1/master.wav', 3_000_000_000);

        const error = await rejection(
            processAudioShakeSeparation(
                job({ audioUri: AUDIO, regions: [{ startMs: 0, endMs: 1_100_000_000 }] }),
                [],
                0,
                step(),
            ),
        );

        expect((error as AudioShakeApiError).code).toBe('AUDIOSHAKE_INPUT_TOO_LARGE');
        expect(error.message).toContain('Region 0');
        expect(api.posts).toEqual([]);
    });

    it("refuses a duration over the strictest target's limit, for the file and for a region", async () => {
        getProviderModel.mockImplementation(async (_tenant: string, _provider: string, id: string) => ({
            audioAnalysis: { modelVersion: 'unversioned', ...(id === 'multi_voice' ? { maxDurationSeconds: 5 } : {}) },
        }));
        const stems = [{ id: 'vocals' }, { id: 'multi_voice' }];

        const whole = await rejection(processAudioShakeSeparation(job({ audioUri: AUDIO, stems }), [], 0, step()));
        expect((whole as AudioShakeApiError).code).toBe('AUDIOSHAKE_DURATION_LIMIT');
        expect(whole.message).toContain("'multi_voice'");

        const regions = [
            { startMs: 0, endMs: 3000 },
            { startMs: 3000, endMs: 9000 },
        ];
        const region = await rejection(processAudioShakeSeparation(job({ audioUri: AUDIO, stems, regions }), [], 0, step()));
        expect((region as AudioShakeApiError).code).toBe('AUDIOSHAKE_DURATION_LIMIT');
        expect(region.message).toContain('Region 1');

        // Refused before anything was cropped or sent, so no credit was spent.
        expect(api.posts).toEqual([]);
        expect(s3.puts).toEqual([]);
    });

    it('refuses regions over an input that is not PCM, which cannot be cut', async () => {
        s3.objects.set('derived/t-1/master.wav', { body: pcmWav(10, { format: 3 }) });

        const error = await rejection(
            processAudioShakeSeparation(job({ audioUri: AUDIO, regions: [{ startMs: 0, endMs: 2000 }] }), [], 0, step()),
        );

        expect(error).toBeInstanceOf(WavFormatError);
        expect((error as WavFormatError).code).toBe('WAV_NOT_PCM');
        expect(api.posts).toEqual([]);
    });

    it('refuses a region that holds no audio', async () => {
        const error = await rejection(
            processAudioShakeSeparation(
                job({
                    audioUri: AUDIO,
                    regions: [
                        { startMs: 0, endMs: 2000 },
                        { startMs: 20_000, endMs: 30_000 },
                    ],
                }),
                [],
                0,
                step(),
            ),
        );
        expect((error as AudioShakeApiError).code).toBe('AUDIOSHAKE_REGION_INVALID');
        expect(api.posts).toEqual([]);
    });

    it('refuses a worker without AUDIOSHAKE_IO_PREFIX before reading anything', async () => {
        delete process.env.AUDIOSHAKE_IO_PREFIX;

        const error = await rejection(processAudioShakeSeparation(job({ audioUri: AUDIO }), [], 0, step()));

        expect((error as AudioShakeApiError).code).toBe('AUDIOSHAKE_IO_PREFIX_MISSING');
        expect((error as AudioShakeApiError).retryable).toBe(false);
        expect(resolveKeyedProviderCredentials).not.toHaveBeenCalled();
        expect(api.calls).toEqual([]);
    });
});

// ── Recovery after an interrupted submit ──────────────────────────────

describe('a marker left by an interrupted submit', () => {
    const marker: ProviderInvocationHandle = {
        itemIndex: 0,
        itemId: 'audioshake-r0',
        invocationArn: '',
        outputS3Uri: '',
        status: 'InProgress',
        callbackUrl: CALLBACK,
    };

    it('adopts the listed task whose metadata matches instead of submitting again', async () => {
        api.tasks.set('task-77', { id: 'task-77', metadata: 'job-9:r0', targets: [{ model: 'vocals', status: 'processing' }] });
        api.tasks.set('task-78', { id: 'task-78', metadata: 'job-1:r0', targets: [{ model: 'vocals', status: 'processing' }] });

        const outcome = expectPending(
            await processAudioShakeSeparation(job({ audioUri: AUDIO }), [marker], 1, step()),
        );

        expect(api.posts).toEqual([]);
        expect(api.calls.find((call) => call.path === '/tasks' && call.method === 'GET')?.search).toBe('?skip=0&take=100');
        expect(outcome.providerInvocations).toEqual([{ ...marker, invocationArn: 'task-78' }]);
        expect(persisted.at(-1)?.[0].invocationArn).toBe('task-78');
    });

    it('submits again, reusing the stored callback, when no listed task carries its metadata', async () => {
        api.listShape = 'object';
        api.tasks.set('task-77', { id: 'task-77', metadata: 'job-9:r0', targets: [{ model: 'vocals', status: 'processing' }] });

        const outcome = expectPending(
            await processAudioShakeSeparation(job({ audioUri: AUDIO }), [marker], 1, step()),
        );

        expect(api.lists).toBe(1);
        expect(api.posts).toHaveLength(1);
        expect(api.posts[0].webhookUrl).toBe(CALLBACK);
        expect(mintJobCallback).not.toHaveBeenCalled();
        expect(outcome.providerInvocations[0].invocationArn).toBe('task-1');
    });
});

// ── Polling ───────────────────────────────────────────────────────────

describe('polling', () => {
    beforeEach(() => {
        api.tasks.set('task-1', { id: 'task-1', metadata: 'job-1:r0', targets: [{ model: 'vocals', status: 'processing' }] });
    });

    it('stays pending while any target is processing, copying nothing', async () => {
        api.finish('task-1', [
            { model: 'vocals', status: 'completed', outputs: [{ name: 'vocals.wav' }] },
            { model: 'drums', status: 'processing' },
        ]);

        const outcome = expectPending(
            await processAudioShakeSeparation(job({ audioUri: AUDIO }), [submittedHandle(0, 'task-1')], 3, step()),
        );

        expect(outcome.requeueDelaySeconds).toBe(AUDIOSHAKE_REQUEUE_DELAY_SECONDS);
        expect(cdn.fetched).toEqual([]);
        expect(api.posts).toEqual([]);
    });

    it("parks a throttled read for AudioShake's Retry-After, or 30 s when it names none", async () => {
        api.onGet = () => json(429, { message: 'Too many requests' }, { 'retry-after': '7' });
        const withRetryAfter = expectPending(
            await processAudioShakeSeparation(job({ audioUri: AUDIO }), [submittedHandle(0, 'task-1')], 3, step()),
        );
        expect(withRetryAfter.requeueDelaySeconds).toBe(7);

        api.onGet = () => json(429, { message: 'Too many requests' });
        const without = expectPending(
            await processAudioShakeSeparation(job({ audioUri: AUDIO }), [submittedHandle(0, 'task-1')], 4, step()),
        );
        expect(without.requeueDelaySeconds).toBe(30);
        expect(without.providerInvocations).toEqual([submittedHandle(0, 'task-1')]);
    });

    it('fails at the poll bound, naming the task and no URL', async () => {
        const error = await rejection(
            processAudioShakeSeparation(
                job({ audioUri: AUDIO }),
                [submittedHandle(0, 'task-1')],
                AUDIOSHAKE_MAX_POLL_ATTEMPTS,
                step(),
            ),
        );

        expect(error).toBeInstanceOf(AudioShakeApiError);
        expect((error as AudioShakeApiError).code).toBe('AUDIOSHAKE_TASK_TIMEOUT');
        expect((error as AudioShakeApiError).retryable).toBe(false);
        expect(error.message).toContain('task-1');
        expect(error.message).not.toContain('://');
    });
});

// ── Copying and assembly ──────────────────────────────────────────────

describe('copying and assembly', () => {
    const vocals = bytes(1500, 1);
    const drums = bytes(900, 2);

    it('copies each stem, writes the region fragment, then the manifest in the exact contract shape', async () => {
        const input = { audioUri: AUDIO, stems: [{ id: 'vocals' }, { id: 'drums' }] };
        const handles = await submitted(input);
        api.finish('task-1', [
            { model: 'vocals', status: 'completed', outputs: [{ name: 'vocals.wav', bytes: vocals }], cost: 3, duration: 10 },
            // No extension on this one: the stem key is the name either way.
            { model: 'drums', status: 'completed', outputs: [{ name: 'drums', bytes: drums }], cost: 2, duration: 10 },
        ]);

        const outcome = expectDone(await processAudioShakeSeparation(job(input), handles, 1, step()));

        const r0 = `s3://pipe/${RESULTS}r0`;
        expect(s3.objects.get(`pipe/${RESULTS}r0/vocals.wav`)).toEqual({ body: vocals, contentType: 'audio/wav' });
        expect(s3.objects.get(`pipe/${RESULTS}r0/drums.wav`)).toEqual({ body: drums, contentType: 'audio/wav' });

        const written = manifest();
        expect(written).toEqual({
            schemaVersion: 1,
            model: 'audioshake/vocals',
            producer: 'audioshake',
            sampleRate: 1000,
            regions: [
                {
                    index: 0,
                    startMs: 0,
                    endMs: 10_000,
                    taskId: 'task-1',
                    stems: {
                        vocals: { uri: `${r0}/vocals.wav`, sizeBytes: 1500, sha256: sha256(vocals), format: 'wav', target: 'vocals' },
                        drums: { uri: `${r0}/drums.wav`, sizeBytes: 900, sha256: sha256(drums), format: 'wav', target: 'drums' },
                    },
                },
            ],
            targets: [
                { model: 'vocals', regionIndex: 0, status: 'completed', credits: 3, durationSeconds: 10 },
                { model: 'drums', regionIndex: 0, status: 'completed', credits: 2, durationSeconds: 10 },
            ],
            provenance: {
                provider: 'audioshake',
                modelVersion: 'unversioned',
                requestedStems: ['vocals', 'drums'],
                taskIds: ['task-1'],
            },
        });
        // Key order is part of the contract a reader diffs against.
        expect(Object.keys(written)).toEqual([
            'schemaVersion',
            'model',
            'producer',
            'sampleRate',
            'regions',
            'targets',
            'provenance',
        ]);
        expect(Object.keys(written.regions[0])).toEqual(['index', 'startMs', 'endMs', 'taskId', 'stems']);
        expect(Object.keys(written.regions[0].stems.vocals)).toEqual(['uri', 'sizeBytes', 'sha256', 'format', 'target']);

        expect(outcome.result).toEqual({
            resultUri: `s3://pipe/${RESULTS}manifest.json`,
            summary: { regionCount: 1, stemCount: 2, failedTargets: [], taskIds: ['task-1'] },
            provider: { name: 'audioshake', taskIds: ['task-1'] },
        });
        expect(outcome.usage).toEqual({ audioSeconds: 20, credits: 5 });
        // The fragment is the region's record; the wake payload is dropped with it.
        expect(outcome.providerInvocations).toEqual([
            expect.objectContaining({ itemIndex: 0, invocationArn: 'task-1', status: 'Completed', outputS3Uri: `${r0}/region.json` }),
        ]);
        expect(outcome.providerInvocations[0]).not.toHaveProperty('wake');
        expect(persisted.at(-1)).toEqual(outcome.providerInvocations);
        // Fresh links from this pickup's one read.
        expect(cdn.names()).toEqual(['vocals.wav@v1', 'drums@v1']);
    });

    it('assembles one region per task at the offsets that were cut, copying a finished region while another runs', async () => {
        const input = {
            audioUri: AUDIO,
            regions: [
                { startMs: 1000, endMs: 3000 },
                { startMs: 5000, endMs: 8500 },
            ],
            stems: [{ id: 'vocals' }],
        };
        const handles = await submitted(input);
        api.finish('task-1', [{ model: 'vocals', status: 'completed', outputs: [{ name: 'vocals.wav' }], cost: 1, duration: 2 }]);

        const partway = expectPending(await processAudioShakeSeparation(job(input), handles, 1, step()));
        expect(partway.requeueDelaySeconds).toBe(AUDIOSHAKE_REQUEUE_DELAY_SECONDS);
        expect(partway.providerInvocations.map((handle) => handle.status)).toEqual(['Completed', 'InProgress']);
        expect(s3.objects.has(`pipe/${RESULTS}manifest.json`)).toBe(false);

        api.finish('task-2', [{ model: 'vocals', status: 'completed', outputs: [{ name: 'vocals.wav' }], cost: 1, duration: 3.5 }]);
        const outcome = expectDone(await processAudioShakeSeparation(job(input), partway.providerInvocations, 2, step()));

        // Region 0 was not read again once complete.
        expect(api.reads.get('task-1')).toBe(1);
        const written = manifest();
        expect(written.regions.map((region: Record<string, unknown>) => [region.index, region.startMs, region.endMs, region.taskId])).toEqual([
            [0, 1000, 3000, 'task-1'],
            [1, 5000, 8500, 'task-2'],
        ]);
        expect(written.regions[1].stems.vocals.uri).toBe(`s3://pipe/${RESULTS}r1/vocals.wav`);
        expect(written.targets.map((target: Record<string, unknown>) => target.regionIndex)).toEqual([0, 1]);
        expect(written.provenance.taskIds).toEqual(['task-1', 'task-2']);
        expect(outcome.result.summary).toEqual({ regionCount: 2, stemCount: 2, failedTargets: [], taskIds: ['task-1', 'task-2'] });
        expect(outcome.usage).toEqual({ audioSeconds: 5.5, credits: 2 });
    });

    it('labels multi_voice speaker tracks and builds the diarization block from its results', async () => {
        const input = { audioUri: AUDIO, stems: [{ id: 'multi_voice', numSpeakers: 2 }] };
        const handles = await submitted(input, 'multi_voice');
        const results = {
            results: {
                diarization: {
                    segments: [
                        { speaker: 'SPEAKER_01', start: 0.33, end: 4.63 },
                        { speaker: 'speaker_02', start: 4.8, end: 9.1 },
                    ],
                    num_speakers: 2,
                    scores: { scores: { assignment_confidence: 0.887, separation_confidence: 0.786 } },
                },
            },
        };
        api.finish('task-1', [
            {
                model: 'multi_voice',
                status: 'completed',
                cost: 4,
                duration: 10,
                outputs: [
                    { name: 'speaker_01.wav' },
                    { name: 'speaker_02' },
                    { name: 'multi_voice_residual.wav' },
                    { name: 'results.json', format: 'json', bytes: Buffer.from(JSON.stringify(results)) },
                ],
            },
        ]);

        expectDone(await processAudioShakeSeparation(job(input, 'multi_voice'), handles, 1, step()));

        const region = manifest().regions[0];
        expect(Object.keys(region)).toEqual(['index', 'startMs', 'endMs', 'taskId', 'stems', 'diarization']);
        expect(region.stems.speaker_01).toEqual(expect.objectContaining({ target: 'multi_voice', speaker: 'SPEAKER_01' }));
        expect(region.stems.speaker_02).toEqual(expect.objectContaining({ target: 'multi_voice', speaker: 'SPEAKER_02' }));
        expect(region.stems.multi_voice_residual).toEqual(expect.objectContaining({ target: 'multi_voice' }));
        expect(region.stems.multi_voice_residual).not.toHaveProperty('speaker');
        expect(Object.keys(region.stems.speaker_01)).toEqual(['uri', 'sizeBytes', 'sha256', 'format', 'target', 'speaker']);
        // The results document is kept beside the stems, not registered as one.
        expect(Object.keys(region.stems)).toEqual(['speaker_01', 'speaker_02', 'multi_voice_residual']);
        expect(s3.objects.get(`pipe/${RESULTS}r0/results.json`)?.contentType).toBe('application/json');
        expect(region.diarization).toEqual({
            segments: [
                { speaker: 'SPEAKER_01', start: 0.33, end: 4.63 },
                { speaker: 'SPEAKER_02', start: 4.8, end: 9.1 },
            ],
            numSpeakers: 2,
            confidence: { assignment: 0.887, separation: 0.786 },
            resultsUri: `s3://pipe/${RESULTS}r0/results.json`,
        });
    });

    it("keeps every drum_kit output, and qualifies a name another target already took with that target", async () => {
        const input = { audioUri: AUDIO, stems: [{ id: 'vocals', residual: true }, { id: 'drum_kit', residual: true }] };
        const handles = await submitted(input);
        const kit = ['kick', 'snare', 'toms', 'hihat', 'cymbals', 'percussions'];
        api.finish('task-1', [
            { model: 'vocals', status: 'completed', cost: 1, duration: 10, outputs: [{ name: 'vocals.wav' }, { name: 'residual.wav' }] },
            {
                model: 'drum_kit',
                status: 'completed',
                cost: 1,
                duration: 10,
                outputs: [...kit.map((name) => ({ name: `${name}.wav` })), { name: 'residual.wav' }],
            },
        ]);

        const outcome = expectDone(await processAudioShakeSeparation(job(input), handles, 1, step()));

        const stems = manifest().regions[0].stems;
        expect(Object.keys(stems)).toEqual(['vocals', 'residual', ...kit, 'drum_kit.residual']);
        expect(stems.kick.target).toBe('drum_kit');
        expect(stems.residual.target).toBe('vocals');
        expect(stems['drum_kit.residual']).toEqual(
            expect.objectContaining({ uri: `s3://pipe/${RESULTS}r0/drum_kit.residual.wav`, target: 'drum_kit' }),
        );
        // Both residuals were kept: neither copy overwrote the other.
        expect(s3.objects.has(`pipe/${RESULTS}r0/residual.wav`)).toBe(true);
        expect(outcome.result.summary).toEqual(expect.objectContaining({ stemCount: 9 }));
    });

    it('reads a MIME-type format as the audio it names', async () => {
        const input = { audioUri: AUDIO, stems: [{ id: 'vocals' }] };
        const handles = await submitted(input);
        api.finish('task-1', [
            {
                model: 'vocals',
                status: 'completed',
                cost: 1,
                duration: 10,
                outputs: [{ name: 'vocals', format: 'audio/x-wav' }],
            },
        ]);

        expectDone(await processAudioShakeSeparation(job(input), handles, 1, step()));

        expect(manifest().regions[0].stems.vocals).toEqual(
            expect.objectContaining({ uri: `s3://pipe/${RESULTS}r0/vocals.wav`, format: 'wav', target: 'vocals' }),
        );
    });

    it('names an output that has no name after its own target', async () => {
        const input = { audioUri: AUDIO, stems: [{ id: 'dialogue' }] };
        const handles = await submitted(input, 'dialogue');
        api.finish('task-1', [{ model: 'dialogue', status: 'completed', cost: 1, duration: 10, outputs: [{ name: '' }] }]);

        expectDone(await processAudioShakeSeparation(job(input, 'dialogue'), handles, 1, step()));

        expect(Object.keys(manifest().regions[0].stems)).toEqual(['dialogue']);
        expect(s3.objects.has(`pipe/${RESULTS}r0/dialogue.wav`)).toBe(true);
    });

    it('fails a target reported completed with no audio output instead of dropping the stem it billed', async () => {
        const input = { audioUri: AUDIO, stems: [{ id: 'vocals' }] };
        const handles = await submitted(input);
        api.finish('task-1', [
            {
                model: 'vocals',
                status: 'completed',
                cost: 1,
                duration: 10,
                outputs: [{ name: 'vocals.txt', format: 'txt' }],
            },
        ]);

        const error = await rejection(processAudioShakeSeparation(job(input), handles, 1, step()));

        expect(error).toEqual(expect.objectContaining({ code: 'AUDIOSHAKE_OUTPUT_MISSING', retryable: false }));
        expect(error.message).toContain("'vocals'");
        expect(error.message).toContain('txt');
        // Nothing was written that could read downstream as a separation result.
        expect(s3.objects.has(`pipe/${RESULTS}manifest.json`)).toBe(false);
    });

    it('succeeds with the stems that separated and lists the target that failed', async () => {
        const input = { audioUri: AUDIO, stems: [{ id: 'vocals' }, { id: 'drums' }] };
        const handles = await submitted(input);
        api.finish('task-1', [
            { model: 'vocals', status: 'completed', outputs: [{ name: 'vocals.wav' }], cost: 3, duration: 10 },
            {
                model: 'drums',
                status: 'error',
                error: { code: 4001, message: 'Insufficient credits; top up at https://dash.audioshake.ai/billing?t=LEAKTOKEN' },
            },
        ]);

        const outcome = expectDone(await processAudioShakeSeparation(job(input), handles, 1, step()));

        expect(manifest().targets).toEqual([
            { model: 'vocals', regionIndex: 0, status: 'completed', credits: 3, durationSeconds: 10 },
            { model: 'drums', regionIndex: 0, status: 'error', error: { code: 4001, message: 'Insufficient credits; top up at <url>' } },
        ]);
        expect(Object.keys(manifest().regions[0].stems)).toEqual(['vocals']);
        expect(outcome.result.summary).toEqual({
            regionCount: 1,
            stemCount: 1,
            failedTargets: [{ model: 'drums', regionIndex: 0, code: 4001 }],
            taskIds: ['task-1'],
        });
        // Only what completed is counted.
        expect(outcome.usage).toEqual({ audioSeconds: 10, credits: 3 });
    });

    it('fails, listing every target code, when no target completed anywhere', async () => {
        const input = { audioUri: AUDIO, stems: [{ id: 'vocals' }, { id: 'drums' }] };
        const handles = await submitted(input);
        api.finish('task-1', [
            { model: 'vocals', status: 'error', error: { code: 4001, message: 'Insufficient credits' } },
            { model: 'drums', status: 'error', error: { code: 4002, message: 'Model not enabled at https://x.audioshake.ai/?k=LEAKTOKEN' } },
        ]);

        const error = await rejection(processAudioShakeSeparation(job(input), handles, 1, step()));

        expect(error).toBeInstanceOf(AudioShakeApiError);
        expect((error as AudioShakeApiError).code).toBe('AUDIOSHAKE_TASK_FAILED');
        expect((error as AudioShakeApiError).retryable).toBe(false);
        expect(error.message).toContain('vocals (r0): 4001');
        expect(error.message).toContain('drums (r0): 4002');
        expect(error.message).not.toContain('://');
        expect(s3.objects.has(`pipe/${RESULTS}manifest.json`)).toBe(false);
    });

    it('re-reads the task once for fresh links when one has expired', async () => {
        const input = { audioUri: AUDIO, stems: [{ id: 'vocals' }, { id: 'drums' }] };
        const handles = await submitted(input);
        api.finish('task-1', [
            { model: 'vocals', status: 'completed', outputs: [{ name: 'vocals.wav' }], cost: 1, duration: 10 },
            { model: 'drums', status: 'completed', outputs: [{ name: 'drums.wav' }], cost: 1, duration: 10 },
        ]);
        // Links minted by the first read have expired by the time they are fetched.
        cdn.answer = (url) => (url.searchParams.get('v') === '1' ? new Response(null, { status: 403 }) : undefined);

        expectDone(await processAudioShakeSeparation(job(input), handles, 1, step()));

        expect(api.reads.get('task-1')).toBe(2);
        expect(cdn.names()).toEqual(['vocals.wav@v1', 'vocals.wav@v2', 'drums.wav@v2']);
    });

    it('fails a link that is still refused after the one re-read', async () => {
        const input = { audioUri: AUDIO, stems: [{ id: 'vocals' }] };
        const handles = await submitted(input);
        api.finish('task-1', [{ model: 'vocals', status: 'completed', outputs: [{ name: 'vocals.wav' }], cost: 1, duration: 10 }]);
        cdn.answer = () => new Response(null, { status: 403 });

        const error = await rejection(processAudioShakeSeparation(job(input), handles, 1, step()));

        expect(error).toBeInstanceOf(StreamTransferError);
        expect((error as StreamTransferError).code).toBe('ARTIFACT_FETCH_REJECTED');
        expect(error.message).not.toContain('://');
        expect(api.reads.get('task-1')).toBe(2);
    });

    it('parks a copy the budget interrupts, then copies the region again from its first output', async () => {
        const input = { audioUri: AUDIO, stems: [{ id: 'vocals' }, { id: 'drums' }] };
        const handles = await submitted(input);
        api.finish('task-1', [
            { model: 'vocals', status: 'completed', outputs: [{ name: 'vocals.wav', bytes: vocals }], cost: 1, duration: 10 },
            { model: 'drums', status: 'completed', outputs: [{ name: 'drums.wav', bytes: drums }], cost: 1, duration: 10 },
        ]);
        // The first copy takes 40 s of a 60 s budget: too little is left to start the next.
        cdn.onFetch = () => {
            now += 40_000;
        };

        const interrupted = expectPending(
            await processAudioShakeSeparation(job(input), handles, 1, step(AUDIOSHAKE_TAIL_RESERVE_MS + 60_000)),
        );
        expect(interrupted.requeueDelaySeconds).toBe(0);
        expect(interrupted.providerInvocations[0].status).toBe('InProgress');
        expect(s3.objects.has(`pipe/${RESULTS}r0/region.json`)).toBe(false);

        cdn.onFetch = undefined;
        const outcome = expectDone(await processAudioShakeSeparation(job(input), interrupted.providerInvocations, 2, step()));

        // No per-output progress was kept, so the region started over with fresh links.
        expect(cdn.names()).toEqual(['vocals.wav@v1', 'vocals.wav@v2', 'drums.wav@v2']);
        expect(manifest().regions[0].stems.drums.sha256).toBe(sha256(drums));
        expect(outcome.providerInvocations[0].status).toBe('Completed');
    });

    it('fails a link whose host AUDIOSHAKE_ARTIFACT_HOSTS does not admit, naming only the host', async () => {
        process.env.AUDIOSHAKE_ARTIFACT_HOSTS = ' media.example.test , .other.example ';
        const input = { audioUri: AUDIO, stems: [{ id: 'vocals' }] };
        const handles = await submitted(input);
        api.finish('task-1', [{ model: 'vocals', status: 'completed', outputs: [{ name: 'vocals.wav' }] }]);

        const error = await rejection(processAudioShakeSeparation(job(input), handles, 1, step()));

        expect((error as StreamTransferError).code).toBe('ARTIFACT_HOST_NOT_ALLOWED');
        expect(error.message).toContain('cdn.audioshake.ai');
        expect(error.message).not.toContain('SIGSECRET');
        expect(cdn.fetched).toEqual([]);
        delete process.env.AUDIOSHAKE_ARTIFACT_HOSTS;
    });

    it('parks a copy that failed transiently with no delay', async () => {
        const input = { audioUri: AUDIO, stems: [{ id: 'vocals' }, { id: 'drums' }] };
        const handles = await submitted(input);
        api.finish('task-1', [
            { model: 'vocals', status: 'completed', outputs: [{ name: 'vocals.wav' }] },
            { model: 'drums', status: 'completed', outputs: [{ name: 'drums.wav' }] },
        ]);
        cdn.answer = (url) => (url.pathname.endsWith('drums.wav') ? new Response(null, { status: 503 }) : undefined);

        const outcome = expectPending(await processAudioShakeSeparation(job(input), handles, 1, step()));

        expect(outcome.requeueDelaySeconds).toBe(0);
        expect(outcome.providerInvocations[0].status).toBe('InProgress');
    });

    it('leaves a unit out of usage when a completed target did not report it', async () => {
        const input = { audioUri: AUDIO, stems: [{ id: 'vocals' }, { id: 'drums' }] };
        const handles = await submitted(input);
        api.finish('task-1', [
            { model: 'vocals', status: 'completed', outputs: [{ name: 'vocals.wav' }], cost: 3, duration: 10 },
            { model: 'drums', status: 'completed', outputs: [{ name: 'drums.wav' }], duration: 10 },
        ]);

        const outcome = expectDone(await processAudioShakeSeparation(job(input), handles, 1, step()));

        // A partial credit sum would understate the bill; unmeasured is the honest answer.
        expect(outcome.usage).toEqual({ audioSeconds: 20 });
        expect(manifest().targets[1]).toEqual({ model: 'drums', regionIndex: 0, status: 'completed', durationSeconds: 10 });
    });

    it('records a whole file that is not a WAV with no end offset and no sample rate', async () => {
        s3.objects.set('derived/t-1/master.wav', { body: NOT_A_WAV });
        const input = { audioUri: AUDIO, stems: [{ id: 'vocals' }] };
        const handles = await submitted(input);
        api.finish('task-1', [{ model: 'vocals', status: 'completed', outputs: [{ name: 'vocals.wav' }], cost: 1, duration: 10 }]);

        expectDone(await processAudioShakeSeparation(job(input), handles, 1, step()));

        const written = manifest();
        expect(written.sampleRate).toBeNull();
        expect(written.regions[0]).toEqual(expect.objectContaining({ index: 0, startMs: 0, endMs: null }));
    });
});

// ── The audio-analysis entry point ────────────────────────────────────

describe('processAudioAnalysis for AudioShake', () => {
    it('delegates audio-separate to the AudioShake task', async () => {
        const outcome = await processAudioAnalysis(job({ audioUri: AUDIO }), [], 0, 'audio-separate', step());
        expect(outcome.outcome).toBe('pending');
        expect(api.posts).toHaveLength(1);
    });

    it('refuses audio-structure, which AudioShake does not serve', async () => {
        const error = await rejection(processAudioAnalysis(job({ audioUri: AUDIO }), [], 0, 'audio-structure', step()));

        expect(error).toBeInstanceOf(AudioShakeApiError);
        expect((error as AudioShakeApiError).code).toBe('AUDIOSHAKE_MODE_UNSUPPORTED');
        expect((error as AudioShakeApiError).retryable).toBe(false);
        expect(api.calls).toEqual([]);
        expect(resolveKeyedProviderCredentials).not.toHaveBeenCalled();
    });
});

// ── Links are credentials ─────────────────────────────────────────────

describe('links are credentials', () => {
    it('keeps every URL out of the logs, the stored errors, the task metadata and the manifest', async () => {
        const input = { audioUri: AUDIO, stems: [{ id: 'vocals' }, { id: 'drums' }] };
        const handles = await submitted(input);
        api.finish('task-1', [
            { model: 'vocals', status: 'completed', outputs: [{ name: 'vocals.wav' }], cost: 1, duration: 10 },
            { model: 'drums', status: 'error', error: { code: 4001, message: 'Failed to fetch https://derived.s3.amazonaws.com/x?LEAKTOKEN' } },
        ]);
        cdn.answer = (url) => (url.searchParams.get('v') === '1' ? new Response(null, { status: 403 }) : undefined);
        const done = expectDone(await processAudioShakeSeparation(job(input), handles, 1, step()));

        api.tasks.set('task-9', { id: 'task-9', metadata: 'job-1:r0', targets: [{ model: 'vocals', status: 'processing' }] });
        const timeout = await rejection(
            processAudioShakeSeparation(job(input), [submittedHandle(0, 'task-9')], AUDIOSHAKE_MAX_POLL_ATTEMPTS, step()),
        );
        expect((timeout as AudioShakeApiError).code).toBe('AUDIOSHAKE_TASK_TIMEOUT');
        api.onGet = () => json(400, { message: 'Bad link https://cdn.audioshake.ai/a?X-Amz-Signature=SIGSECRET9' });
        const rejected = await rejection(
            processAudioShakeSeparation(job(input), [submittedHandle(0, 'task-1')], 2, step()),
        );
        expect((rejected as AudioShakeApiError).code).toBe('AUDIOSHAKE_REQUEST_REJECTED');

        const everyLogLine = JSON.stringify(logged);
        const storedErrors = [timeout.message, rejected.message].join('\n');
        const manifestText = s3.text(`pipe/${RESULTS}manifest.json`);
        for (const secret of SECRETS) {
            expect(everyLogLine).not.toContain(secret);
            expect(storedErrors).not.toContain(secret);
            expect(manifestText).not.toContain(secret);
            expect(JSON.stringify(done.result)).not.toContain(secret);
        }
        expect(api.posts.map((post) => post.metadata)).toEqual(['job-1:r0']);
        // Something was logged, so the scan above is not vacuous.
        expect(logged.length).toBeGreaterThan(5);
    });
});
