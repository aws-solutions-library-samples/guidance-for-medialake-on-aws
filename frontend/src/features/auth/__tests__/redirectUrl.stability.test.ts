import { describe, expect, it } from 'vitest';
import { isValidRedirectUrl } from '../utils/redirectUrl';

describe('login redirect normalization', () => {
  it.each([
    '/login',
    '/login/',
    '/login?next=/assets',
    '/login#section',
    '/LOGIN',
    '/LoGiN/?next=/assets#section',
    '/%4cOGIN',
    '/%6cogin',
    '/%6Cogin%2F',
    '/foo/../login',
    '/foo/%2e%2e/login',
    '/foo%2F..%2Flogin',
    '/login%3Fnext%3D%2Fassets',
    '/%252e%252e/login',
  ])('rejects normalized login self-target %s', (target) => {
    expect(isValidRedirectUrl(target)).toBe(false);
  });

  it('keeps valid encoded literal percents in internal destinations', () => {
    expect(isValidRedirectUrl('/assets?completion=100%25')).toBe(true);
    expect(isValidRedirectUrl('/assets/100%25-complete')).toBe(true);
  });

  it.each(['/login-help', '/login2', '/logins', '/foo/login'])(
    'allows non-login path %s',
    (target) => {
      expect(isValidRedirectUrl(target)).toBe(true);
    }
  );

  it.each([
    'https://example.test/login',
    '//example.test/login',
    '/%2f%2fevil.test',
    '/\\evil.test',
    '/%5cevil.test',
    '/javascript:alert(1)',
  ])('retains external, scheme, and backslash defenses for %s', (target) => {
    expect(isValidRedirectUrl(target)).toBe(false);
  });
});
