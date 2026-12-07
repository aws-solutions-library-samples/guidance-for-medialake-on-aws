/**
 * Deployment-configurable review subject cap.
 *
 * Deploy config `max_review_subjects` → `ui.maxReviewSubjects` in aws-exports.json, with a
 * `VITE_MAX_REVIEW_SUBJECTS` fallback for local dev → the Request Review picker's ceiling.
 * The API enforces the same value; a bad configured value falls through to the next source.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  DEFAULT_MAX_REVIEW_SUBJECTS,
  clearAwsConfigCache,
  getMaxReviewSubjects,
  loadAwsConfig,
  normalizeAwsConfig,
  parseMaxReviewSubjects,
} from '../awsConfig';

const runtime = {
  region: 'us-east-1',
  Auth: {
    Cognito: { userPoolId: 'pool', userPoolClientId: 'client', identityPoolId: 'identity' },
  },
  API: { REST: { endpoint: 'https://api.example.com/v1' } },
};

function respondWith(body: unknown) {
  return {
    ok: true,
    status: 200,
    statusText: 'OK',
    text: vi.fn().mockResolvedValue(JSON.stringify(body)),
  };
}

describe('parseMaxReviewSubjects', () => {
  it('accepts whole numbers in 1–5000, including numeric strings', () => {
    expect(parseMaxReviewSubjects(1)).toBe(1);
    expect(parseMaxReviewSubjects(' 750 ')).toBe(750);
    expect(parseMaxReviewSubjects(5000)).toBe(5000);
  });

  it('refuses zero, out-of-range, fractional and non-numeric values', () => {
    for (const bad of [0, -1, 5001, 2.5, '', 'abc', null, undefined, NaN, {}, true]) {
      expect(parseMaxReviewSubjects(bad)).toBeNull();
    }
  });
});

describe('normalizeAwsConfig', () => {
  it('carries the cap beside the other ui settings', () => {
    expect(
      normalizeAwsConfig({ ...runtime, ui: { debounceMs: 300, maxReviewSubjects: 900 } }, 'r').ui
    ).toEqual({ debounceMs: 300, maxReviewSubjects: 900 });
  });

  it('drops an unusable cap', () => {
    expect(
      normalizeAwsConfig({ ...runtime, ui: { maxReviewSubjects: 0 } }, 'r').ui
    ).toBeUndefined();
  });
});

describe('getMaxReviewSubjects resolution order', () => {
  beforeEach(() => clearAwsConfigCache());
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.unstubAllEnvs();
    clearAwsConfigCache();
  });

  it('defaults to 500', () => {
    expect(DEFAULT_MAX_REVIEW_SUBJECTS).toBe(500);
    expect(getMaxReviewSubjects()).toBe(500);
  });

  it('reads the local-dev env var when no runtime config has loaded', () => {
    vi.stubEnv('VITE_MAX_REVIEW_SUBJECTS', '42');
    expect(getMaxReviewSubjects()).toBe(42);
  });

  it('prefers the deployed value over the env var', async () => {
    vi.stubEnv('VITE_MAX_REVIEW_SUBJECTS', '42');
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(respondWith({ ...runtime, ui: { maxReviewSubjects: 1200 } }))
    );
    await loadAwsConfig();
    expect(getMaxReviewSubjects()).toBe(1200);
  });

  it('falls through from an unusable deployed value to the env var', async () => {
    vi.stubEnv('VITE_MAX_REVIEW_SUBJECTS', '42');
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(respondWith({ ...runtime, ui: { maxReviewSubjects: 99999 } }))
    );
    await loadAwsConfig();
    expect(getMaxReviewSubjects()).toBe(42);
  });
});
