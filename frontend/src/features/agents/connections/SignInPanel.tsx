/**
 * SignInPanel: what the sign-in flow shows, shared by the
 * chat's SignInCard (`media.consent`) and the Reconnect action.
 */
import { useState } from 'react';
import { useI18n } from '@/i18n';
import { api } from '@/shared/api';
import { Button, Spinner } from '@/shared/components/ui/primitives';
import type { FlowState } from './useSignInFlow';

export function SignInPanel({
  state,
  provider,
  onRetry,
  onCancel,
}: {
  state: FlowState;
  provider: string;
  onRetry: () => void;
  onCancel: () => void;
}) {
  const { t } = useI18n(['agents']);
  const [deciding, setDeciding] = useState(false);
  const [decisionError, setDecisionError] = useState<string | null>(null);

  if (state.phase === 'idle') return null;
  if (state.phase === 'starting') {
    return (
      <p role="status" className="flex items-center gap-2 text-sm">
        <Spinner size="sm" />
        {t('agents:CONNECTIONS.STARTING', { defaultValue: 'Preparing sign-in…' })}
      </p>
    );
  }
  if (state.phase === 'approval') {
    const actionId = state.attempt.approvalActionId ?? '';
    const decide = async (decision: 'approve' | 'reject') => {
      setDeciding(true);
      setDecisionError(null);
      try {
        await api.post(
          `agents/actions/${encodeURIComponent(actionId)}/decision`,
          { decision },
          { headers: { 'Idempotency-Key': crypto.randomUUID() } }
        );
      } catch {
        setDecisionError(
          t('agents:CONNECTIONS.DECISION_FAILED', {
            defaultValue: "The decision wasn't saved. Try again.",
          })
        );
      } finally {
        setDeciding(false);
      }
    };
    return (
      <div className="flex flex-col gap-2 text-sm">
        <p>
          {t('agents:CONNECTIONS.SCOPE_APPROVAL', {
            defaultValue: '{{provider}} asks for new access. Allow it before you sign in?',
            provider,
          })}
        </p>
        <div className="flex gap-2">
          <Button size="sm" isDisabled={deciding} onPress={() => void decide('approve')}>
            {t('agents:CONNECTIONS.ALLOW', { defaultValue: 'Allow' })}
          </Button>
          <Button
            size="sm"
            variant="ghost"
            isDisabled={deciding}
            onPress={() => void decide('reject')}
          >
            {t('agents:CONNECTIONS.DENY', { defaultValue: 'Deny' })}
          </Button>
        </div>
        {decisionError && <p role="alert">{decisionError}</p>}
      </div>
    );
  }
  if (state.phase === 'waiting') {
    return (
      <div className="flex flex-col gap-2 text-sm">
        <p role="status" className="flex items-center gap-2">
          <Spinner size="sm" />
          {t('agents:CONNECTIONS.WAITING', {
            defaultValue: 'Waiting for you to finish signing in…',
          })}
        </p>
        <div className="flex gap-2">
          {state.attempt.authorizationUrl && (
            <a
              href={state.attempt.authorizationUrl}
              target="_blank"
              rel="noopener noreferrer"
              className="underline"
            >
              {t('agents:CONNECTIONS.OPEN_SIGN_IN', { defaultValue: 'Open sign-in' })}
            </a>
          )}
          <Button size="sm" variant="ghost" onPress={onCancel}>
            {t('agents:CONNECTIONS.CANCEL', { defaultValue: 'Cancel' })}
          </Button>
        </div>
      </div>
    );
  }
  if (state.phase === 'completed') {
    return (
      <p role="status" className="text-sm">
        {t('agents:CONNECTIONS.CONNECTED_TO', {
          defaultValue: 'Connected to {{provider}}',
          provider,
        })}
      </p>
    );
  }
  const reasons: Record<string, string> = {
    expired: t('agents:CONNECTIONS.EXPIRED', {
      defaultValue: 'The sign-in took too long.',
    }),
    rejected: t('agents:CONNECTIONS.REJECTED', { defaultValue: 'The new access was denied.' }),
    'actor-mismatch': t('agents:CONNECTIONS.ACTOR_MISMATCH', {
      defaultValue: 'Sign in as the same user who started this.',
    }),
    error: t('agents:CONNECTIONS.FAILED', { defaultValue: "Sign-in couldn't start." }),
  };
  return (
    <div className="flex flex-col gap-2 text-sm">
      <p role="alert">{reasons[state.reason]}</p>
      <Button size="sm" onPress={onRetry}>
        {t('agents:CONNECTIONS.TRY_AGAIN', { defaultValue: 'Try again' })}
      </Button>
    </div>
  );
}
