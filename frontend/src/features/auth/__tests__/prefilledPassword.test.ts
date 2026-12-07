/**
 * Prefilled-password links (`/login?email=…#password=…`): the password is read
 * from the fragment exactly once and then removed from the URL.
 */

import { describe, it, expect, beforeEach } from 'vitest';
import { takePasswordFromFragment } from '@/features/auth/utils/prefilledPassword';

const setUrl = (url: string) => window.history.replaceState(null, '', url);

beforeEach(() => setUrl('/login'));

describe('takePasswordFromFragment', () => {
  it('returns the password and strips it from the URL, keeping path and query', () => {
    setUrl('/login?email=a%40example.com#password=Abc%2B1%26x%3D%23y');

    expect(takePasswordFromFragment()).toBe('Abc+1&x=#y');
    expect(window.location.pathname).toBe('/login');
    expect(window.location.search).toBe('?email=a%40example.com');
    expect(window.location.hash).toBe('');
  });

  it('is single-use: a second read finds nothing', () => {
    setUrl('/login#password=secret');

    expect(takePasswordFromFragment()).toBe('secret');
    expect(takePasswordFromFragment()).toBe('');
  });

  it('keeps other fragment parameters', () => {
    setUrl('/login#password=secret&tab=x');

    expect(takePasswordFromFragment()).toBe('secret');
    expect(window.location.hash).toBe('#tab=x');
  });

  it('leaves the URL alone when there is no password', () => {
    setUrl('/login?email=a%40example.com#other=1');

    expect(takePasswordFromFragment()).toBe('');
    expect(window.location.hash).toBe('#other=1');
  });

  it('returns empty for no fragment', () => {
    expect(takePasswordFromFragment()).toBe('');
  });
});
