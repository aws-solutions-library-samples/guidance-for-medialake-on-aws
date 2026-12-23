/**
 * StorageConnectorCard Component
 *
 * Connector card matching the target design: title + description header with
 * a pencil affordance that opens the editor in place, type/upload chips, tabbed
 * content with prominent QUEUE/DLQ numbers, and a
 * Pause | Upgrade | Sync | Details | Delete action row.
 *
 * Nothing here knows a connector type. Settings are labelled by the type's catalog
 * declaration and valued from `config` — the identity (the settings fixed at create)
 * on Details, every setting on Settings — and an action is offered when the version
 * the connector runs declares the capability that answers it.
 */

import { useState, useCallback } from 'react';
import { useNavigate } from '@tanstack/react-router';
import { motion } from 'framer-motion';
import {
  Surface,
  Chip,
  Tooltip,
  Button,
  Badge,
  Tabs,
  TabList,
  Tab,
  TabPanel,
} from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { PermissionGate } from '@/authorization';
import { formatDate, formatNumber } from '@/shared/utils';
import {
  RefreshCw,
  Pencil,
  Trash2,
  ArrowUpCircle,
  Clock,
  Satellite,
  Pause,
  Play,
} from 'lucide-react';
import clsx from 'clsx';
import { useConnectorTypeEntry } from '../api';
import { roleDisplayName } from '../model/roleArn';
import { hasProvisioningFailed, isProvisioning } from '../model/provisioning';
import { isAwaitingSetup } from '../model/setup';
import { ConnectorProvisioningBar } from './ConnectorProvisioningPanel';
import { SyncConfirmDialog } from './SyncConfirmDialog';
import { displayParameters, hasCapability, identityParameters } from '../model/settings';
import type { Connector, ConnectorStatus, ConnectorTypeEntry } from '../types';
import { ConnectorSettingsList } from './ConnectorSettingsList';
import { SourcesFailingCount } from './sources/SourcesFailingCount';
import { WatchedSourceCount } from './sources/WatchedSourceCount';

const cardVariants = {
  hidden: { opacity: 0, y: 20 },
  visible: { opacity: 1, y: 0, transition: { duration: 0.35, ease: 'easeOut' as const } },
};

export interface StorageConnectorCardProps {
  connector: Connector;
  onSync: (id: string) => void;
  onEdit: (connector: Connector) => void;
  onDelete: (id: string) => void;
  onUpgrade: (id: string) => void;
  /** A newer version is available. Upgrade is offered only then. */
  canUpgrade?: boolean;
  onToggleActive?: (connector: Connector) => void;
  isTogglingActive?: boolean;
}

const statusColorMap: Record<ConnectorStatus, 'success' | 'default' | 'danger' | 'warning'> = {
  active: 'success',
  inactive: 'default',
  error: 'danger',
  syncing: 'warning',
  provisioning: 'warning',
  awaiting_setup: 'warning',
};

type Translate = (key: string, opts?: Record<string, unknown>) => string;

// Tab sub-components

