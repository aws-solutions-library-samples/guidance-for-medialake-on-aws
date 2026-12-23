/**
 * ConnectorCountPanel — what is in the source, before the first copy.
 *
 * Shown on an active connector that has a landing bucket and whose first copy has not
 * started. It reads the newest `count` sync (objects and total size; nothing is copied by
 * a count). The platform starts the first count itself when the setup check passes, so a
 * count that is running or finished is shown as it is and the button reads "Count again".
 * Only when no count exists (an older connector, a failed start, a type without a setup)
 * does the panel say so and the button read "Count objects". It also says that the
 * customer's cloud provider bills them for data leaving it, and offers Start copy, which
 * asks for a confirmation that repeats the object count and size. After the first copy
 * has started the connector's `firstCopyStartedAt` is set and the page no longer renders
 * this panel.
 *
 * Generic: it follows `landingBucket` and `firstCopyStartedAt`, never a connector type.
 */

import { useState } from 'react';
import { AlertTriangle, DatabaseZap, Play, RefreshCw } from 'lucide-react';
import { useI18n } from '@/i18n';
import { PermissionGate } from '@/authorization';
import { Button, Dialog, Spinner, Surface, toast } from '@/shared/components/ui/primitives';
import { formatBytes, formatNumber } from '@/shared/utils';
import { logger } from '@/utils/logger';
import { useSyncHistory, useTriggerSync } from '../api';
import { provisioningRefusalKey } from '../model/provisioning';
import { countTotals, isUsableCount, latestSyncOfMode } from '../model/setup';
import type { Connector } from '../types';

export interface ConnectorCountPanelProps {
  connector: Connector;
  /** Called with the sync id of a count or a copy that was just started. */
  onSyncStarted?: (syncId: string) => void;
}

