/**
 * ConnectorLiveBadge — "live paused" affordance for the connectors surface.
 *
 * Renders the degrade indicator when the layout-owned realtime
 * subscription (see connectors.tsx / useConnectorQueueLive) is not delivering:
 * the gauges are on the 30s fallback poll instead of ~1s live frames. Renders
 * nothing while live or when mounted outside the provider.
 */

import { WifiOff } from 'lucide-react';
import { Chip } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useConnectorLive } from '../hooks/useConnectorQueueLive';

export function ConnectorLiveBadge() {
  const { t } = useI18n('settings');
  const live = useConnectorLive();

  if (!live?.showPausedIndicator) return null;

  return (
    <Chip
      size="sm"
      role="status"
      className="gap-1 bg-status-warning-bg text-status-warning-text"
      data-testid="connector-live-paused"
    >
      <WifiOff className="w-3.5 h-3.5" aria-hidden="true" />
      {t('CONNECTORS.LIVE_PAUSED')}
    </Chip>
  );
}
