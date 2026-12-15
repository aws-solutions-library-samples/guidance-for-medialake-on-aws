/**
 * The sign-in callback's completion, once per page life.
 *
 * The provider returns the browser here with a one-time `code` and our `state`. The
 * code is single-use, so it is read once, taken out of the address bar and history,
 * and posted once: the router may re-render the route (and React StrictMode may run
 * an effect twice) after the address is cleaned, so the parameters and the request
 * live here, not in the component.
 */
import { ApiError } from '@/shared/api';
import { OAUTH_CALLBACK_PATH } from './oauth';

export type CallbackView =
  | { kind: 'completing' }
  | { kind: 'connected'; login: string | null }
  | { kind: 'cancelled' }
  | { kind: 'incomplete' }
  | { kind: 'expired' }
  | { kind: 'mismatch' }
  | { kind: 'refused' }
  | { kind: 'failed' };

interface Params {
  code: string | null;
  state: string | null;
  error: string | null;
}

let captured: Params | null = null;
let completion: Promise<CallbackView> | null = null;

/** Read the parameters once, then drop them from the address and history. */
export function captureCallbackParams(): Params {
  if (captured) return captured;
  const search = new URLSearchParams(window.location.search);
  captured = { code: search.get('code'), state: search.get('state'), error: search.get('error') };
  if (window.location.search) window.history.replaceState(null, '', OAUTH_CALLBACK_PATH);
  return captured;
}

/** Test hook: a fresh page life. */
export function resetOAuthSignInCallbackForTests() {
  captured = null;
  completion = null;
}

type Complete = (input: { code: string; state: string }) => Promise<{
  account: { login: string } | null;
}>;

export function completeOnce(complete: Complete): Promise<CallbackView> {
  if (completion) return completion;
  const { code, state, error } = captureCallbackParams();
  if (error) {
    // The user said no at the provider, or the provider refused to start.
    return (completion = Promise.resolve<CallbackView>({
      kind: error === 'access_denied' ? 'cancelled' : 'failed',
    }));
  }
  if (!code || !state) return (completion = Promise.resolve<CallbackView>({ kind: 'incomplete' }));

  completion = complete({ code, state }).then(
    (result): CallbackView => ({ kind: 'connected', login: result.account?.login ?? null }),
    (failure: unknown): CallbackView => {
      const apiCode: string = ApiError.isApiError(failure) ? failure.code : '';
      if (apiCode === 'OAUTH_STATE_INVALID') return { kind: 'expired' };
      if (apiCode === 'OAUTH_ACCOUNT_MISMATCH') return { kind: 'mismatch' };
      if (apiCode === 'OAUTH_CODE_REFUSED') return { kind: 'refused' };
      return { kind: 'failed' };
    }
  );
  return completion;
}
