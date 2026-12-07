/**
 * Regression: an ElevenLabs audio-generation job must be priceable.
 *
 * The audio processor declared `['audioSeconds', 'outputs']` for every provider.
 * ElevenLabs reports `characters` and never `audioSeconds`, so the cost was
 * USAGE_UNAVAILABLE for every job — including after an operator added a
 * `per1kCharacters` override, which is the documented way to price it.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';

const getProviderModel = vi.fn();
vi.mock('../../infra/catalog-repository.js', () => ({
    getProviderModel: (...args: unknown[]) => getProviderModel(...args),
}));

import { priceJob } from '../../workers/async-job-worker/price-job.js';
import { audioGenerationExpectedUnits } from '../../workers/async-job-worker/processors/index.js';
import type { JobPayload } from '../../infra/sqs-client.js';

const payload = (provider: string, providerModelId: string) =>
    ({ tenantId: 't1', jobId: 'j1', provider, providerModelId }) as unknown as JobPayload;

beforeEach(() => getProviderModel.mockReset());

describe('audioGenerationExpectedUnits', () => {
    it('declares characters for ElevenLabs and audio seconds for everyone else', () => {
        expect(audioGenerationExpectedUnits('elevenlabs')).toEqual(['characters', 'outputs']);
        expect(audioGenerationExpectedUnits('fal')).toEqual(['audioSeconds', 'outputs']);
    });
});

describe('ElevenLabs audio pricing', () => {
    it('prices a TTS job from a per1kCharacters rate', async () => {
        getProviderModel.mockResolvedValue({
            pricing: { currency: 'USD', per1kCharacters: 0.3, source: 'operator-override' },
        });
        const cost = await priceJob(
            payload('elevenlabs', 'eleven_multilingual_v2'),
            { outputs: 1, characters: 2000 },
            { expected: audioGenerationExpectedUnits('elevenlabs') },
        );
        expect(cost.totalCost).toBeCloseTo(0.6);
        expect(cost.appliedRates).toEqual({ characters: 0.3 });
    });

    it('prices a music job (no characters) from a per-output rate', async () => {
        getProviderModel.mockResolvedValue({
            pricing: { currency: 'USD', perOutput: 0.5, source: 'operator-override' },
        });
        const cost = await priceJob(
            payload('elevenlabs', 'music_v2_5'),
            { outputs: 1 },
            { expected: audioGenerationExpectedUnits('elevenlabs') },
        );
        expect(cost.totalCost).toBeCloseTo(0.5);
    });

    it('stays explicitly unknown, never $0, when the model is unpriced', async () => {
        getProviderModel.mockResolvedValue({});
        const cost = await priceJob(
            payload('elevenlabs', 'eleven_v3'),
            { outputs: 1, characters: 10 },
            { expected: audioGenerationExpectedUnits('elevenlabs') },
        );
        expect(cost.totalCost).toBeNull();
        expect(cost.reason).toBe('PRICING_UNAVAILABLE');
    });
});
