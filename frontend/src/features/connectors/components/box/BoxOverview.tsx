/**
 * BoxOverview: the Box connector's own overview, under the health band.
 *
 * What the Box worker holds for this connector (`GET /connectors/{id}/stats`): how many
 * files it tracks and in which state, the bytes copied, the change check and the last full
 * walk. Beside them: the Box account it signs in as, where the copies go, the sync, and
 * the files whose copy failed. Chosen by the connector type's page (`model/typePages`).
 */
import { useState, type ReactNode } from 'react';
import { Link } from '@tanstack/react-router';
import clsx from 'clsx';
import { AlertTriangle, FolderOpen, RefreshCw } from 'lucide-react';
import { useI18n } from '@/i18n';
import { PermissionGate } from '@/authorization';
import { Button, Spinner, Surface, toast } from '@/shared/components/ui/primitives';
import { IntegrationSignInState } from '@/shared/components/integrations/IntegrationSignInState';
import { formatRelativeTime } from '@/features/asset-detail/utils/metadata-formatters';
import { formatBytes } from '@/features/downloads/utils/format';
import { useConnector } from '../../api';
import { useConnectorStats, useRetryAssetUpdates } from '../../api/stats';
import { parseBoxStats } from '../../model/boxStats';
import { durationParts } from '../sources/sourceStats';
import type { Connector, SyncHistoryEntry } from '../../types';
import { SyncFailures } from '../SyncFailures';

export interface BoxOverviewProps {
  connector: Connector;
  syncHistory: readonly SyncHistoryEntry[];
  /** Whether the connector can be synced now (it declares `sync` and is not syncing). */
  canSyncNow: boolean;
  onSyncNow: () => void;
  onOpenSources: () => void;
}

function Tile({
  label,
  value,
  tone = 'neutral',
  testId,
  hint,
}: {
  label: string;
  value: ReactNode;
  tone?: 'neutral' | 'error';
  testId: string;
  hint?: string;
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
      {hint && <p className="mt-0.5 text-[11px] text-text-secondary">{hint}</p>}
    </Surface>
  );
}

function Row({ label, children }: { label: string; children: ReactNode }) {
  return (
    <div className="flex items-start justify-between gap-4 text-sm">
      <span className="text-text-secondary">{label}</span>
      <span className="min-w-0 break-all text-right text-text">{children}</span>
    </div>
  );
}

function When({ iso, empty }: { iso: string | null; empty: string }) {
  const ms = iso ? Date.parse(iso) : NaN;
  if (Number.isNaN(ms)) return <span className="text-text-secondary">{empty}</span>;
  return <span title={new Date(ms).toLocaleString()}>{formatRelativeTime(ms)}</span>;
}

