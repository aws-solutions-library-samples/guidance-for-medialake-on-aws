/**
 * ConnectorsNavBadge — ambient fleet rollup badge for the nav rail.
 *
 * Counts connectors in the `degraded` or `error` band, off the same cached connectors
 * list the page already loads. It used to read the retired fleet-wide DLQ aggregate,
 * which opened every connector's dead-letter queue on a 30-second interval to produce
 * one number for a nav badge. Renders nothing when the fleet is clear, and is never
 * colour-only — an icon and a count accompany the colour.
 */

import { AlertTriangle } from 'lucide-react';
import { useI18n } from '@/i18n';
import { useConnectors } from '@/features/connectors/api';
import { useFleetHealth } from '@/features/connectors/hooks/useFleetHealth';
import type { Connector } from '@/features/connectors/types';

export function ConnectorsNavBadge() {
  const { t } = useI18n('settings');
  const { data } = useConnectors();
  const { attention } = useFleetHealth((data ?? []) as Connector[]);

  if (attention <= 0) return null;

  return (
    <span
      className="mt-0.5 inline-flex items-center gap-0.5 rounded-full bg-status-warning-bg px-1.5 py-px text-[0.55rem] font-medium text-status-warning-text"
      title={t('CONNECTORS.HEALTH_ROLLUP.NAV_BADGE', { count: attention })}
    >
      <AlertTriangle className="w-2.5 h-2.5" aria-hidden="true" />
      {attention}
    </span>
  );
}