function OverviewTab({ connector, t }: { connector: Connector; t: Translate }) {
  // A connector being created has no queue, sources or stats yet: its progress stands in.
  if (isProvisioning(connector) && connector.provisioning) {
    return (
      <div className="pt-3">
        <ConnectorProvisioningBar
          provisioning={connector.provisioning}
          label={t('CONNECTORS.PROVISIONING.PROGRESS_ARIA')}
        />
      </div>
    );
  }
  if (isAwaitingSetup(connector)) {
    return (
      <p className="pt-3 text-sm text-text-secondary" data-testid="connector-card-awaiting-setup">
        {t('CONNECTORS.SETUP.CARD_NOTE')}
      </p>
    );
  }
  if (hasProvisioningFailed(connector)) {
    return (
      <p
        className="pt-3 text-sm font-medium text-status-error-text"
        data-testid="connector-card-setup-failed"
      >
        {t('CONNECTORS.PROVISIONING.LIST_FAILED')}
      </p>
    );
  }
  // Live gauges: sampled queueStats (stamped by the backend sampler, kept
  // fresh over the realtime subscription) with the list-enriched buffered count as
  // the pre-first-sample fallback. No stubbed values — absent data shows 0.
  const queueDepth = connector.queueStats?.queueDepth ?? connector.bufferedEventCount ?? 0;
  const dlqCount =
    (connector.queueStats?.sqsDlqDepth ?? 0) +
    (connector.queueStats?.lambdaDlqDepth ?? 0) +
    (connector.queueStats?.humanReviewPending ?? 0);
  const isSyncing = connector.status === 'syncing';
  // A connector that watches sources is polled, not fed by a queue: what it holds is
  // its watched sources, and what fails is a source's observation. Queue and DLQ numbers
  // exist only for a connector provisioned with a queue.
  const watchesSources = hasCapability(connector, 'sources');
  const hasQueue = connector.hasQueue === true;

  return (
    <div className="space-y-4 pt-3">
      <div className="grid grid-cols-2 gap-4">
        {watchesSources && <WatchedSourceCount connectorId={connector.connectorId} />}
        {hasQueue && !watchesSources && (
          <div>
            <span className="text-[11px] font-semibold uppercase tracking-wider text-text-secondary">
              {t('CONNECTORS.CARD.QUEUE')}
            </span>
            <p className="text-2xl font-bold text-text mt-0.5 tabular-nums">
              {formatNumber(queueDepth)}
            </p>
          </div>
        )}
        {watchesSources && <SourcesFailingCount connectorId={connector.connectorId} />}
        {hasQueue && !watchesSources && (
          <div data-testid="connector-card-dlq">
            <span
              className={clsx(
                'text-[11px] font-semibold uppercase tracking-wider',
                dlqCount > 0 ? 'text-danger' : 'text-text-secondary'
              )}
            >
              {t('CONNECTORS.CARD.DLQ')}
            </span>
            <p
              className={clsx(
                'text-2xl font-bold mt-0.5 tabular-nums',
                dlqCount > 0 ? 'text-danger' : 'text-text'
              )}
            >
              {formatNumber(dlqCount)}
            </p>
          </div>
        )}
      </div>

      {isSyncing && (
        <div className="flex items-center gap-2 text-sm text-primary">
          <RefreshCw className="w-4 h-4 animate-spin" />
          <span>{t('CONNECTORS.STATUS_SYNCING')}</span>
          <span className="flex gap-0.5 ml-1">
            <span className="w-1.5 h-1.5 rounded-full bg-primary animate-pulse" />
            <span className="w-1.5 h-1.5 rounded-full bg-primary animate-pulse [animation-delay:150ms]" />
            <span className="w-1.5 h-1.5 rounded-full bg-primary animate-pulse [animation-delay:300ms]" />
          </span>
        </div>
      )}

      {connector.statusMessage && (
        <p className="text-xs text-text-secondary">{connector.statusMessage}</p>
      )}
    </div>
  );
}

/** What identifies the connector: the settings fixed at create, with its version. */
function DetailsTab({
  connector,
  entry,
  t,
}: {
  connector: Connector;
  entry: ConnectorTypeEntry | undefined;
  t: Translate;
}) {
  return (
    <div className="space-y-2.5 pt-3 text-sm" data-testid="connector-card-identity">
      <ConnectorSettingsList
        parameters={identityParameters(entry)}
        config={connector.config}
        variant="compact"
        skipEmpty="all"
      />
      {connector.satelliteMode && connector.deploymentRegion && (
        <div className="flex justify-between">
          <span className="text-text-secondary">{t('CONNECTORS.SATELLITE.DEPLOYED_IN')}</span>
          <span className="text-text font-medium">{connector.deploymentRegion}</span>
        </div>
      )}
      <div className="flex justify-between">
        <span className="text-text-secondary">{t('CONNECTORS.VERSION_LABEL')}</span>
        <span className="text-text font-medium">{connector.deployedVersion ?? '—'}</span>
      </div>
    </div>
  );
}

/** Every setting the type declares, valued from `config`, and the role it runs as. */
function SettingsTab({
  connector,
  entry,
  t,
}: {
  connector: Connector;
  entry: ConnectorTypeEntry | undefined;
  t: Translate;
}) {
  return (
    <div className="space-y-2.5 pt-3 text-sm" data-testid="connector-card-settings">
      <div className="flex justify-between gap-3">
        <span className="text-text-secondary shrink-0">{t('CONNECTORS.DETAIL.WORKER_ROLE')}</span>
        {/* Friendly name primary; the full ARN is constant boilerplate except for
            this trailing name, so it lives on the tooltip. min-w-0 (not a fixed
            max-w) lets the name use whatever the row has left — a clipped
            "ex2-dev-connector-03ac…" defeats the point of shortening it. */}
        <span
          className="min-w-0 flex-1 truncate text-right font-mono text-xs font-medium text-text"
          title={connector.connectorRoleArn ?? undefined}
        >
          {roleDisplayName(connector.connectorRoleArn) ?? '—'}
        </span>
      </div>
      <ConnectorSettingsList
        parameters={displayParameters(entry, connector.config)}
        config={connector.config}
        variant="compact"
      />
    </div>
  );
}

