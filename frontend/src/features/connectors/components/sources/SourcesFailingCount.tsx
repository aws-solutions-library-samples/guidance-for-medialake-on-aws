/**
 * How many of a connector's watched sources failed their last observation — the list
 * card's failure number for a connector that declares `sources` (it has no dead-letter
 * queue to count). Shares {@link WatchedSourceCount}'s query, so the card reads the
 * sources once.
 */

import clsx from 'clsx';
import { useI18n } from '@/i18n';
import { formatNumber } from '@/shared/utils';
import { useConnectorSources } from '../../api/sources';
import { sourceCounts } from './sourceCounts';

export function SourcesFailingCount({ connectorId }: { connectorId: string }) {
  const { t } = useI18n(['settings']);
  const { data: sources } = useConnectorSources(connectorId, { poll: false });
  const failing = sources ? sourceCounts(sources).failing : undefined;
  const isFailing = (failing ?? 0) > 0;

  return (
    <div data-testid="connector-card-sources-failing">
      <span
        className={clsx(
          'text-[11px] font-semibold uppercase tracking-wider',
          isFailing ? 'text-danger' : 'text-text-secondary'
        )}
      >
        {t('CONNECTORS.CARD.SOURCES_FAILING')}
      </span>
      <p
        className={clsx(
          'text-2xl font-bold mt-0.5 tabular-nums',
          isFailing ? 'text-danger' : 'text-text'
        )}
      >
        {failing === undefined ? '—' : formatNumber(failing)}
      </p>
    </div>
  );
}