export function BoxOverview({
  connector,
  syncHistory,
  canSyncNow,
  onSyncNow,
  onOpenSources,
}: BoxOverviewProps) {
  const { t } = useI18n(['settings', 'common']);
  const { data, isLoading, isError, refetch } = useConnectorStats(connector.connectorId);
  const stats = parseBoxStats(data);
  const destinationId =
    stats?.destination.connectorId || String(connector.config?.destinationConnectorId ?? '');
  const { data: destination } = useConnector(destinationId);
  const integrationId = String(connector.config?.integrationId ?? '');
  const retryAssetUpdates = useRetryAssetUpdates(connector.connectorId);
  // After a run that left more to do, the button offers to run again.
  const [moreToRetry, setMoreToRetry] = useState(false);
  const lastFailed = syncHistory.find((entry) => (entry.stats?.errors ?? 0) > 0);
  const lastSync = syncHistory[0];

  const duration = (seconds: number) => {
    const { value, unit } = durationParts(seconds);
    return t(`CONNECTORS.SOURCES.DURATION.${unit}`, { value });
  };
  const count = (n: number) => n.toLocaleString();
  const none = t('CONNECTORS.BOX.OVERVIEW.NEVER');
  const handleRetryAssetUpdates = () =>
    retryAssetUpdates.mutate(undefined, {
      onSuccess: (result) => {
        setMoreToRetry(result.more);
        toast.success(
          t('CONNECTORS.BOX.OVERVIEW.ASSET_UPDATES_QUEUED', { count: result.requeued })
        );
      },
      onError: () => toast.error(t('CONNECTORS.BOX.OVERVIEW.ASSET_UPDATES_RETRY_FAILED')),
    });

  return (
    <div className="space-y-6" data-testid="box-overview">
      {isLoading && (
        <div className="flex justify-center py-4">
          <Spinner />
        </div>
      )}
      {!isLoading && !stats && (
        <Surface
          variant="raised"
          className="flex items-center justify-between gap-3 p-4"
          role="alert"
        >
          <span className="flex items-center gap-2 text-sm text-status-error-text">
            <AlertTriangle className="h-4 w-4" aria-hidden="true" />
            {isError
              ? t('CONNECTORS.BOX.OVERVIEW.LOAD_FAILED')
              : t('CONNECTORS.BOX.OVERVIEW.UNREADABLE')}
          </span>
          <Button size="sm" variant="ghost" onPress={() => void refetch()}>
            {t('common:ACTIONS.RETRY')}
          </Button>
        </Surface>
      )}

      {stats && (
        <>
          <div className="grid grid-cols-1 gap-4 sm:grid-cols-2 xl:grid-cols-4">
            <Tile
              testId="box-files-tracked"
              label={t('CONNECTORS.BOX.OVERVIEW.FILES_TRACKED')}
              value={count(stats.files.tracked)}
              hint={stats.files.exact ? undefined : t('CONNECTORS.BOX.OVERVIEW.AT_LEAST')}
            />
            <Tile
              testId="box-files-copied"
              label={t('CONNECTORS.BOX.OVERVIEW.COPIED')}
              value={count(stats.files.copied)}
            />
            <Tile
              testId="box-files-copying"
              label={t('CONNECTORS.BOX.OVERVIEW.COPYING')}
              value={count(stats.files.copying)}
              hint={t('CONNECTORS.BOX.OVERVIEW.OPEN_COPIES', { count: stats.openCopies })}
            />
            <Tile
              testId="box-files-failed"
              label={t('CONNECTORS.BOX.OVERVIEW.FAILED')}
              value={count(stats.files.failed)}
              tone={stats.files.failed > 0 ? 'error' : 'neutral'}
            />
            <Tile
              testId="box-files-removed"
              label={t('CONNECTORS.BOX.OVERVIEW.REMOVED_AT_SOURCE')}
              value={count(stats.files.removedAtSource)}
            />
            {stats.files.assetUpdateFailed != null && (
              <Surface variant="raised" className="p-4" data-testid="box-asset-updates-failed">
                <p className="text-xs text-text-secondary">
                  {t('CONNECTORS.BOX.OVERVIEW.ASSET_UPDATES_FAILED')}
                </p>
                <p
                  className={clsx(
                    'mt-1 text-2xl font-bold',
                    stats.files.assetUpdateFailed > 0 ? 'text-status-error-text' : 'text-text'
                  )}
                  data-testid="box-asset-updates-count"
                >
                  {count(stats.files.assetUpdateFailed)}
                </p>
                <p className="mt-0.5 text-[11px] text-text-secondary">
                  {t('CONNECTORS.BOX.OVERVIEW.ASSET_UPDATES_HINT')}
                </p>
                {(stats.files.assetUpdateFailed > 0 || moreToRetry) && (
                  <PermissionGate action="sync" subject="Connector">
                    <Button
                      size="sm"
                      variant="outline"
                      className="mt-2"
                      onPress={handleRetryAssetUpdates}
                      isPending={retryAssetUpdates.isPending}
                      data-testid="box-asset-updates-retry"
                    >
                      {moreToRetry
                        ? t('CONNECTORS.BOX.OVERVIEW.ASSET_UPDATES_RETRY_MORE')
                        : t('CONNECTORS.BOX.OVERVIEW.ASSET_UPDATES_RETRY')}
                    </Button>
                  </PermissionGate>
                )}
              </Surface>
            )}
            <Tile
              testId="box-bytes-copied"
              label={t('CONNECTORS.BOX.OVERVIEW.BYTES_COPIED')}
              value={formatBytes(stats.files.bytesCopied)}
            />
            <Tile
              testId="box-watched-folders"
              label={t('CONNECTORS.BOX.OVERVIEW.WATCHED_FOLDERS')}
              value={count(stats.watchedFolders)}
            />
            <Tile
              testId="box-not-copied"
              label={t('CONNECTORS.BOX.OVERVIEW.NOT_COPIED')}
              value={count(stats.files.notCopied)}
              hint={t('CONNECTORS.BOX.OVERVIEW.NOT_COPIED_HINT')}
            />
          </div>

          <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
            <Surface variant="raised" className="space-y-2 p-4" data-testid="box-changes">
              <h3 className="text-sm font-medium text-text">
                {t('CONNECTORS.BOX.OVERVIEW.CHANGES')}
              </h3>
              <Row label={t('CONNECTORS.BOX.OVERVIEW.CHECK_EVERY')}>
                {stats.changes.pollIntervalMinutes != null
                  ? t('CONNECTORS.BOX.OVERVIEW.MINUTES', {
                      count: stats.changes.pollIntervalMinutes,
                    })
                  : none}
              </Row>
              <Row label={t('CONNECTORS.BOX.OVERVIEW.LAST_CHECK')}>
                <When iso={stats.changes.lastCheckedAt} empty={none} />
              </Row>
              <Row label={t('CONNECTORS.BOX.OVERVIEW.BEHIND')}>
                {stats.changes.behindSeconds != null ? duration(stats.changes.behindSeconds) : none}
              </Row>
              <Row label={t('CONNECTORS.BOX.OVERVIEW.LAST_WALK')}>
                <When iso={stats.lastFullWalkAt} empty={none} />
              </Row>
              {stats.changes.lastError && (
                <p
                  className="flex items-start gap-1 text-xs text-danger"
                  data-testid="box-changes-error"
                >
                  <AlertTriangle className="mt-0.5 h-3 w-3 shrink-0" aria-hidden="true" />
                  <span className="font-mono">{stats.changes.lastError.code}</span>
                </p>
              )}
            </Surface>

            <Surface variant="raised" className="space-y-2 p-4" data-testid="box-webhooks">
              <h3 className="text-sm font-medium text-text">
                {t('CONNECTORS.BOX.OVERVIEW.WEBHOOKS')}
              </h3>
              <Row label={t('CONNECTORS.BOX.OVERVIEW.MODE')}>
                {stats.webhooks.mode === 'webhook'
                  ? t('CONNECTORS.BOX.OVERVIEW.MODE_WEBHOOK')
                  : t('CONNECTORS.BOX.OVERVIEW.MODE_POLL')}
              </Row>
              {stats.webhooks.mode === 'poll' && connector.config?.ingestMode === 'webhook' && (
                <p className="text-xs text-text-secondary" data-testid="box-webhooks-pending">
                  {t('CONNECTORS.BOX.OVERVIEW.MODE_PENDING')}
                </p>
              )}
              {stats.webhooks.mode === 'webhook' && (
                <>
                  <Row label={t('CONNECTORS.BOX.OVERVIEW.WEBHOOKS_IN_PLACE')}>
                    <span
                      data-testid="box-webhooks-count"
                      className={clsx(
                        stats.webhooks.active < stats.webhooks.expected && 'text-status-error-text'
                      )}
                    >
                      {t('CONNECTORS.BOX.OVERVIEW.WEBHOOKS_COUNT', {
                        active: stats.webhooks.active,
                        expected: stats.webhooks.expected,
                      })}
                    </span>
                  </Row>
                  <Row label={t('CONNECTORS.BOX.OVERVIEW.LAST_NOTIFICATION')}>
                    <When iso={stats.webhooks.lastNotificationAt} empty={none} />
                  </Row>
                  <Row label={t('CONNECTORS.BOX.OVERVIEW.LAST_WEBHOOK_CHECK')}>
                    <When iso={stats.webhooks.lastCheckedAt} empty={none} />
                  </Row>
                  {stats.webhooks.problems.map((problem) => (
                    <p
                      key={problem.folder}
                      className="flex items-start gap-1 text-xs text-danger"
                      data-testid="box-webhook-problem"
                    >
                      <AlertTriangle className="mt-0.5 h-3 w-3 shrink-0" aria-hidden="true" />
                      <span>
                        {t('CONNECTORS.BOX.OVERVIEW.FOLDER_WITHOUT_WEBHOOK', {
                          folder: problem.folder,
                        })}{' '}
                        <span className="font-mono">{problem.code}</span>
                      </span>
                    </p>
                  ))}
                </>
              )}
              {stats.webhooks.mode === 'webhook' && stats.webhooks.fallback && (
                <p className="text-xs text-danger" data-testid="box-webhooks-fallback">
                  {t(
                    `CONNECTORS.BOX.OVERVIEW.FALLBACK.${stats.webhooks.fallback.code.toUpperCase()}`,
                    {
                      defaultValue: stats.webhooks.fallback.message,
                      folders: stats.webhooks.fallback.folders ?? 0,
                      count: stats.changes.pollIntervalMinutes ?? 0,
                    }
                  )}
                </p>
              )}
              {stats.webhooks.rootWatched && (
                <p className="text-xs text-text-secondary" data-testid="box-webhooks-root-note">
                  {t(
                    stats.webhooks.mode === 'webhook' && !stats.webhooks.fallback
                      ? 'CONNECTORS.BOX.OVERVIEW.ROOT_NOTE_WEBHOOK'
                      : 'CONNECTORS.BOX.OVERVIEW.ROOT_NOTE',
                    { count: stats.changes.pollIntervalMinutes ?? 0 }
                  )}
                </p>
              )}
            </Surface>

            <Surface variant="raised" className="space-y-2 p-4" data-testid="box-destination">
              <h3 className="text-sm font-medium text-text">
                {t('CONNECTORS.BOX.OVERVIEW.DESTINATION')}
              </h3>
              <Row label={t('CONNECTORS.BOX.OVERVIEW.TARGET_CONNECTOR')}>
                {destinationId ? (
                  <Link
                    to="/settings/connectors/$connectorId"
                    params={{ connectorId: destinationId }}
                    className="text-primary hover:underline"
                    data-testid="box-destination-link"
                  >
                    {destination?.name ?? destinationId}
                  </Link>
                ) : (
                  none
                )}
              </Row>
              <Row label={t('CONNECTORS.BOX.OVERVIEW.BUCKET')}>
                <span className="font-mono text-xs">{stats.destination.bucket || none}</span>
              </Row>
              <Row label={t('CONNECTORS.BOX.OVERVIEW.PATH')}>
                <span className="font-mono text-xs">{stats.destination.prefix || none}</span>
              </Row>
            </Surface>
          </div>
        </>
      )}

      <div className="grid grid-cols-1 gap-4 lg:grid-cols-2">
        <Surface variant="raised" className="space-y-2 p-4" data-testid="box-account">
          <h3 className="text-sm font-medium text-text">{t('CONNECTORS.BOX.OVERVIEW.ACCOUNT')}</h3>
          <p className="text-xs text-text-secondary">{t('CONNECTORS.BOX.OVERVIEW.ACCOUNT_DESC')}</p>
          {integrationId && (
            <IntegrationSignInState integrationId={integrationId} inNewTab={false} />
          )}
        </Surface>

        <Surface variant="raised" className="space-y-3 p-4" data-testid="box-sync">
          <h3 className="text-sm font-medium text-text">{t('CONNECTORS.BOX.OVERVIEW.SYNC')}</h3>
          <Row label={t('CONNECTORS.BOX.OVERVIEW.SYNC_STATUS')}>
            {connector.status === 'syncing'
              ? t('CONNECTORS.BOX.OVERVIEW.SYNCING')
              : lastSync
                ? t(`CONNECTORS.DETAIL.STATUS_${String(lastSync.status).toUpperCase()}`, {
                    defaultValue: String(lastSync.status),
                  })
                : t('CONNECTORS.BOX.OVERVIEW.NO_SYNC')}
          </Row>
          {lastSync && (
            <Row label={t('CONNECTORS.BOX.OVERVIEW.LAST_SYNC')}>
              <When iso={lastSync.startedAt} empty={none} />
            </Row>
          )}
          <div className="flex flex-wrap gap-2">
            <PermissionGate action="update" subject="Connector">
              <Button
                size="sm"
                onPress={onSyncNow}
                isDisabled={!canSyncNow}
                data-testid="box-sync-now"
              >
                <RefreshCw className="mr-1 h-4 w-4" aria-hidden="true" />
                {t('CONNECTORS.DETAIL.SYNC_NOW')}
              </Button>
            </PermissionGate>
            <Button
              size="sm"
              variant="ghost"
              onPress={onOpenSources}
              data-testid="box-open-folders"
            >
              <FolderOpen className="mr-1 h-4 w-4" aria-hidden="true" />
              {t('CONNECTORS.BOX.OVERVIEW.SYNC_A_FOLDER')}
            </Button>
          </div>
        </Surface>
      </div>

      <Surface variant="raised" className="space-y-3 p-4" data-testid="box-copy-failures">
        <h3 className="text-sm font-medium text-text">
          {t('CONNECTORS.BOX.OVERVIEW.COPY_FAILURES')}
        </h3>
        {lastFailed ? (
          <SyncFailures
            connectorId={connector.connectorId}
            jobId={lastFailed.syncId}
            errorCount={lastFailed.stats?.errors ?? 0}
          />
        ) : (
          <p className="text-sm text-text-secondary">
            {t('CONNECTORS.BOX.OVERVIEW.NO_COPY_FAILURES')}
          </p>
        )}
      </Surface>
    </div>
  );
}
