/**
 * CopiesOverview: what a landing connector has copied, for every connector whose
 * declaration has a `landingBucket`.
 *
 * It reads only the `copies` block of the worker's `stats` answer and the connector's own
 * fields (`landingBucket`, `sourceStorage`), never a type name. A type's own sections
 * follow it on the page.
 */
import clsx from 'clsx';
import { AlertTriangle } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button, Spinner, Surface } from '@/shared/components/ui/primitives';
import { formatBytes } from '@/features/downloads/utils/format';
import { useConnectorStats } from '../api/stats';
import { parseCopiesStats } from '../model/copiesStats';
import type { Connector } from '../types';
import { When } from './When';

export type CopiesOverviewConnector = Pick<
  Connector,
  'connectorId' | 'status' | 'landingBucket' | 'sourceStorage'
>;

function Tile({
  label,
  value,
  tone = 'neutral',
  testId,
}: {
  label: string;
  value: string;
  tone?: 'neutral' | 'error';
  testId: string;
}) {
  return (
    <Surface variant="raised" className="p-4" data-testid={testId}>
      <p className="text-xs text-text-secondary">{label}</p>
      <p
        className={clsx(
          'mt-1 text-2xl font-bold',
          tone === 'error' ? 'text-status-error-text' : 'text-text'
        )}
      >
        {value}
      </p>
    </Surface>
  );
}

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex items-start justify-between gap-4 text-sm">
      <span className="text-text-secondary">{label}</span>
      <span className="min-w-0 break-all text-right text-text">{children}</span>
    </div>
  );
}

export function CopiesOverview({ connector }: { connector: CopiesOverviewConnector }) {
  const { t } = useI18n(['settings', 'common']);
  // A connector still waiting for its setup has no worker answer to read yet.
  const waiting = connector.status === 'awaiting_setup';
  const { data, isLoading, isError, refetch } = useConnectorStats(
    waiting ? undefined : connector.connectorId
  );
  const copies = waiting ? null : parseCopiesStats(data);
  const none = t('CONNECTORS.COPIES.NEVER');
  const count = (n: number) => n.toLocaleString();
  const bucket = connector.landingBucket;
  const source = connector.sourceStorage;
  const sourceText = source
    ? [source.provider, source.bucket, source.account].filter(Boolean).join(' · ')
    : '';

  return (
    <div className="space-y-4" data-testid="copies-overview">
      <div>
        <h3 className="text-sm font-medium text-text">{t('CONNECTORS.COPIES.TITLE')}</h3>
        <p className="text-xs text-text-secondary">{t('CONNECTORS.COPIES.DESC')}</p>
      </div>

      {waiting && (
        <p className="text-sm text-text-secondary" data-testid="copies-not-started">
          {t('CONNECTORS.COPIES.NOT_STARTED')}
        </p>
      )}
      {!waiting && isLoading && (
        <div className="flex justify-center py-4">
          <Spinner />
        </div>
      )}
      {!waiting && !isLoading && !copies && (
        <Surface
          variant="raised"
          className="flex items-center justify-between gap-3 p-4"
          role="alert"
          data-testid="copies-unavailable"
        >
          <span className="flex items-center gap-2 text-sm text-status-error-text">
            <AlertTriangle className="h-4 w-4" aria-hidden="true" />
            {isError ? t('CONNECTORS.COPIES.LOAD_FAILED') : t('CONNECTORS.COPIES.UNREADABLE')}
          </span>
          <Button size="sm" variant="ghost" onPress={() => void refetch()}>
            {t('common:ACTIONS.RETRY')}
          </Button>
        </Surface>
      )}

      {copies && (
        <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
          <Tile
            testId="copies-copied"
            label={t('CONNECTORS.COPIES.COPIED')}
            value={count(copies.copied)}
          />
          <Tile
            testId="copies-waiting"
            label={t('CONNECTORS.COPIES.WAITING')}
            value={count(copies.waiting)}
          />
          <Tile
            testId="copies-failed"
            label={t('CONNECTORS.COPIES.FAILED')}
            value={count(copies.failed)}
            tone={copies.failed > 0 ? 'error' : 'neutral'}
          />
          {copies.bytesCopied !== null && (
            <Tile
              testId="copies-bytes"
              label={t('CONNECTORS.COPIES.BYTES_COPIED')}
              value={formatBytes(copies.bytesCopied)}
            />
          )}
        </div>
      )}

      <Surface variant="raised" className="space-y-2 p-4" data-testid="copies-details">
        {copies && (
          <>
            <Row label={t('CONNECTORS.COPIES.LAST_EVENT')}>
              <span data-testid="copies-last-event">
                <When iso={copies.lastEventAt} empty={none} absolute />
              </span>
            </Row>
            <Row label={t('CONNECTORS.COPIES.LAST_FULL_CHECK')}>
              <span data-testid="copies-last-full-check">
                <When iso={copies.lastFullCheckAt} empty={none} absolute />
              </span>
            </Row>
          </>
        )}
        <Row label={t('CONNECTORS.COPIES.LANDING_BUCKET')}>
          <span className="font-mono text-xs" data-testid="copies-bucket">
            {bucket?.name || t('CONNECTORS.COPIES.NOT_KNOWN')}
          </span>
        </Row>
        {bucket?.region && (
          <Row label={t('CONNECTORS.COPIES.REGION')}>
            <span className="font-mono text-xs" data-testid="copies-region">
              {bucket.region}
            </span>
          </Row>
        )}
        {sourceText && (
          <Row label={t('CONNECTORS.COPIES.SOURCE')}>
            <span data-testid="copies-source">{sourceText}</span>
          </Row>
        )}
      </Surface>
    </div>
  );
}
