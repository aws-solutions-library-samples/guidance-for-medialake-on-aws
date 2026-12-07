/**
 * Deployment switch for social reframing (deploy-config `reframe.enabled`).
 *
 * Deploy config → `features.reframe` in aws-exports.json, with a `VITE_REFRAME_ENABLED`
 * fallback for local dev → whether the asset page offers Reframe. Absent means on.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  clearAwsConfigCache,
  isReframeEnabled,
  loadAwsConfig,
  normalizeAwsConfig,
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

describe('normalizeAwsConfig features', () => {
  it('keeps a boolean reframe switch', () => {
    expect(normalizeAwsConfig({ ...runtime, features: { reframe: false } }, 'r').features).toEqual({
      reframe: false,
    });
  });

  it('drops a non-boolean reframe switch', () => {
    expect(
      normalizeAwsConfig({ ...runtime, features: { reframe: 'false' } }, 'r').features
    ).toBeUndefined();
  });
});

describe('isReframeEnabled resolution order', () => {
  beforeEach(() => clearAwsConfigCache());
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.unstubAllEnvs();
    clearAwsConfigCache();
  });

  it('is on when nothing says otherwise', () => {
    expect(isReframeEnabled()).toBe(true);
  });

  it('reads the local-dev env var when no runtime config has loaded', () => {
    vi.stubEnv('VITE_REFRAME_ENABLED', 'false');
    expect(isReframeEnabled()).toBe(false);
  });

  it('prefers the deployed value over the env var', async () => {
    vi.stubEnv('VITE_REFRAME_ENABLED', 'true');
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(respondWith({ ...runtime, features: { reframe: false } }))
    );
    await loadAwsConfig();
    expect(isReframeEnabled()).toBe(false);
  });

  it('stays on for an older aws-exports.json without the field', async () => {
    vi.stubGlobal('fetch', vi.fn().mockResolvedValue(respondWith(runtime)));
    await loadAwsConfig();
    expect(isReframeEnabled()).toBe(true);
  });
});
