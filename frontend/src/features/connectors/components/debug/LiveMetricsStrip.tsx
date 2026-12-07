/**
 * LiveMetricsStrip — inline live metrics for the Debug Console.
 *
 * A compact strip reusing the metrics gateway: the most recent value per series over a
 * short window (objects, errors, queue backlog, oldest-message age). Distinguishes a measured
 * zero from no-recent-activity (no datapoints).
 */

import { Spinner, Surface } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useConnectorMetrics } from '../../api';
import { latestValue } from './tone';

// A p95 series comes back from CloudWatch interpolated (810.8236900014592), so the
// strip rounds every value to one decimal rather than printing it as stored.
const valueFormat = new Intl.NumberFormat(undefined, { maximumFractionDigits: 1 });

export interface LiveMetricsStripProps {
  connectorId: string;
}

export function LiveMetricsStrip({ connectorId }: LiveMetricsStripProps) {
  const { t } = useI18n(['settings']);
  const { data, isLoading } = useConnectorMetrics(connectorId, '1h');

  if (isLoading) {
    return (
      <Surface variant="card" className="flex justify-center p-4">
        <Spinner size="sm" />
      </Surface>
    );
  }

  const series = data?.series ?? [];

  return (
    <Surface variant="card" className="p-4">
      <div className="grid grid-cols-2 gap-4 sm:grid-cols-4">
        {series.map((s) => {
          const value = latestValue(s);
          return (
            <div key={s.metric} className="space-y-1">
              <p className="text-xs text-text-secondary">{s.label}</p>
              <p className="text-lg font-semibold text-text">
                {value == null ? (
                  <span className="text-text-tertiary">
                    {t('CONNECTORS.DEBUG.METRICS.NO_ACTIVITY')}
                  </span>
                ) : (
                  `${valueFormat.format(value)}${s.unit && s.unit !== 'Count' ? ` ${s.unit}` : ''}`
                )}
              </p>
            </div>
          );
        })}
        {series.length === 0 ? (
          <p className="col-span-full text-center text-sm text-text-secondary">
            {t('CONNECTORS.DEBUG.METRICS.EMPTY')}
          </p>
        ) : null}
      </div>
    </Surface>
  );
}
