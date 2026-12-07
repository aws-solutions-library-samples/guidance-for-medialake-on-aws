/**
 * How many sources a connector watches, and how many of them are live — the card's
 * summary for a connector that declares `sources`. Its own component so the query only
 * exists for such a connector.
 */

import { useI18n } from '@/i18n';
import { formatNumber } from '@/shared/utils';
import { useConnectorSources } from '../../api/sources';

export function WatchedSourceCount({ connectorId }: { connectorId: string }) {
  const { t } = useI18n(['settings']);
  // The card does not poll: the detail page is where a source is followed.
  const { data: sources } = useConnectorSources(connectorId, { poll: false });
  const total = sources?.length;
  const live = sources?.filter((source) => source.liveness === 'live').length ?? 0;

  return (
    <div data-testid="connector-card-sources">
      <span className="text-[11px] font-semibold uppercase tracking-wider text-text-secondary">
        {t('CONNECTORS.CARD.SOURCES')}
      </span>
      <p className="text-2xl font-bold text-text mt-0.5 tabular-nums">
        {total === undefined ? '—' : formatNumber(total)}
      </p>
      {live > 0 && (
        <p className="text-xs text-danger">{t('CONNECTORS.CARD.SOURCES_LIVE', { count: live })}</p>
      )}
    </div>
  );
}
