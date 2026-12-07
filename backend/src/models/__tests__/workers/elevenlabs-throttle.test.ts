/**
 * ElevenLabs is a synchronous provider on the shared lifecycle: a 429 parks the job
 * and the call is made again later, instead of failing; other errors still fail.
 */
import { beforeEach, describe, expect, it, vi } from 'vitest';

const generate = vi.fn();
vi.mock('../../infra/catalog-repository.js', () => ({
    getProvider: async () => ({ credentialRef: 'int-1' }),
}));
vi.mock('../../infra/integration-client.js', () => ({
    resolveProviderCredentials: async () => ({ credentials: { apiKey: 'k' } }),
}));
vi.mock('../../infra/job-payload-store.js', () => ({ storeMediaArtifact: vi.fn() }));
vi.mock('../../infra/elevenlabs-adapter.js', async (orig) => ({
    ...(await orig<typeof import('../../infra/elevenlabs-adapter.js')>()),
    generateElevenLabsAudio: (...a: unknown[]) => generate(...a),
}));

const { ElevenLabsError } = await import('../../infra/elevenlabs-adapter.js');
const { processMediaGenerationStep } =
    await import('../../workers/async-job-worker/media-generator.js');

const PAYLOAD = {
    tenantId: 't-1',
    jobId: 'job-1',
    invocationType: 'audio_generation',
    logicalModelId: 'tts',
    provider: 'elevenlabs',
    providerModelId: 'eleven_multilingual_v2',
    region: 'us-east-1',
    requestPayload: { prompt: 'hello' },
} as never;
const step = { providerInvocations: [], pollAttempts: 0, allowQueue: true, remainingMs: 600_000 };

beforeEach(() => {
    generate.mockReset();
});

const failWith = (make: () => Error) =>
    generate.mockImplementation(async () => {
        throw make();
    });

describe('ElevenLabs on the shared lifecycle', () => {
    it('a 429 parks the job instead of failing it', async () => {
        failWith(() => new ElevenLabsError('rate limited', { statusCode: 429, retryable: true }));
        expect(await processMediaGenerationStep(PAYLOAD, 'audio', step)).toEqual({
            outcome: 'pending',
            providerInvocations: [],
            requeueDelaySeconds: 30,
        });
    });

    it('a 5xx still fails the job (a generation may have run)', async () => {
        failWith(() => new ElevenLabsError('upstream', { statusCode: 503, retryable: true }));
        await expect(processMediaGenerationStep(PAYLOAD, 'audio', step)).rejects.toThrow(
            'upstream',
        );
    });

    it('a one-shot caller (no job runner) gets the error directly', async () => {
        failWith(() => new ElevenLabsError('rate limited', { statusCode: 429, retryable: true }));
        await expect(
            processMediaGenerationStep(PAYLOAD, 'audio', { ...step, allowQueue: false }),
        ).rejects.toThrow('rate limited');
    });
});
