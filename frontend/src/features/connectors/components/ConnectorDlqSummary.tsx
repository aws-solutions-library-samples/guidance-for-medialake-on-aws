/**
 * ConnectorDlqSummary Component
 *
 * Displays DLQ health status in the connector detail view.
 */

import { Spinner, Chip, Surface } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { clsx } from 'clsx';
import { useDlqSummary } from '../api';
import { BAND_STATUS_CLASSES, bandLabelKey, resolveBand } from '@/shared/types/health';

export interface ConnectorDlqSummaryProps {
  connectorId: string;
}

export function ConnectorDlqSummary({ connectorId }: ConnectorDlqSummaryProps) {
  const { t } = useI18n(['settings', 'common']);
  const { data: summary, isLoading } = useDlqSummary(connectorId);

  if (isLoading) {
    return (
      <div className="flex items-center justify-center p-4">
        <Spinner size="sm" />
      </div>
    );
  }

  if (!summary) {
    return null;
  }

  // resolveBand rather than a direct read: an unrecognised value lands on
  // `unknown`, so a backend that starts sending something new renders as "we do
  // not know" instead of silently taking the first branch.
  const band = resolveBand(summary.band);

  return (
    <Surface variant="card" className="p-4 space-y-3">
      <div className="flex items-center justify-between">
        <span className="text-sm font-medium text-text">{t('CONNECTORS.DLQ.TITLE')}</span>
        <Chip size="sm" className={clsx('px-2', BAND_STATUS_CLASSES[band])}>
          {t(`common:HEALTH.BAND.${bandLabelKey(band)}`)}
        </Chip>
      </div>

      <div className="grid grid-cols-2 gap-3">
        <div className="space-y-1">
          <span className="text-xs text-text-secondary">{t('CONNECTORS.DLQ.SQS_DEPTH')}</span>
          <p
            className={clsx(
              'text-lg font-semibold',
              summary.sqsDlqDepth > 0 ? 'text-status-warning-text' : 'text-text'
            )}
          >
            {summary.sqsDlqDepth}
          </p>
        </div>
        <div className="space-y-1">
          <span className="text-xs text-text-secondary">{t('CONNECTORS.DLQ.LAMBDA_DEPTH')}</span>
          <p
            className={clsx(
              'text-lg font-semibold',
              summary.lambdaDlqDepth > 0 ? 'text-status-warning-text' : 'text-text'
            )}
          >
            {summary.lambdaDlqDepth}
          </p>
        </div>
        <div className="space-y-1">
          <span className="text-xs text-text-secondary">{t('CONNECTORS.DLQ.HUMAN_REVIEW')}</span>
          <p
            className={clsx(
              'text-lg font-semibold',
              summary.humanReviewPending > 0 ? 'text-status-error-text' : 'text-text'
            )}
          >
            {summary.humanReviewPending}
          </p>
        </div>
        <div className="space-y-1">
          <span className="text-xs text-text-secondary">{t('CONNECTORS.DLQ.LAST_24H')}</span>
          <p
            className={clsx(
              'text-lg font-semibold',
              summary.last24hFailed > 0 ? 'text-status-warning-text' : 'text-text'
            )}
          >
            {summary.last24hFailed}
          </p>
        </div>
      </div>
    </Surface>
  );
}
