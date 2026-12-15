import { beforeEach, describe, expect, it } from 'vitest';
import { saveOAuthRedirect, takeOAuthRedirect } from '../utils/redirectUrl';

describe('OAuth deep link', () => {
  beforeEach(() => {
    window.sessionStorage.clear();
  });

  it('returns a saved redirect once', () => {
    saveOAuthRedirect('/assets/abc?tab=info');
    expect(takeOAuthRedirect()).toBe('/assets/abc?tab=info');
    expect(takeOAuthRedirect()).toBeUndefined();
  });

  it('does not store an external redirect', () => {
    saveOAuthRedirect('https://evil.test/x');
    expect(takeOAuthRedirect()).toBeUndefined();
  });

  it('clears a stale value when none is given', () => {
    saveOAuthRedirect('/assets/abc');
    saveOAuthRedirect(undefined);
    expect(takeOAuthRedirect()).toBeUndefined();
  });
});
