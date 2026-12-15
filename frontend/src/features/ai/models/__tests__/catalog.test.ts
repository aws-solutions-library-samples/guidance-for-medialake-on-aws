/**
 * Catalog detail line — category, credits/min and maximum duration.
 *
 * The values are provider data (AudioShake today), so the category is humanised
 * rather than translated per value, the limit is shown in the minutes the
 * provider prices in, and anything the provider did not send is left out rather
 * than rendered as zero.
 */

import { describe, it, expect, vi } from 'vitest';

vi.mock('@/utils/logger');

import { catalogDetailParts, formatLimitMinutes, humanizeCategory } from '../utils/catalog';
import type { ProviderModel } from '../types';

const t = (key: string, params?: Record<string, unknown>) =>
  params ? `${key}:${JSON.stringify(params)}` : key;

function makeModel(overrides: Partial<ProviderModel> = {}): ProviderModel {
  return {
    providerId: 'audioshake',
    providerModelId: 'multi_voice',
    modelName: 'Multi Voice',
    providerName: 'AudioShake',
    region: '',
    inputModalities: ['audio'],
    outputModalities: ['audio'],
    responseStreamingSupported: false,
    inferenceTypesSupported: [],
    status: 'active',
    lastSyncedAt: '2026-10-14T00:00:00Z',
    ...overrides,
  };
}

describe('humanizeCategory', () => {
  it.each([
    ['instrumentStemSeparation', 'Instrument stem separation'],
    ['speechSeparation', 'Speech separation'],
    ['postProduction', 'Post production'],
    ['copyrightCompliance', 'Copyright compliance'],
    ['lyricTranscription', 'Lyric transcription'],
    ['snake_case_category', 'Snake case category'],
  ])('%s → %s', (input, expected) => {
    expect(humanizeCategory(input)).toBe(expected);
  });
});

describe('formatLimitMinutes', () => {
  it('shows a limit in seconds as whole minutes', () => {
    expect(formatLimitMinutes(5400)).toBe('90 min');
    expect(formatLimitMinutes(2700)).toBe('45 min');
  });

  it('keeps one decimal for a limit that is not a whole minute', () => {
    expect(formatLimitMinutes(90)).toBe('1.5 min');
  });
});

describe('catalogDetailParts', () => {
  it('lists category, credits/min and max duration in that order', () => {
    expect(
      catalogDetailParts(
        makeModel({
          category: 'speechSeparation',
          creditsPerMinute: 10,
          maxDurationSeconds: 5400,
        }),
        t
      )
    ).toEqual([
      'Speech separation',
      'AI_MODELS.MODELS.CREDITS_PER_MINUTE:{"value":"10"}',
      'AI_MODELS.MODELS.MAX_DURATION:{"value":"90 min"}',
    ]);
  });

  it('formats a fractional rate in the active locale', () => {
    expect(catalogDetailParts(makeModel({ creditsPerMinute: 1.5 }), t)).toEqual([
      'AI_MODELS.MODELS.CREDITS_PER_MINUTE:{"value":"1.5"}',
    ]);
  });

  it('omits what the provider did not send', () => {
    // Every non-AudioShake row: no category, no rate, no limit.
    expect(catalogDetailParts(makeModel(), t)).toEqual([]);
  });

  it('does not render a zero limit as "Max 0 min"', () => {
    expect(catalogDetailParts(makeModel({ maxDurationSeconds: 0 }), t)).toEqual([]);
  });
});

describe('pooled machine price', () => {
  const tiers = {
    'ml.p5.4xlarge': { perComputeSecond: 7.2 / 3600 },
    'ml.p4de.24xlarge': { perComputeSecond: 36 / 3600 },
  };

  it('shows the range and each type when nothing is running', () => {
    const parts = catalogDetailParts(
      makeModel({ pricing: { perComputeSecond: 7.2 / 3600, tiers } }),
      t
    );
    expect(parts[0]).toContain('PRICE_RANGE');
    expect(parts[1]).toContain('ml.p4de.24xlarge');
  });

  it('names the serving type when its rate is above the cheapest', () => {
    const parts = catalogDetailParts(
      makeModel({ pricing: { perComputeSecond: 36 / 3600, tiers } }),
      t
    );
    expect(parts[0]).toContain('PRICE_SERVING');
    expect(parts[0]).toContain('ml.p4de.24xlarge');
  });

  it('adds nothing for a single machine type', () => {
    expect(catalogDetailParts(makeModel({ pricing: { perComputeSecond: 0.01 } }), t)).toEqual([]);
  });
});
