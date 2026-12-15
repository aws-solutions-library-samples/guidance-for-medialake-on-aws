import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '@/shared/api';
import { completeOnce, resetOAuthSignInCallbackForTests } from '../oauthCompletion';

function visit(search: string) {
  window.history.replaceState(null, '', `/integrations/oauth/callback${search}`);
}

function apiError(code: string) {
  const error = Object.create(ApiError.prototype) as ApiError;
  Object.assign(error, { code, status: 400 });
  return error;
}

describe('oauth sign-in completion', () => {
  beforeEach(() => resetOAuthSignInCallbackForTests());

  it('posts the code once, takes it out of the address, and reports the account', async () => {
    visit('?code=the-code&state=the-state');
    const complete = vi.fn().mockResolvedValue({ account: { login: 'user@example.com' } });

    const first = await completeOnce(complete);
    const second = await completeOnce(complete);

    expect(complete).toHaveBeenCalledTimes(1);
    expect(complete).toHaveBeenCalledWith({ code: 'the-code', state: 'the-state' });
    expect(first).toEqual({ kind: 'connected', login: 'user@example.com' });
    expect(second).toEqual(first);
    expect(window.location.search).toBe('');
  });

  it('does not call the API when the user cancelled at the provider', async () => {
    visit('?error=access_denied&state=s');
    const complete = vi.fn();
    expect(await completeOnce(complete)).toEqual({ kind: 'cancelled' });
    expect(complete).not.toHaveBeenCalled();
  });

  it('does not call the API for a link without a code or state', async () => {
    visit('?code=only-code');
    const complete = vi.fn();
    expect(await completeOnce(complete)).toEqual({ kind: 'incomplete' });
    expect(complete).not.toHaveBeenCalled();
  });

  it.each([
    ['OAUTH_STATE_INVALID', 'expired'],
    ['OAUTH_ACCOUNT_MISMATCH', 'mismatch'],
    ['OAUTH_CODE_REFUSED', 'refused'],
    ['SOMETHING_ELSE', 'failed'],
  ])('maps %s to %s', async (code, kind) => {
    visit('?code=c&state=s');
    const complete = vi.fn().mockRejectedValue(apiError(code));
    expect(await completeOnce(complete)).toEqual({ kind });
  });
});
