/**
 * ElevenLabs pricing is operator-override driven.
 *
 * ElevenLabs publishes no USD rate API: `GET /v1/models` exposes only CREDIT
 * multipliers (`character_cost_multiplier`, `token_cost_factor`), and the
 * subscription endpoint reports plan-level credits and overage, not per-model
 * prices. So the catalog sync yields no provider rate for these models, and an
 * operator override must price them on its own — and must still win when a
 * provider rate or a repository seed does exist.
 */
import { describe, it, expect } from 'vitest';
import { resolvePricing, type PriceOverride, type ProviderRate } from '../../domain/pricing.js';

const AT = '2026-09-29T00:00:00Z';
const opts = (overrides: PriceOverride[], seeds: PriceOverride[] = []) => ({
    region: 'us-east-1',
    overrides,
    seeds,
    at: AT,
    modalities: ['audio', 'text'],
});
const override = (providerModelId: string, rates: Partial<PriceOverride>): PriceOverride =>
    ({ providerModelId, region: '*', effectiveFrom: '2026-01-01T00:00:00Z', ...rates }) as PriceOverride;

describe('ElevenLabs pricing overrides', () => {
    it('prices text-to-speech per 1K characters with no provider rate at all', () => {
        const pricing = resolvePricing(
            'eleven_multilingual_v2',
            {},
            opts([override('eleven_multilingual_v2', { per1kCharacters: 0.3 } as never)]),
        );
        expect(pricing).toMatchObject({ per1kCharacters: 0.3, source: 'operator-override' });
    });

    it('prices music per output', () => {
        const pricing = resolvePricing('music_v2_5', {}, opts([override('music_v2_5', { perOutput: 0.5 } as never)]));
        expect(pricing).toMatchObject({ perOutput: 0.5, source: 'operator-override' });
    });

    it('beats a provider API rate and a repository seed for the same model', () => {
        const apiRates: Record<string, ProviderRate> = {
            eleven_v3: { rates: { per1kCharacters: 9 } } as ProviderRate,
        };
        const pricing = resolvePricing(
            'eleven_v3',
            apiRates,
            opts(
                [override('eleven_v3', { per1kCharacters: 0.25 } as never)],
                [override('eleven_v3', { per1kCharacters: 7 } as never)],
            ),
        );
        expect(pricing).toMatchObject({ per1kCharacters: 0.25, source: 'operator-override' });
    });

    it('leaves an ElevenLabs model unpriced (null), never guessed, without an override', () => {
        expect(resolvePricing('eleven_flash_v2_5', {}, opts([]))).toBeNull();
    });
});
