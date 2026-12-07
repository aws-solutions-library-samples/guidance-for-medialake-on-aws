/**
 * ConnectionList: the user's connected accounts.
 *
 * Each row shows the provider, "Connected as <account>" when the provider
 * named one, the granted access and the status, with Disconnect (after a
 * confirmation) or Reconnect. Reconnect runs the shared sign-in flow; a new
 * scope waits for this user's approval first.
 */
import { useState } from 'react';
import { useI18n } from '@/i18n';
import { Badge, Button, Dialog, Skeleton } from '@/shared/components/ui/primitives';
import { reconnect, useConnections, useDisconnect, type Connection } from './connectionsApi';
import { SignInPanel } from './SignInPanel';
import { useSignInFlow } from './useSignInFlow';

function ConnectionRow({ connection }: { connection: Connection }) {
  const { t } = useI18n(['agents']);
  const disconnect = useDisconnect();
  const flow = useSignInFlow();
  const [confirming, setConfirming] = useState(false);
  const [error, setError] = useState<string | null>(null);

  const statusLabel: Record<Connection['status'], string> = {
    authorized: t('agents:CONNECTIONS.STATUS_AUTHORIZED', { defaultValue: 'Connected' }),
    'needs-authorization': t('agents:CONNECTIONS.STATUS_NEEDS', {
      defaultValue: 'Needs sign-in again',
    }),
    revoked: t('agents:CONNECTIONS.STATUS_REVOKED', { defaultValue: 'Revoked' }),
  };
  const start = () => void flow.begin(() => reconnect(connection.id));

  return (
    <li className="flex flex-col gap-2 rounded border border-[var(--surface-border)] p-3">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-col">
          <span className="font-medium">
            {connection.accountLabel
              ? t('agents:CONNECTIONS.CONNECTED_AS', {
                  defaultValue: '{{provider}}: connected as {{account}}',
                  provider: connection.provider,
                  account: connection.accountLabel,
                })
              : connection.provider}
          </span>
          {connection.grantedScopes && connection.grantedScopes.length > 0 && (
            <span className="text-xs opacity-70">
              {t('agents:CONNECTIONS.ACCESS', {
                defaultValue: 'Access: {{scopes}}',
                scopes: connection.grantedScopes.join(', '),
              })}
            </span>
          )}
        </div>
        <Badge
          variant={
            connection.status === 'authorized'
              ? 'success'
              : connection.status === 'revoked'
                ? 'default'
                : 'warning'
          }
        >
          {statusLabel[connection.status]}
        </Badge>
        <div className="flex gap-2">
          {connection.status === 'authorized' ? (
            <Button size="sm" variant="ghost" onPress={() => setConfirming(true)}>
              {t('agents:CONNECTIONS.DISCONNECT', { defaultValue: 'Disconnect' })}
            </Button>
          ) : (
            <Button
              size="sm"
              onPress={start}
              isDisabled={flow.state.phase !== 'idle' && flow.state.phase !== 'failed'}
            >
              {t('agents:CONNECTIONS.RECONNECT', { defaultValue: 'Reconnect' })}
            </Button>
          )}
        </div>
      </div>
      <SignInPanel
        state={flow.state}
        provider={connection.provider}
        onRetry={start}
        onCancel={flow.cancel}
      />
      {error && (
        <p role="alert" className="text-xs">
          {error}
        </p>
      )}
      <Dialog
        isOpen={confirming}
        onClose={() => setConfirming(false)}
        aria-label={t('agents:CONNECTIONS.DISCONNECT_TITLE', {
          defaultValue: 'Disconnect {{provider}}?',
          provider: connection.provider,
        })}
      >
        <h2 className="mb-2 font-medium">
          {t('agents:CONNECTIONS.DISCONNECT_TITLE', {
            defaultValue: 'Disconnect {{provider}}?',
            provider: connection.provider,
          })}
        </h2>
        <p className="text-sm">
          {t('agents:CONNECTIONS.DISCONNECT_BODY', {
            defaultValue: 'Assistants lose access to this account until you sign in again.',
          })}
        </p>
        <div className="mt-4 flex justify-end gap-2">
          <Button variant="ghost" onPress={() => setConfirming(false)}>
            {t('agents:CONNECTIONS.KEEP', { defaultValue: 'Keep' })}
          </Button>
          <Button
            variant="danger"
            onPress={() => {
              setConfirming(false);
              setError(null);
              disconnect.mutate(connection.id, {
                onError: () =>
                  setError(
                    t('agents:CONNECTIONS.DISCONNECT_FAILED', {
                      defaultValue: "It wasn't disconnected. Try again.",
                    })
                  ),
              });
            }}
          >
            {t('agents:CONNECTIONS.DISCONNECT', { defaultValue: 'Disconnect' })}
          </Button>
        </div>
      </Dialog>
    </li>
  );
}

export function ConnectionList() {
  const { t } = useI18n(['agents']);
  const connections = useConnections();
  if (connections.isLoading) {
    return (
      <div aria-busy="true" className="flex flex-col gap-2">
        <Skeleton variant="rectangular" />
        <Skeleton variant="rectangular" />
      </div>
    );
  }
  if (connections.isError) {
    return (
      <div className="flex items-center gap-2">
        <p role="alert">
          {t('agents:CONNECTIONS.LOAD_FAILED', { defaultValue: "Connections couldn't be loaded" })}
        </p>
        <Button size="sm" onPress={() => void connections.refetch()}>
          {t('agents:CONNECTIONS.RETRY', { defaultValue: 'Retry' })}
        </Button>
      </div>
    );
  }
  if (!connections.data?.length) {
    return (
      <p className="text-sm">
        {t('agents:CONNECTIONS.EMPTY', { defaultValue: 'No connected accounts' })}
      </p>
    );
  }
  return (
    <ul className="flex flex-col gap-2">
      {connections.data.map((c) => (
        <ConnectionRow key={c.id} connection={c} />
      ))}
    </ul>
  );
}
