/**
 * The OAuth landing route's completion, once per page life.
 * The router may re-render the route after the address is cleaned, so the
 * parameters, the key and the completion live here, not in the component.
 */
import { api } from '@/shared/api';
import { OAUTH_CHANNEL, type Connection } from './connectionsApi';

export type View =
  | { kind: 'completing' }
  | { kind: 'connected'; provider: string; opened: boolean }
  | { kind: 'wrong-user' }
  | { kind: 'too-late' }
  | { kind: 'incomplete' }
  | { kind: 'failed' };

type Params = { state: string | null; sessionReference: string | null };

// Once per page life: the router may re-render the route after the address is
// cleaned, so the parameters, the key and the completion live here, not in
// the component.
let captured: Params | null = null;
let idempotencyKey: string | null = null;
let completion: Promise<View> | null = null;

export function readParams(): Params {
  if (captured) return captured;
  const params = new URLSearchParams(window.location.search);
  const read = {
    state: params.get('state'),
    sessionReference: params.get('session_id') ?? params.get('sessionId'),
  };
  if (read.sessionReference) captured = read;
  return read;
}

/** Test hook: a fresh page life. */
export function resetOAuthCallbackForTests() {
  captured = null;
  idempotencyKey = null;
  completion = null;
}

export async function completeOnce(retry: boolean): Promise<View> {
  if (completion && !retry) return completion;
  const { state, sessionReference } = readParams();
  if (!sessionReference) return { kind: 'incomplete' };
  idempotencyKey ??= crypto.randomUUID();
  completion = (async (): Promise<View> => {
    try {
      const connection = (
        await api.post<{ data: Connection }>(
          'agents/oauth/complete',
          { state, sessionReference },
          { headers: { 'Idempotency-Key': idempotencyKey! } }
        )
      ).data;
      const attemptId = state ? state.split('.')[0] : undefined;
      if (typeof BroadcastChannel !== 'undefined') {
        const channel = new BroadcastChannel(OAUTH_CHANNEL);
        channel.postMessage({ attemptId, connectionId: connection.id, status: 'completed' });
        channel.close();
      }
      const opened = !!window.opener;
      if (opened) window.setTimeout(() => window.close(), 1500);
      return { kind: 'connected', provider: connection.provider, opened };
    } catch (error) {
      const e = error as { code?: string; status?: number } | null;
      if (e?.code === 'ACTOR_MISMATCH') return { kind: 'wrong-user' };
      if (e?.status === 409 || e?.code === 'CONFLICT') return { kind: 'too-late' };
      return { kind: 'failed' };
    }
  })();
  return completion;
}
