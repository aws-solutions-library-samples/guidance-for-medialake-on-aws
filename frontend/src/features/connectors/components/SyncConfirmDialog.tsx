/**
 * SyncConfirmDialog — confirm a manual full sync before it starts.
 *
 * A manual sync lists every object in the connector's scope and ingests the ones
 * the catalog does not hold, and every new object runs its pipelines. On a
 * production-size bucket that is a long, billable operation, and the card started
 * it on one click. The dialog states the scope (bucket and prefix, and the object
 * count when one is known) before anything is requested.
 */

import { useI18n } from '@/i18n';
import { Button, Dialog } from '@/shared/components/ui/primitives';
import type { Connector } from '../types';
import { syncEngine } from '../model/sync';

export interface SyncConfirmDialogProps {
  connector: Pick<Connector, 'name' | 'config' | 'objectCount' | 'capabilities'>;
  isOpen: boolean;
  onClose: () => void;
  /** Starts the sync. The dialog closes itself first. */
  onConfirm: () => void;
}

export function SyncConfirmDialog({
  connector,
  isOpen,
  onClose,
  onConfirm,
}: SyncConfirmDialogProps) {
  const { t } = useI18n(['settings', 'common']);
  // The scope is what the connector's declared settings name: a bucket and its prefix.
  const bucketName = String(connector.config?.bucketName ?? '');
  const prefix = String(connector.config?.prefix ?? '').replace(/^\/+/, '');
  const scope = `s3://${bucketName}/${prefix}`;
  const objectCount = connector.objectCount ?? 0;
  // A type that runs its own sync walks the remote system, not a bucket: no bucket scope.
  const ownWorker = syncEngine(connector) === 'worker';

  const handleConfirm = () => {
    onClose();
    onConfirm();
  };

  return (
    <Dialog
      isOpen={isOpen}
      onClose={onClose}
      size="md"
      aria-label={t('CONNECTORS.SYNC_CONFIRM.TITLE', { name: connector.name })}
    >
      <h2 className="text-lg font-semibold text-text mb-2">
        {t('CONNECTORS.SYNC_CONFIRM.TITLE', { name: connector.name })}
      </h2>
      <p className="text-sm text-text-secondary mb-3">
        {ownWorker
          ? t('CONNECTORS.SYNC_CONFIRM.WORKER_DESCRIPTION')
          : t('CONNECTORS.SYNC_CONFIRM.DESCRIPTION')}
      </p>
      <dl className="space-y-1 text-sm mb-3">
        {!ownWorker && (
          <div className="flex gap-2">
            <dt className="text-text-secondary">{t('CONNECTORS.SYNC_CONFIRM.SCOPE')}</dt>
            <dd className="font-mono text-text break-all" data-testid="sync-confirm-scope">
              {scope}
            </dd>
          </div>
        )}
        {objectCount > 0 && (
          <div className="flex gap-2">
            <dt className="text-text-secondary">{t('CONNECTORS.SYNC_CONFIRM.KNOWN_OBJECTS')}</dt>
            <dd className="text-text">{objectCount.toLocaleString()}</dd>
          </div>
        )}
      </dl>
      <p className="text-xs text-text-secondary p-3 rounded-lg bg-status-warning-bg">
        {ownWorker
          ? t('CONNECTORS.SYNC_CONFIRM.WORKER_WARNING')
          : t('CONNECTORS.SYNC_CONFIRM.PIPELINES_WARNING')}
      </p>
      <div className="flex justify-end gap-2 mt-6">
        <Button variant="ghost" onPress={onClose}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button variant="primary" onPress={handleConfirm} data-testid="confirm-connector-sync">
          {t('CONNECTORS.SYNC_CONFIRM.CONFIRM')}
        </Button>
      </div>
    </Dialog>
  );
}