export function ConnectorCountPanel({ connector, onSyncStarted }: ConnectorCountPanelProps) {
  const { t } = useI18n(['settings', 'common']);
  const connectorId = connector.connectorId;
  const { data: history, isLoading } = useSyncHistory(connectorId);
  const trigger = useTriggerSync();
  const [confirmOpen, setConfirmOpen] = useState(false);

  const count = latestSyncOfMode(history, 'count');
  const counting = count?.status === 'running';
  const countFailed = count?.status === 'failed' || count?.status === 'cancelled';
  const usable = isUsableCount(count);
  const totals = countTotals(count);
  // A sync holds the lock: a second request would only be refused.
  const busy = connector.status === 'syncing' || trigger.isPending;

  const objectsText = totals.objects === null ? '' : formatNumber(totals.objects);
  const sizeText = totals.bytes === null ? null : formatBytes(totals.bytes);

  const start = (mode: 'count' | 'copy') => {
    trigger.mutate(
      { connectorId, mode },
      {
        onSuccess: (data) => {
          if (data?.syncId) onSyncStarted?.(data.syncId);
          toast.success(
            t(mode === 'copy' ? 'CONNECTORS.COUNT.COPY_STARTED' : 'CONNECTORS.COUNT.COUNT_STARTED')
          );
        },
        onError: (err) => {
          logger.error('[ConnectorCountPanel] Sync failed to start', { mode, error: err });
          toast.error(
            t(
              provisioningRefusalKey(
                err,
                mode === 'copy'
                  ? 'CONNECTORS.COUNT.COPY_FAILED_TO_START'
                  : 'CONNECTORS.COUNT.COUNT_FAILED_TO_START'
              )
            )
          );
        },
      }
    );
  };

  const confirmCopy = () => {
    setConfirmOpen(false);
    start('copy');
  };

  return (
    <Surface variant="card" className="space-y-4 p-6" data-testid="connector-count-panel">
      <div className="space-y-1">
        <h2 className="flex items-center gap-2 text-lg font-semibold text-text">
          <DatabaseZap className="h-5 w-5 text-text-secondary" aria-hidden="true" />
          {t('CONNECTORS.COUNT.TITLE')}
        </h2>
        <p className="text-sm text-text-secondary">{t('CONNECTORS.COUNT.DESC')}</p>
      </div>

      {isLoading && (
        <div className="flex items-center gap-2 text-sm text-text-secondary" role="status">
          <Spinner size="sm" />
        </div>
      )}

      {!isLoading && counting && (
        <div className="flex items-center gap-2 text-sm text-text" data-testid="count-running">
          <Spinner size="sm" />
          {t('CONNECTORS.COUNT.RUNNING')}
        </div>
      )}

      {!isLoading && !counting && usable && (
        <dl className="grid grid-cols-2 gap-4" data-testid="count-totals">
          <div>
            <dt className="text-xs text-text-secondary">{t('CONNECTORS.COUNT.OBJECTS')}</dt>
            <dd className="text-2xl font-bold tabular-nums text-text" data-testid="count-objects">
              {objectsText}
            </dd>
          </div>
          <div>
            <dt className="text-xs text-text-secondary">{t('CONNECTORS.COUNT.SIZE')}</dt>
            <dd className="text-2xl font-bold tabular-nums text-text" data-testid="count-size">
              {sizeText ?? t('CONNECTORS.COUNT.NOT_REPORTED')}
            </dd>
          </div>
        </dl>
      )}

      {!isLoading && !counting && !usable && !count && (
        <p className="text-sm text-text-secondary" data-testid="count-none-yet">
          {t('CONNECTORS.COUNT.NONE_YET')}
        </p>
      )}

      {!isLoading && !counting && countFailed && (
        <p
          role="alert"
          className="flex items-center gap-1.5 text-sm text-status-error-text"
          data-testid="count-failed"
        >
          <AlertTriangle className="h-4 w-4" aria-hidden="true" />
          {t('CONNECTORS.COUNT.FAILED')}
        </p>
      )}

      <p
        className="rounded-lg bg-status-warning-bg p-3 text-xs text-text-secondary"
        data-testid="count-billing"
      >
        {t('CONNECTORS.COUNT.BILLING')}
      </p>

      <PermissionGate action="sync" subject="Connector">
        <div className="flex flex-wrap items-center gap-3">
          <Button
            variant="outline"
            onPress={() => start('count')}
            isDisabled={busy || counting || isLoading}
            data-testid="count-start"
          >
            <RefreshCw className="mr-1.5 h-4 w-4" aria-hidden="true" />
            {count ? t('CONNECTORS.COUNT.RECOUNT') : t('CONNECTORS.COUNT.START_COUNT')}
          </Button>
          <Button
            onPress={() => setConfirmOpen(true)}
            isDisabled={busy || counting || !usable}
            data-testid="start-copy"
          >
            <Play className="mr-1.5 h-4 w-4" aria-hidden="true" />
            {t('CONNECTORS.COUNT.START_COPY')}
          </Button>
        </div>
        {!usable && !counting && (
          <p className="text-xs text-text-secondary" data-testid="start-copy-needs-count">
            {t('CONNECTORS.COUNT.COPY_NEEDS_COUNT')}
          </p>
        )}
      </PermissionGate>

      <Dialog
        isOpen={confirmOpen}
        onClose={() => setConfirmOpen(false)}
        size="md"
        aria-label={t('CONNECTORS.COUNT.CONFIRM_TITLE')}
      >
        <h2 className="mb-2 text-lg font-semibold text-text">
          {t('CONNECTORS.COUNT.CONFIRM_TITLE')}
        </h2>
        <p className="mb-3 text-sm text-text" data-testid="start-copy-confirm-body">
          {sizeText
            ? t('CONNECTORS.COUNT.CONFIRM_BODY', { objects: objectsText, size: sizeText })
            : t('CONNECTORS.COUNT.CONFIRM_BODY_NO_SIZE', { objects: objectsText })}
        </p>
        <p className="rounded-lg bg-status-warning-bg p-3 text-xs text-text-secondary">
          {t('CONNECTORS.COUNT.BILLING')}
        </p>
        <div className="mt-6 flex justify-end gap-2">
          <Button variant="ghost" onPress={() => setConfirmOpen(false)}>
            {t('common:ACTIONS.CANCEL')}
          </Button>
          <Button variant="primary" onPress={confirmCopy} data-testid="start-copy-confirm">
            {t('CONNECTORS.COUNT.CONFIRM_ACTION')}
          </Button>
        </div>
      </Dialog>
    </Surface>
  );
}
