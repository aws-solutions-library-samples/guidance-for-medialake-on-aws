/**
 * ServerFirstSignIn: a user-delegated server's first sign-in.
 *
 * AgentCore keeps such a server's gateway target waiting for one sign-in
 * before it can list the server's tools. "Sign in" asks for the link
 * (POST /agents/mcp-servers/{id}/authorize, new key) and opens it in a new
 * window; the landing route finishes it and the server is checked again, so
 * the panel then follows the server until its checks end.
 */
import { useEffect, useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { useI18n } from '@/i18n';
import { api } from '@/shared/api';
import { Button, Spinner, Surface } from '@/shared/components/ui/primitives';
import { OAUTH_CHANNEL } from '../connections/connectionsApi';
import { serverKeys, type McpServer } from './serversApi';

/** The server waits for its first sign-in. */
export const needsFirstSignIn = (server: McpServer): boolean =>
  server.credentialProfile?.kind === 'user-delegated' &&
  server.status === 'failed-validation' &&
  ((server.validationReport?.reasons as string[] | undefined) ?? []).includes(
    'authorization-pending'
  );

interface AuthorizeAnswer {
  status: 'pending' | 'authorized';
  authorizationUrl?: string;
  expiresAt?: string;
}

export function ServerFirstSignIn({ server, canEdit }: { server: McpServer; canEdit: boolean }) {
  const { t } = useI18n(['agents']);
  const queryClient = useQueryClient();
  const [state, setState] = useState<
    'idle' | 'starting' | 'waiting' | 'done' | 'failed' | 'forbidden'
  >('idle');
  const [link, setLink] = useState<string | null>(null);

  const refresh = () => queryClient.invalidateQueries({ queryKey: serverKeys.all });

  useEffect(() => {
    if (state !== 'waiting' || typeof BroadcastChannel === 'undefined') return undefined;
    const channel = new BroadcastChannel(OAUTH_CHANNEL);
    channel.onmessage = (event: MessageEvent<{ connectionId?: string; status?: string }>) => {
      if (event.data?.connectionId === server.id && event.data.status === 'completed') {
        setState('done');
        void refresh();
      }
    };
    // The landing tab may be closed before it posts; follow the server as well.
    const id = window.setInterval(() => void refresh(), 5000);
    return () => {
      channel.close();
      window.clearInterval(id);
    };
    // refresh is stable for this server.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [state, server.id]);

  if (!needsFirstSignIn(server) && state !== 'done') return null;

  const start = async () => {
    setState('starting');
    try {
      const answer = (
        await api.post<{ data: AuthorizeAnswer }>(
          `agents/mcp-servers/${encodeURIComponent(server.id)}/authorize`,
          {},
          { headers: { 'Idempotency-Key': crypto.randomUUID() } }
        )
      ).data;
      if (answer.status === 'authorized' || !answer.authorizationUrl) {
        setState('done');
        void refresh();
        return;
      }
      setLink(answer.authorizationUrl);
      window.open(answer.authorizationUrl, '_blank', 'noopener,noreferrer');
      setState('waiting');
    } catch (error) {
      setState((error as { status?: number } | null)?.status === 403 ? 'forbidden' : 'failed');
    }
  };

  return (
    <Surface role="status" className="flex flex-col gap-2 p-3">
      {state === 'done' ? (
        <p>
          {t('agents:FIRST_SIGN_IN.DONE', {
            defaultValue:
              'Signed in. The server is being checked again; its tools appear when the checks end.',
          })}
        </p>
      ) : (
        <>
          <p className="font-medium">
            {t('agents:FIRST_SIGN_IN.TITLE', { defaultValue: 'This server needs a first sign-in' })}
          </p>
          <p className="text-sm">
            {t('agents:FIRST_SIGN_IN.BODY', {
              defaultValue:
                "Sign in once with an account on {{provider}} so Media Lake can list the server's tools. Each person still connects their own account before using them.",
              provider: server.credentialProfile?.provider ?? server.displayName,
            })}
          </p>
          {!canEdit && (
            <p className="text-xs opacity-70">
              {t('agents:FIRST_SIGN_IN.ASK', {
                defaultValue: 'Ask whoever manages this server to sign in.',
              })}
            </p>
          )}
          {canEdit && state !== 'waiting' && (
            <div>
              <Button
                size="sm"
                variant="primary"
                isDisabled={state === 'starting'}
                onPress={() => void start()}
              >
                {t('agents:FIRST_SIGN_IN.START', { defaultValue: 'Sign in' })}
              </Button>
            </div>
          )}
          {state === 'waiting' && (
            <div className="flex items-center gap-3 text-sm">
              <Spinner size="sm" />
              <span>
                {t('agents:CONNECTIONS.WAITING', {
                  defaultValue: 'Waiting for you to finish signing in…',
                })}
              </span>
              {link && (
                <a href={link} target="_blank" rel="noopener noreferrer" className="underline">
                  {t('agents:CONNECTIONS.OPEN_SIGN_IN', { defaultValue: 'Open sign-in' })}
                </a>
              )}
            </div>
          )}
          {state === 'failed' && (
            <p role="alert" className="text-xs">
              {t('agents:FIRST_SIGN_IN.FAILED', {
                defaultValue: "The sign-in couldn't start. Try again shortly.",
              })}
            </p>
          )}
          {state === 'forbidden' && (
            <p role="alert" className="text-xs">
              {t('agents:FIRST_SIGN_IN.FORBIDDEN', {
                defaultValue: "You can't sign in for this server.",
              })}
            </p>
          )}
        </>
      )}
    </Surface>
  );
}
