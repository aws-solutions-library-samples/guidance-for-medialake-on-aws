/**
 * ConnectorSyncHistory Component
 *
 * Displays sync history and trigger sync action.
 */

import { Spinner, Button, Chip, Surface } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { RefreshCw } from 'lucide-react';
import { clsx } from 'clsx';
import { formatRelativeTime } from '@/features/asset-detail/utils/metadata-formatters';
import { useSyncHistory, useTriggerSync } from '../api';
import type { SyncStatus } from '../types';

export interface ConnectorSyncHistoryProps {
  connectorId: string;
  connectorStatus: string;
}

const statusColors: Record<SyncStatus, string> = {
  pending: 'bg-surface-variant text-text-secondary',
  discovering: 'bg-status-info-bg text-status-info-text',
  processing: 'bg-status-info-bg text-status-info-text',
  running: 'bg-status-info-bg text-status-info-text',
  completed: 'bg-status-success-bg text-status-success-text',
  failed: 'bg-status-error-bg text-status-error-text',
  cancelled: 'bg-surface-variant text-text-secondary',
};

export function ConnectorSyncHistory({ connectorId, connectorStatus }: ConnectorSyncHistoryProps) {
  const { t } = useI18n(['settings', 'common']);
  const { data: history, isLoading } = useSyncHistory(connectorId);
  const triggerSync = useTriggerSync();

  const canSync = connectorStatus === 'active';

  const handleSync = () => {
    triggerSync.mutate({ connectorId, mode: 'copy' });
  };

  return (
    <Surface variant="card" className="p-4 space-y-3">
      <div className="flex items-center justify-between">
        <span className="text-sm font-medium text-text">{t('CONNECTORS.SYNC_HISTORY')}</span>
        <Button
          size="sm"
          variant="ghost"
          onPress={handleSync}
          isPending={triggerSync.isPending}
          isDisabled={!canSync || triggerSync.isPending}
        >
          <RefreshCw className="w-4 h-4 mr-1" />
          {t('CONNECTORS.SYNC_TRIGGER')}
        </Button>
      </div>

      {isLoading && (
        <div className="flex items-center justify-center p-4">
          <Spinner size="sm" />
        </div>
      )}

      {!isLoading && (!history || history.length === 0) && (
        <p className="text-sm text-text-secondary py-2">{t('CONNECTORS.EMPTY_TITLE')}</p>
      )}

      {history && history.length > 0 && (
        <div className="space-y-2">
          {history.slice(0, 10).map((entry) => (
            <div
              key={entry.syncId}
              className={clsx('flex items-center justify-between p-2 rounded-lg', 'bg-surface-bg')}
            >
              <div className="flex items-center gap-2">
                <Chip
                  size="sm"
                  className={statusColors[entry.status] || 'bg-surface text-text-secondary'}
                >
                  {t(`CONNECTORS.SYNC_${entry.status.toUpperCase()}`)}
                </Chip>
                <span className="text-xs text-text-secondary">
                  {t(`CONNECTORS.SYNC_${entry.type.toUpperCase()}`)}
                </span>
              </div>
              <div className="text-xs text-text-secondary">
                {formatRelativeTime(new Date(entry.startedAt).getTime())}
              </div>
            </div>
          ))}
        </div>
      )}
    </Surface>
  );
}
