/**
 * `useFeatureFlag` is gone.
 *
 * It read `GET /tenants/{id}`, which needs `platform.tenants:read`, so every flag
 * read off for an ordinary user, and nothing called it. Release flags get their own
 * reader; this locks the old one out until then.
 */
import { describe, expect, it } from 'vitest';
import barrelSource from '../index.ts?raw';

describe('the tenant-detail feature flag hook', () => {
  it('has no source file', () => {
    const files = import.meta.glob('../hooks/useFeatureFlag*');
    expect(Object.keys(files)).toEqual([]);
  });

  it('is not exported from the config barrel', () => {
    expect(barrelSource).not.toContain('useFeatureFlag');
    expect(barrelSource).not.toContain('FeatureFlagState');
  });
});
