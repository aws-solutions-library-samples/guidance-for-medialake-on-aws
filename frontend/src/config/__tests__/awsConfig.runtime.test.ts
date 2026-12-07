import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  clearAwsConfigCache,
  getAwsConfig,
  loadAwsConfig,
  normalizeAwsConfig,
  parseFederatedIdps,
} from '../awsConfig';

const validRuntimeConfig = {
  region: ' us-east-1 ',
  Auth: {
    Cognito: {
      userPoolId: ' us-east-1_pool ',
      userPoolClientId: ' client-id ',
      identityPoolId: ' us-east-1:identity ',
    },
  },
  API: { REST: { endpoint: ' https://api.example.com/v1 ' } },
};

function response(body: unknown, status = 200) {
  return {
    ok: status >= 200 && status < 300,
    status,
    statusText: status === 200 ? 'OK' : 'Failure',
    text: vi.fn().mockResolvedValue(typeof body === 'string' ? body : JSON.stringify(body)),
  };
}

describe('runtime AWS config normalization', () => {
  beforeEach(() => {
    clearAwsConfigCache();
  });

  afterEach(() => {
    vi.unstubAllGlobals();
    clearAwsConfigCache();
  });

  it.each([null, [], 'config', 12, {}])('rejects an invalid root shape (%s)', (raw) => {
    expect(() => normalizeAwsConfig(raw, 'runtime')).toThrow();
  });

  it('trims federated IdPs and omits blank names or all-empty entries', () => {
    expect(
      parseFederatedIdps([
        { name: '  ExampleSaml  ', label: '  Example News  ' },
        { name: 'FallbackLabel', label: '   ' },
        { name: '   ', label: 'Ignored' },
        { name: '', label: '' },
        {},
      ])
    ).toEqual([
      { name: 'ExampleSaml', label: 'Example News' },
      { name: 'FallbackLabel', label: 'FallbackLabel' },
    ]);
  });

  it('requires non-empty strings and omits unusable optional OAuth', () => {
    const config = normalizeAwsConfig(
      {
        ...validRuntimeConfig,
        Auth: {
          Cognito: {
            ...validRuntimeConfig.Auth.Cognito,
            oauth: {
              domain: 'domain.example.com',
              redirectSignIn: '',
              redirectSignOut: 'https://app.example.com',
              scopes: ['openid'],
            },
          },
        },
      },
      'runtime'
    );

    expect(config.region).toBe('us-east-1');
    expect(config.Auth.Cognito.identityPoolId).toBe('us-east-1:identity');
    expect(config.Auth.Cognito.oauth).toBeUndefined();
    expect(config.API?.REST?.endpoint).toBe('https://api.example.com/v1');
    expect(
      normalizeAwsConfig(
        {
          ...validRuntimeConfig,
          Auth: {
            Cognito: {
              userPoolId: validRuntimeConfig.Auth.Cognito.userPoolId,
              userPoolClientId: validRuntimeConfig.Auth.Cognito.userPoolClientId,
            },
          },
        },
        'runtime'
      ).Auth.Cognito.identityPoolId
    ).toBe('');
    expect(() =>
      normalizeAwsConfig(
        {
          ...validRuntimeConfig,
          Auth: { Cognito: { ...validRuntimeConfig.Auth.Cognito, userPoolClientId: ' ' } },
        },
        'runtime'
      )
    ).toThrow('Auth.Cognito.userPoolClientId');
  });

  it('uses one fetch for concurrent loads and caches only the normalized config', async () => {
    const fetchMock = vi.fn().mockResolvedValue(response(validRuntimeConfig));
    vi.stubGlobal('fetch', fetchMock);

    const [first, second] = await Promise.all([loadAwsConfig(), loadAwsConfig()]);

    expect(fetchMock).toHaveBeenCalledOnce();
    expect(first).toBe(second);
    expect(first.API?.REST?.endpoint).toBe('https://api.example.com/v1');
    expect(getAwsConfig()).toBe(first);
  });

  it('clears a rejected flight so a corrected runtime config can retry', async () => {
    const fetchMock = vi
      .fn()
      // A non-2xx is read twice (the preload-matching read, then a no-cache re-read).
      .mockResolvedValueOnce(response({}, 500))
      .mockResolvedValueOnce(response({}, 500))
      .mockResolvedValueOnce(response(validRuntimeConfig));
    vi.stubGlobal('fetch', fetchMock);

    await expect(loadAwsConfig()).rejects.toThrow('500');
    expect(getAwsConfig()).toBeNull();

    await expect(loadAwsConfig()).resolves.toMatchObject({ region: 'us-east-1' });
    expect(fetchMock).toHaveBeenCalledTimes(3);
  });
});
