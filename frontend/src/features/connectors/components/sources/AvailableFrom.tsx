/**
 * "Available from {time}": where the store's media for a watched source now begins (it
 * only moves later, as the store deletes old media). Renders nothing when the connector
 * does not report it.
 */

import { useI18n } from '@/i18n';
import { nsToEpochMs } from './sourceTime';

export function AvailableFrom({ ns }: { ns: string | null | undefined }) {
  const { t } = useI18n(['settings']);
  const epochMs = nsToEpochMs(ns);
  if (epochMs == null) return null;
  const time = new Date(epochMs).toLocaleString();
  return (
    <p className="text-[11px] text-text-secondary" data-testid="connector-source-available-from">
      {t('CONNECTORS.SOURCES.AVAILABLE_FROM', { time })}
    </p>
  );
}
