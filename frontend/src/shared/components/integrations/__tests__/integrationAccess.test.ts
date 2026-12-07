import { describe, expect, it } from 'vitest';
import { normalizeAccessEntry } from '../integrationAccess';
import { isEligible } from '../integrationEligibility';

describe('normalizeAccessEntry', () => {
  it.each([
    ['nodeType', 'HTTP-Request', 'http-request'],
    ['nodeType', 'not a node', null],
    ['host', 'API.Example.com.', 'api.example.com'],
    ['host', '*.example.com', '*.example.com'],
    ['host', 'https://api.example.com', null],
    ['host', 'api.example.com:443', null],
    ['host', '10.0.0.1', null],
    ['host', '*', null],
  ] as const)('%s %s → %s', (kind, value, expected) => {
    expect(normalizeAccessEntry(kind, value)).toBe(expected);
  });
});

describe('isEligible — the deploy node-type rule', () => {
  const plain = { provider: null, authMethod: 'api_key', nodeTypes: [] as string[] };
  const forHttp = { ...plain, nodeTypes: ['http-request'] };

  it('a node-type-scoped field needs a classified integration', () => {
    expect(isEligible(forHttp, '', ['api_key'], 'http-request', true)).toBe(true);
    expect(isEligible(plain, '', ['api_key'], 'http-request', true)).toBe(false);
  });

  it('a classified integration is hidden from other node types', () => {
    expect(isEligible(forHttp, '', ['api_key'], 'tmdb-lookup')).toBe(false);
    expect(isEligible(plain, '', ['api_key'], 'tmdb-lookup')).toBe(true);
  });

  it('still filters by provider and auth method', () => {
    expect(
      isEligible({ ...forHttp, authMethod: 'basic_auth' }, '', ['api_key'], 'http-request', true)
    ).toBe(false);
    expect(isEligible({ ...plain, provider: 'other' }, 'tmdb', ['api_key'], 'tmdb-lookup')).toBe(
      false
    );
  });
});