function ActivityTab({ connector, t }: { connector: Connector; t: Translate }) {
  const dateOpts: Intl.DateTimeFormatOptions = {
    month: 'short',
    day: 'numeric',
    year: 'numeric',
  };
  // formatDate returns '' for an absent value, which left the label dangling
  // ("Last Updated:" followed by nothing). Fall back to an explicit dash.
  const updated = formatDate(connector.updatedAt, dateOpts) || '—';
  const created = formatDate(connector.createdAt, dateOpts) || '—';

  return (
    <div className="space-y-2.5 pt-3 text-sm">
      <div className="flex items-center gap-1.5 text-text-secondary">
        <Clock className="w-3.5 h-3.5" />
        <span title={connector.updatedAt ?? undefined}>
          {t('CONNECTORS.LAST_UPDATED')} {updated}
        </span>
      </div>
      <div className="flex items-center gap-1.5 text-text-secondary">
        <Clock className="w-3.5 h-3.5" />
        <span title={connector.createdAt ?? undefined}>
          {t('CONNECTORS.CREATED_AT')} {created}
        </span>
      </div>
    </div>
  );
}

// Main card component

export function StorageConnectorCard({
  connector,
  onSync,
  onEdit,
  onDelete,
  onUpgrade,
  canUpgrade = false,
  onToggleActive,
  isTogglingActive = false,
}: StorageConnectorCardProps) {
  const { t } = useI18n(['settings', 'common']);
  const navigate = useNavigate();
  const [activeTab, setActiveTab] = useState('overview');
  // The newest declaration of the connector's type labels its settings here; the
  // detail page reads the declaration of the version it actually runs.
  const entry = useConnectorTypeEntry(connector.connectorType);

  const canUpload = hasCapability(connector, 'upload');
  const isUploadEnabled = canUpload && connector.config?.uploadPermission === 'read_write';
  const canSync = hasCapability(connector, 'sync');
  // Media Lake owns the remote system of a managed connector (the intake bucket): it
  // cannot be deleted, so it is not offered.
  const isManaged = connector.ownership === 'managed';

  const handleNavigateToDetail = useCallback(() => {
    navigate({
      to: '/settings/connectors/$connectorId' as string,
      params: { connectorId: connector.connectorId } as Record<string, string>,
    });
  }, [navigate, connector.connectorId]);

  // A manual sync is a full-scope, billable run: confirm it first (SyncConfirmDialog).
  const [isSyncConfirmOpen, setSyncConfirmOpen] = useState(false);
  const handleSync = useCallback(() => setSyncConfirmOpen(true), []);
  const handleSyncConfirmed = useCallback(
    () => onSync(connector.connectorId),
    [onSync, connector.connectorId]
  );
  const handleEdit = useCallback(() => onEdit(connector), [onEdit, connector]);
  const handleDelete = useCallback(
    () => onDelete(connector.connectorId),
    [onDelete, connector.connectorId]
  );
  const handleUpgrade = useCallback(
    () => onUpgrade(connector.connectorId),
    [onUpgrade, connector.connectorId]
  );

  const handleToggleActive = useCallback(
    () => onToggleActive?.(connector),
    [onToggleActive, connector]
  );

  const isActive = connector.status === 'active';
  // While it is being created the API refuses every action but a read; a failed creation
  // can be deleted (and retried from its page).
  const isSettingUp = isProvisioning(connector);
  // Waiting for the customer's setup: the API refuses pause, resume and sync with 409, so
  // they are not offered, and the card says why. Edit and delete still work.
  const isWaiting = isAwaitingSetup(connector);
  // The backend holds a sync lock while a sync runs (status ``syncing``); a second
  // request only 409s, so the button reflects the lock instead of offering it.
  const isSyncing = connector.status === 'syncing';
  const bufferedCount = connector.bufferedEventCount ?? 0;

  return (
    <motion.div variants={cardVariants} className="min-w-0" data-testid="storage-connector-card">
      <Surface variant="card" className="min-w-0 flex flex-col h-full">
        {/* ---- Header: Name + description + edit pencil ---- */}
        <Surface.Header className="flex flex-col gap-1.5 p-4 pb-0">
          <div className="flex flex-col sm:flex-row items-start justify-between w-full gap-2">
            <div className="min-w-0 w-full sm:w-auto flex-1">
              {/* The name is a shortcut into the detail page — read-level
                  navigation, so it collapses to plain text without
                  connectors:read (mirrors the detail route guard). */}
              <PermissionGate action="read" subject="Connector" passThrough>
                {(canRead) =>
                  canRead ? (
                    <button
                      type="button"
                      onClick={handleNavigateToDetail}
                      title={connector.name}
                      className="text-base font-semibold text-text truncate block w-full max-w-full text-left hover:text-primary hover:underline underline-offset-2 transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary rounded"
                    >
                      {connector.name}
                    </button>
                  ) : (
                    <span className="text-base font-semibold text-text truncate block w-full text-left">
                      {connector.name}
                    </span>
                  )
                }
              </PermissionGate>
              {connector.description && (
                <p className="text-xs text-text-secondary truncate mt-0.5">
                  {connector.description}
                </p>
              )}
            </div>
            <div className="flex items-center gap-2 shrink-0">
              <Chip size="sm" color={statusColorMap[connector.status]} className="capitalize">
                {t(`CONNECTORS.STATUS_${connector.status.toUpperCase()}`)}
              </Chip>
              {/* Pencil-next-to-title = "edit this thing"; it opens the editor
                  in place. Gated on connectors:update like every mutation. */}
              {!isSettingUp && (
                <PermissionGate action="update" subject="Connector">
                  <Tooltip content={t('common:ACTIONS.EDIT')}>
                    <button
                      type="button"
                      onClick={handleEdit}
                      className="text-text-secondary hover:text-primary transition-colors p-0.5 rounded focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
                      aria-label={t('common:ACTIONS.EDIT')}
                    >
                      <Pencil className="w-4 h-4" />
                    </button>
                  </Tooltip>
                </PermissionGate>
              )}
            </div>
          </div>

          {/* ---- Chips: type + upload permission ---- */}
          <div className="flex flex-wrap items-center gap-1.5 mt-1">
            <Chip size="sm" variant="soft" className="bg-primary/15 text-primary text-[11px]">
              {connector.connectorType.toUpperCase()}
            </Chip>
            {canUpload && (
              <Chip
                size="sm"
                className={clsx(
                  'text-[11px]',
                  isUploadEnabled
                    ? 'bg-status-success-bg text-status-success-text'
                    : 'bg-status-warning-bg text-status-warning-text'
                )}
              >
                {isUploadEnabled ? t('CONNECTORS.UPLOADS_ON') : t('CONNECTORS.UPLOADS_OFF')}
              </Chip>
            )}
            {connector.satelliteMode && (
              <Badge variant="primary" className="text-[11px]">
                <Satellite className="w-3 h-3 mr-1" />
                {t('CONNECTORS.SATELLITE.MODE')}
              </Badge>
            )}
            {connector.satelliteMode && connector.deploymentRegion && (
              <Badge variant="default" className="text-[11px]">
                {t('CONNECTORS.SATELLITE.DEPLOYMENT_REGION', {
                  region: connector.deploymentRegion,
                })}
              </Badge>
            )}
            {bufferedCount > 0 && (
              <Badge variant="warning" className="text-[11px]">
                {t('CONNECTORS.BUFFERED', { count: bufferedCount })}
              </Badge>
            )}
          </div>
        </Surface.Header>

        {/* ---- Tabbed content ---- */}
        <Surface.Body className="min-w-0 p-4 pt-1 flex-1 flex flex-col">
          <Tabs
            selectedKey={activeTab}
            onSelectionChange={(key) => setActiveTab(key as string)}
            aria-label={t('CONNECTORS.CARD.OVERVIEW_TAB')}
          >
            <TabList
              aria-label={t('CONNECTORS.CARD.OVERVIEW_TAB')}
              className="max-w-full overflow-x-auto"
            >
              <Tab id="overview" className="shrink-0 whitespace-nowrap">
                {t('CONNECTORS.CARD.OVERVIEW_TAB')}
              </Tab>
              <Tab id="details" className="shrink-0 whitespace-nowrap">
                {t('CONNECTORS.CARD.DETAILS_TAB')}
              </Tab>
              <Tab id="settings" className="shrink-0 whitespace-nowrap">
                {t('CONNECTORS.CARD.SETTINGS_TAB')}
              </Tab>
              <Tab id="activity" className="shrink-0 whitespace-nowrap">
                {t('CONNECTORS.CARD.ACTIVITY_TAB')}
              </Tab>
            </TabList>
            <TabPanel id="overview">
              <OverviewTab connector={connector} t={t} />
            </TabPanel>
            <TabPanel id="details">
              <DetailsTab connector={connector} entry={entry} t={t} />
            </TabPanel>
            <TabPanel id="settings">
              <SettingsTab connector={connector} entry={entry} t={t} />
            </TabPanel>
            <TabPanel id="activity">
              <ActivityTab connector={connector} t={t} />
            </TabPanel>
          </Tabs>

          {/* ---- Action buttons row ----
              Affordance mirror: every affordance is gated on
              the SAME connector scope the backend authorizer enforces for
              its route (pause/resume/upgrade + the header pencil ->
              connectors:update, sync -> connectors:sync, delete ->
              connectors:delete, Details + the name link ->
              connectors:read), so a user is never offered a button that
              can only 403 — and on the capability that answers it, so
              never one the connector's worker cannot answer. */}
          <div className="flex flex-wrap items-center gap-1.5 pt-3 mt-auto border-t border-border/30">
            {onToggleActive && !isSettingUp && !isWaiting && (
              <PermissionGate action="update" subject="Connector">
                <Tooltip content={isActive ? t('CONNECTORS.PAUSE') : t('CONNECTORS.RESUME')}>
                  <Button
                    size="sm"
                    variant="outline"
                    onPress={handleToggleActive}
                    isDisabled={isTogglingActive}
                    className="text-xs h-8 px-2.5"
                    aria-label={isActive ? t('CONNECTORS.PAUSE') : t('CONNECTORS.RESUME')}
                  >
                    {isActive ? (
                      <Pause className="w-3.5 h-3.5" />
                    ) : (
                      <Play className="w-3.5 h-3.5" />
                    )}
                  </Button>
                </Tooltip>
              </PermissionGate>
            )}
            {canUpgrade && !isSettingUp && (
              <PermissionGate action="update" subject="Connector">
                <Button
                  size="sm"
                  variant="outline"
                  onPress={handleUpgrade}
                  className="text-xs h-8 px-2.5"
                  aria-label={t('CONNECTORS.UPGRADE')}
                >
                  <ArrowUpCircle className="w-3.5 h-3.5 mr-1" />
                  {t('CONNECTORS.UPGRADE')}
                </Button>
              </PermissionGate>
            )}
            {canSync && !isSettingUp && !isWaiting && (
              <PermissionGate action="sync" subject="Connector">
                <Button
                  size="sm"
                  variant="outline"
                  onPress={handleSync}
                  isDisabled={isSyncing}
                  className="text-xs h-8 px-2.5"
                  aria-label={
                    isSyncing ? t('CONNECTORS.SYNC_CONFIRM.IN_PROGRESS') : t('CONNECTORS.SYNC')
                  }
                >
                  <RefreshCw className={clsx('w-3.5 h-3.5 mr-1', isSyncing && 'animate-spin')} />
                  {isSyncing ? t('CONNECTORS.SYNC_CONFIRM.IN_PROGRESS') : t('CONNECTORS.SYNC')}
                </Button>
              </PermissionGate>
            )}
            <div className="flex flex-wrap items-center justify-end gap-1 ml-auto">
              <PermissionGate action="read" subject="Connector">
                <Button
                  size="sm"
                  variant="outline"
                  onPress={handleNavigateToDetail}
                  className="text-xs h-8 px-2.5"
                  aria-label={t('CONNECTORS.CARD.VIEW_DETAILS')}
                >
                  {t('CONNECTORS.CARD.VIEW_DETAILS')}
                </Button>
              </PermissionGate>
              {!isManaged && !isSettingUp && (
                <PermissionGate action="delete" subject="Connector">
                  <Button
                    size="sm"
                    variant="outline"
                    onPress={handleDelete}
                    aria-label={t('common:ACTIONS.DELETE')}
                    className="text-xs h-8 px-2.5 border-danger/40 text-danger hover:bg-danger/10"
                  >
                    <Trash2 className="w-3.5 h-3.5 mr-1" />
                    {t('common:ACTIONS.DELETE')}
                  </Button>
                </PermissionGate>
              )}
            </div>
          </div>
        </Surface.Body>
      </Surface>
      <SyncConfirmDialog
        connector={connector}
        isOpen={isSyncConfirmOpen}
        onClose={() => setSyncConfirmOpen(false)}
        onConfirm={handleSyncConfirmed}
      />
    </motion.div>
  );
}
