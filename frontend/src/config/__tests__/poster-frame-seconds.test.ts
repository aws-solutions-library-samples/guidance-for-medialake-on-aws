/**
 * Deployment-configurable poster second.
 *
 * The still shown before a video plays is the frame N seconds in. N is a property of the
 * DEPLOYMENT: it is looked up from each asset's scrub track at display time, so changing it
 * needs no reprocessing. It travels the route `ui_debounce_ms` does — deployment config →
 * `ui.posterFrameSeconds` in aws-exports.json, with a `VITE_POSTER_FRAME_SECONDS` fallback
 * for local dev. What these tests pin is the failure behaviour: a bad value must fall
 * through to the next source rather than select a nonsense frame.
 */
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  DEFAULT_POSTER_FRAME_SECONDS,
  clearAwsConfigCache,
  getPosterFrameSeconds,
  loadAwsConfig,
  normalizeAwsConfig,
  parsePosterFrameSeconds,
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

describe('parsePosterFrameSeconds', () => {
  it('accepts whole seconds in range, including 0 (the first frame)', () => {
    expect(parsePosterFrameSeconds(0)).toBe(0);
    expect(parsePosterFrameSeconds(3)).toBe(3);
    expect(parsePosterFrameSeconds(3600)).toBe(3600);
  });

  it('accepts a numeric string, because the local-dev source is an env var', () => {
    expect(parsePosterFrameSeconds('5')).toBe(5);
    expect(parsePosterFrameSeconds(' 7 ')).toBe(7);
    expect(parsePosterFrameSeconds('0')).toBe(0);
  });

  it('floors a fractional value: frames are one per second, so 2.9 is the frame at 2', () => {
    expect(parsePosterFrameSeconds(2.9)).toBe(2);
  });

  it('rejects negative and past-the-cap values', () => {
    for (const bad of [-1, '-3', 3601, 99999]) expect(parsePosterFrameSeconds(bad)).toBeNull();
  });

  it('rejects non-numeric, blank and non-scalar values rather than reading them as 0', () => {
    for (const bad of ['', '   ', '\t', 'soon', null, undefined, NaN, Infinity, {}, [], true]) {
      expect(parsePosterFrameSeconds(bad)).toBeNull();
    }
  });
});

describe('the default', () => {
  it('is three seconds', () => {
    expect(DEFAULT_POSTER_FRAME_SECONDS).toBe(3);
  });
});

describe('normalizeAwsConfig keeps the poster second beside the debounce', () => {
  it('carries both when both are valid', () => {
    const config = normalizeAwsConfig(
      { ...runtime, ui: { debounceMs: 450, posterFrameSeconds: 5 } },
      'runtime'
    );
    expect(config.ui).toEqual({ debounceMs: 450, posterFrameSeconds: 5 });
  });

  it('carries the poster second alone when the debounce is absent or invalid', () => {
    expect(normalizeAwsConfig({ ...runtime, ui: { posterFrameSeconds: 5 } }, 'runtime').ui).toEqual(
      { posterFrameSeconds: 5 }
    );
    expect(
      normalizeAwsConfig({ ...runtime, ui: { debounceMs: -5, posterFrameSeconds: 5 } }, 'runtime')
        .ui
    ).toEqual({ posterFrameSeconds: 5 });
  });

  it('keeps 0 — the first frame is a real setting, not an absent one', () => {
    expect(normalizeAwsConfig({ ...runtime, ui: { posterFrameSeconds: 0 } }, 'runtime').ui).toEqual(
      { posterFrameSeconds: 0 }
    );
  });

  it('drops an unusable poster second and omits ui when nothing usable remains', () => {
    expect(
      normalizeAwsConfig({ ...runtime, ui: { posterFrameSeconds: 'soon' } }, 'runtime').ui
    ).toBeUndefined();
    expect(normalizeAwsConfig({ ...runtime, ui: { debounceMs: 300 } }, 'runtime').ui).toEqual({
      debounceMs: 300,
    });
  });
});

describe('getPosterFrameSeconds resolution order', () => {
  beforeEach(() => {
    clearAwsConfigCache();
  });
  afterEach(() => {
    vi.unstubAllGlobals();
    vi.unstubAllEnvs();
    clearAwsConfigCache();
  });

  it('falls back to the default with no config and no env', () => {
    expect(getPosterFrameSeconds()).toBe(3);
  });

  it('reads the local-dev env var when no runtime config has loaded', () => {
    vi.stubEnv('VITE_POSTER_FRAME_SECONDS', '6');
    expect(getPosterFrameSeconds()).toBe(6);
  });

  it('ignores an unusable env var and uses the default', () => {
    vi.stubEnv('VITE_POSTER_FRAME_SECONDS', 'soon');
    expect(getPosterFrameSeconds()).toBe(3);
  });

  it('prefers the deployed runtime config over the env var', async () => {
    vi.stubEnv('VITE_POSTER_FRAME_SECONDS', '6');
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(respondWith({ ...runtime, ui: { posterFrameSeconds: 9 } }))
    );
    await loadAwsConfig();
    expect(getPosterFrameSeconds()).toBe(9);
  });

  it('honours a deployed 0 over a non-zero env var', async () => {
    vi.stubEnv('VITE_POSTER_FRAME_SECONDS', '6');
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(respondWith({ ...runtime, ui: { posterFrameSeconds: 0 } }))
    );
    await loadAwsConfig();
    expect(getPosterFrameSeconds()).toBe(0);
  });

  it('falls through from an unusable deployed value to the env var', async () => {
    vi.stubEnv('VITE_POSTER_FRAME_SECONDS', '6');
    vi.stubGlobal(
      'fetch',
      vi.fn().mockResolvedValue(respondWith({ ...runtime, ui: { posterFrameSeconds: -2 } }))
    );
    await loadAwsConfig();
    expect(getPosterFrameSeconds()).toBe(6);
  });
});
