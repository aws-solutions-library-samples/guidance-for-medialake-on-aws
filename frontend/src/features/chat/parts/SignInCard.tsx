/**
 * SignInCard (`media.consent`).
 *
 * The run paused because a tool needs the user's account. "Not now" leaves the
 * run paused and calls nothing. Connect reconnects the connection with a new
 * key and runs the shared sign-in flow; on completion the run resumes with
 * kind `authorization` and the runtime retries the call.
 */
import { useState } from 'react';
import { useAgUiSubmitInterruptResponses } from '@assistant-ui/react-ag-ui';
import { useI18n } from '@/i18n';
import { Button, Surface } from '@/shared/components/ui/primitives';
import { reconnect, startConnection } from '@/features/agents/connections/connectionsApi';
import { SignInPanel } from '@/features/agents/connections/SignInPanel';
import { useSignInFlow } from '@/features/agents/connections/useSignInFlow';
import type { PartProps } from './partRegistry';

const asString = (v: unknown): string => (typeof v === 'string' ? v : '');

function useResume() {
  try {
    return useAgUiSubmitInterruptResponses();
  } catch {
    return async () => undefined;
  }
}

export function SignInCard({ part }: PartProps) {
  const { t } = useI18n(['chat']);
  const resume = useResume();
  const provider =
    asString(part.payload.provider) || t('chat:CONSENT.PROVIDER', { defaultValue: 'the service' });
  const connectionId = asString(part.payload.connectionId);
  const serverId = asString(part.payload.serverId);
  const interruptId = asString(part.payload.interruptId);
  const scopes = Array.isArray(part.payload.scopes)
    ? (part.payload.scopes as unknown[]).map(String)
    : [];
  const [dismissed, setDismissed] = useState(false);
  const flow = useSignInFlow(() => {
    if (interruptId) {
      void resume([{ interruptId, status: 'resolved', payload: { kind: 'authorization' } }]);
    }
  });

  const connect = () =>
    void flow.begin(() => (connectionId ? reconnect(connectionId) : startConnection(serverId)));

  return (
    <Surface
      className="flex flex-col gap-2 p-3"
      role="group"
      aria-label={t('chat:CONSENT.LABEL', { defaultValue: 'Sign-in needed' })}
    >
      <p className="text-sm font-medium">
        {t('chat:CONSENT.TITLE', {
          defaultValue: 'Connect your {{provider}} account to continue',
          provider,
        })}
      </p>
      {scopes.length > 0 && (
        <p className="text-xs opacity-70">
          {t('chat:CONSENT.ACCESS', {
            defaultValue: 'Access asked for: {{scopes}}',
            scopes: scopes.join(', '),
          })}
        </p>
      )}
      {flow.state.phase === 'idle' && !dismissed && (
        <div className="flex gap-2">
          <Button size="sm" variant="primary" onPress={connect}>
            {t('chat:CONSENT.CONNECT', { defaultValue: 'Connect' })}
          </Button>
          <Button size="sm" variant="ghost" onPress={() => setDismissed(true)}>
            {t('chat:CONSENT.NOT_NOW', { defaultValue: 'Not now' })}
          </Button>
        </div>
      )}
      {flow.state.phase === 'idle' && dismissed && (
        <p className="text-xs opacity-70">
          {t('chat:CONSENT.PAUSED', { defaultValue: 'The answer waits until you connect.' })}{' '}
          <button type="button" className="underline" onClick={() => setDismissed(false)}>
            {t('chat:CONSENT.CONNECT', { defaultValue: 'Connect' })}
          </button>
        </p>
      )}
      <SignInPanel
        state={flow.state}
        provider={provider}
        onRetry={connect}
        onCancel={flow.cancel}
      />
    </Surface>
  );
}
