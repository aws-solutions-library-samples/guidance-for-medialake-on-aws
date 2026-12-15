/**
 * ConnectorAuthorizationLost: shown on a connector whose integration needs a new
 * sign-in (`authorization.state: 'lost'`, health issue `integration_authorization_lost`).
 *
 * The connector cannot read the remote system until the integration is signed in
 * again, so the banner names that and offers the Reconnect action. Rendered nothing
 * while the sign-in is fine.
 */
import { AlertTriangle } from 'lucide-react';
import { useI18n } from '@/i18n';
import { IntegrationSignInState } from '@/shared/components/integrations/IntegrationSignInState';
import { formatRelativeTime } from '@/features/asset-detail/utils/metadata-formatters';
import type { ConnectorAuthorization } from '../types';

export interface ConnectorAuthorizationLostProps {
  authorization?: ConnectorAuthorization | null;
}

export function ConnectorAuthorizationLost({ authorization }: ConnectorAuthorizationLostProps) {
  const { t } = useI18n('settings');
  if (authorization?.state !== 'lost') return null;
  const since = authorization.at ? new Date(authorization.at).getTime() : NaN;
  return (
    <div
      role="alert"
      className="flex items-start gap-3 rounded-lg border border-danger/40 bg-danger/10 p-3"
      data-testid="connector-authorization-lost"
    >
      <AlertTriangle className="w-4 h-4 text-danger shrink-0 mt-0.5" aria-hidden="true" />
      <div className="min-w-0 space-y-1">
        <p className="text-sm font-medium text-danger">
          {t('CONNECTORS.AUTHORIZATION_LOST.TITLE')}
        </p>
        <p className="text-xs text-text-secondary">
          {t('CONNECTORS.AUTHORIZATION_LOST.DESCRIPTION')}
          {Number.isNaN(since)
            ? ''
            : ` ${t('CONNECTORS.AUTHORIZATION_LOST.SINCE', { when: formatRelativeTime(since) })}`}
        </p>
        {authorization.integrationId && (
          <IntegrationSignInState integrationId={authorization.integrationId} inNewTab={false} />
        )}
      </div>
    </div>
  );
}
