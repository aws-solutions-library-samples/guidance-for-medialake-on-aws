/**
 * Connected accounts (`Connection`, `OAuthAttemptStart`).
 *
 * Every write carries a new Idempotency-Key. The authorization URL appears
 * only to the user who started the attempt and is never logged.
 */
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { api } from '@/shared/api';

export type ConnectionStatus = 'authorized' | 'needs-authorization' | 'revoked';
export type AttemptStatus = 'awaiting-approval' | 'ready' | 'completed' | 'expired' | 'rejected';

export interface Connection {
  id: string;
  ownerScope: 'platform' | 'tenant' | 'user';
  serverId?: string | null;
  provider: string;
  grantedScopes?: string[];
  status: ConnectionStatus;
  lastAuthorizedAt?: string | null;
  accountLabel?: string | null;
}

export interface OAuthAttempt {
  attemptId: string;
  connectionId: string;
  status: AttemptStatus;
  authorizationUrl?: string;
  expiresAt: string;
  approvalActionId?: string;
}

export const connectionKeys = {
  all: ['agents', 'connections'] as const,
  attempt: (attemptId: string) => ['agents', 'oauth', 'attempts', attemptId] as const,
};

const key = () => ({ headers: { 'Idempotency-Key': crypto.randomUUID() } });

export function useConnections() {
  return useQuery({
    queryKey: connectionKeys.all,
    queryFn: async () =>
      (await api.get<{ data: { items: Connection[] } }>('agents/connections')).data.items,
    staleTime: 30_000,
  });
}

export const startConnection = async (serverId: string): Promise<OAuthAttempt> =>
  (await api.post<{ data: OAuthAttempt }>('agents/connections', { serverId }, key())).data;

export const reconnect = async (connectionId: string): Promise<OAuthAttempt> =>
  (
    await api.post<{ data: OAuthAttempt }>(
      `agents/connections/${encodeURIComponent(connectionId)}/reconnect`,
      {},
      key()
    )
  ).data;

export const readAttempt = async (attemptId: string): Promise<OAuthAttempt> =>
  (await api.get<{ data: OAuthAttempt }>(`agents/oauth/attempts/${encodeURIComponent(attemptId)}`))
    .data;

export function useDisconnect() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (connectionId: string) =>
      api.delete(`agents/connections/${encodeURIComponent(connectionId)}`),
    onSettled: () => queryClient.invalidateQueries({ queryKey: connectionKeys.all }),
  });
}

/** The same-origin channel the landing route posts `{ attemptId, connectionId, status }` on. */
export const OAUTH_CHANNEL = 'medialake-oauth';
