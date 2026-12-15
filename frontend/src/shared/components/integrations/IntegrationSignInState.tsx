/**
 * IntegrationSignInState: whether an OAuth integration is signed in, and the action
 * that signs it in (or in again, once the provider refused its refresh token).
 *
 * Shown under a picked integration and on a connector whose sign-in was lost. It renders
 * nothing for an integration that does not sign in through the provider. Sign-in opens
 * in a new tab by default so the form the person is on is kept; the state refreshes when
 * the person comes back to this tab.
 */
import { useEffect } from 'react';
import { LogIn, RefreshCw } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Badge, Button } from '@/shared/components/ui/primitives';
import { toast } from '@/shared/toast';
import { useIntegration } from '@/features/integrations/api';
import { useIntegrationSignIn } from '@/features/integrations/useIntegrationSignIn';

export interface IntegrationSignInStateProps {
  integrationId: string;
  /** Open the provider's sign-in in a new tab (default), or take over this one. */
  inNewTab?: boolean;
}

export function IntegrationSignInState({
  integrationId,
  inNewTab = true,
}: IntegrationSignInStateProps) {
  const { t } = useI18n('integrations');
  const { data: integration, refetch, isFetching } = useIntegration(integrationId);
  const { signIn, isPending } = useIntegrationSignIn();

  // Back from the provider's tab: read the state again.
  useEffect(() => {
    const onFocus = () => void refetch();
    window.addEventListener('focus', onFocus);
    return () => window.removeEventListener('focus', onFocus);
  }, [refetch]);

  if (!integration || integration.authMethod !== 'oauth2_authorization_code') return null;

  const status = integration.oauthState?.authorizationStatus;
  const connected = status === 'authorized';
  const lost = !!status && status !== 'authorized' && status !== 'pending';
  const login = integration.oauthState?.account?.login;

  return (
    <div className="flex flex-wrap items-center gap-2 pt-1" data-testid="integration-sign-in-state">
      <Badge variant={connected ? 'success' : lost ? 'danger' : 'warning'}>
        {connected
          ? login
            ? t('DETAIL.CONNECTED_AS', { login })
            : t('DETAIL.CONNECTED')
          : lost
            ? t('DETAIL.AUTHORIZATION_LOST')
            : t('DETAIL.NOT_CONNECTED')}
      </Badge>
      {!connected && (
        <Button
          size="sm"
          variant="primary"
          isDisabled={isPending}
          onPress={() =>
            signIn(integrationId, {
              inNewTab,
              onError: () => toast.error(t('ERRORS.CONNECT_FAILED')),
            })
          }
        >
          <LogIn className="w-4 h-4 mr-1" aria-hidden="true" />
          {lost ? t('ACTIONS.RECONNECT') : t('ACTIONS.CONNECT')}
        </Button>
      )}
      {!connected && inNewTab && (
        <Button
          size="sm"
          variant="ghost"
          isDisabled={isFetching}
          onPress={() => void refetch()}
          aria-label={t('ACTIONS.CHECK_SIGN_IN')}
        >
          <RefreshCw className="w-4 h-4 mr-1" aria-hidden="true" />
          {t('ACTIONS.CHECK_SIGN_IN')}
        </Button>
      )}
    </div>
  );
}
