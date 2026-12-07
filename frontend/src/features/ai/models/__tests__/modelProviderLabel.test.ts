/**
 * Every place the platform's own self-hosted provider shows reads "Media Lake (Self-hosted)",
 * never `internal` or `Internal (Vision)`. The Model Provider column and filter show the
 * catalog row's `providerName`, which older rows still hold as `Internal (<kind>)`.
 */

import { describe, it, expect } from 'vitest';
import { modelProviderLabel, providerTypeLabel } from '../utils/providerTypeLabel';
import en from '@/i18n/locales/en/workflows.json';

const t = (key: string) =>
  key === 'AI_MODELS.PROVIDER_TYPES.INTERNAL' ? 'Media Lake (Self-hosted)' : key;

describe('modelProviderLabel', () => {
  it.each([
    'Internal (Vision)',
    'Internal (Audio)',
    'Internal (ONNX)',
    'Internal (Embeddings)',
    'Internal',
  ])('shows the platform label for %s', (name) => {
    expect(modelProviderLabel(t, name)).toBe('Media Lake (Self-hosted)');
  });

  it('leaves other model providers alone', () => {
    expect(modelProviderLabel(t, 'Anthropic')).toBe('Anthropic');
    expect(modelProviderLabel(t, 'Hugging Face (self-hosted)')).toBe('Hugging Face (self-hosted)');
    expect(modelProviderLabel(t, 'Internationale')).toBe('Internationale');
    expect(modelProviderLabel(t, undefined)).toBe('');
  });
});

describe('the inference provider label', () => {
  it('names the internal provider with the platform label', () => {
    expect(providerTypeLabel(t, 'internal')).toBe('Media Lake (Self-hosted)');
  });

  it('is spelled Media Lake (Self-hosted) in English', () => {
    expect(
      (en as { AI_MODELS: { PROVIDER_TYPES: { INTERNAL: string } } }).AI_MODELS.PROVIDER_TYPES
        .INTERNAL
    ).toBe('Media Lake (Self-hosted)');
  });
});
