/**
 * Connector Detail Page (Operations Hub)
 *
 * The single home for one connector. Tabbed content, URL-synced (?tab=):
 * Overview (health + activity + DLQ + recent failures), Sources (the watched
 * sources of a live-source connector), Explorer (embedded bucket browser), Debug
 * (embedded debug console), Configuration, Sync History, Version History.
 *
 * Nothing here knows a connector type: its settings are read through the
 * declaration of the version it runs, and a tab or action is offered by the
 * capability that answers it (Explorer and Test Connectivity by `browse`, Sync
 * by `sync`, the uploads chip by `upload`, Sources by `sources`). A managed
 * connector cannot be deleted.
 *
 * A stat is shown only for what the connector has: queue, DLQ and Human Review
 * numbers with a provisioned queue (`hasQueue`), source cards with `sources`, the
 * object trace with `browse`, the breaker badge once a breaker state exists
 * (`hasBreaker`), and the activity chart plots the series the backend flags
 * `overview`.
 *
 * Route: /settings/connectors/$connectorId
 *        (?tab=overview|sources|explorer|debug|configuration|sync-history|version-history)
 *        (?storageUri= pre-fills the Debug tab's object trace)
 */

import { createFileRoute, useNavigate } from '@tanstack/react-router';
import { Fragment, useState, useCallback } from 'react';
import { useI18n } from '@/i18n';
import {
  Button,
  Surface,
  Chip,
  Spinner,
  Tabs,
  TabList,
  Tab,
  TabPanel,
  toast,
} from '@/shared/components/ui/primitives';
import {
  ArrowLeft,
  RefreshCw,
  Database,
  ListOrdered,
  ArrowUpCircle,
  Pencil,
  Signal,
  Trash2,
  Pause,
  Play,
  ShieldCheck,
  AlertTriangle,
  CheckCircle,
  HelpCircle,
  XCircle,
  Activity,
  FolderSearch,
  Radio,
  ListChecks,
} from 'lucide-react';
import { motion } from 'framer-motion';
import clsx from 'clsx';
import { BAND_STATUS_CLASSES, bandLabelKey, resolveBand } from '@/shared/types/health';
import { logger } from '@/utils/logger';
import { formatRelativeTime } from '@/features/asset-detail/utils/metadata-formatters';
import { TimeSeriesChart, type ChartSeries } from '@/shared/components/charts';

import { PermissionGate, RequirePermission } from '@/authorization';
import { ConnectorAliasesAccess, UploadAccessControl } from '@/features/uploads';

import {
  useActiveSyncJob,
  useConnector,
  useSyncHistory,
  useTriggerSync,
  useConnectorVersionStatus,
  useConnectorHealth,
  useConnectorMetrics,
  useInvocations,
  useRollbackConnector,
  useTestConnectivity,
  useDlqSummary,
  useProvisionConnector,
  useUpdateConnector,
} from '@/features/connectors/api';
import { ConnectorEditModal } from '@/features/connectors/components/ConnectorEditModal';
import { ConnectorLiveBadge } from '@/features/connectors/components/ConnectorLiveBadge';
import { ConnectorProvisioningPanel } from '@/features/connectors/components/ConnectorProvisioningPanel';
import { ConnectorSetupPanel } from '@/features/connectors/components/ConnectorSetupPanel';
import { ConnectorCountPanel } from '@/features/connectors/components/ConnectorCountPanel';
import { hasSetup, isAwaitingSetup, showsCountPanel } from '@/features/connectors/model/setup';
import { useConnectorLive } from '@/features/connectors/hooks/useConnectorQueueLive';
import {
  hasProvisioningFailed,
  isProvisioning,
  provisioningRefusalKey,
} from '@/features/connectors/model/provisioning';
import { ConnectorSettingsList } from '@/features/connectors/components/ConnectorSettingsList';
import { ConnectorQueueDepths } from '@/features/connectors/components/ConnectorQueueDepths';
import { ConnectorWebhookStatus } from '@/features/connectors/components/ConnectorWebhookStatus';
import { parseRoleArn } from '@/features/connectors/model/roleArn';
import {
  displayParameters,
  hasCapability,
  identityParameters,
} from '@/features/connectors/model/settings';
import { UpgradeVersionModal } from '@/features/connectors/components/UpgradeVersionModal';
import { DeleteConnectorDialog } from '@/features/connectors/components/DeleteConnectorDialog';
import { SyncConfirmDialog } from '@/features/connectors/components/SyncConfirmDialog';
import { ConnectorSyncProgress } from '@/features/connectors/components/ConnectorSyncProgress';
import { SyncJobLiveView } from '@/features/connectors/components/SyncJobLiveView';
import { ConnectorAuthorizationLost } from '@/features/connectors/components/ConnectorAuthorizationLost';
import { syncObjectCounts } from '@/features/connectors/model/syncObjects';
import { canSyncSources, syncEngine, type SyncEngine } from '@/features/connectors/model/sync';
import { ConnectorExplorer, objectStorageUri } from '@/features/connectors/components/explorer';
import { DebugConsole } from '@/features/connectors/components/debug';
import { ConnectorSourcesSection } from '@/features/connectors/components/sources';
import { previewIntegrationId } from '@/features/connectors/components/sources/sourcePreview';
import { formParameters } from '@/features/workflow-canvas/api/nodeTypes';
import { sourceCounts } from '@/features/connectors/components/sources/sourceCounts';
import {
  durationParts,
  seriesTotal,
  sourceStats,
} from '@/features/connectors/components/sources/sourceStats';
import { useConnectorSources } from '@/features/connectors/api/sources';
import { BoxOverview } from '@/features/connectors/components/box/BoxOverview';
import { CopiesOverview } from '@/features/connectors/components/CopiesOverview';
import { showsCopiesOverview } from '@/features/connectors/model/copiesStats';
import { connectorTypePage, sourcesKeys } from '@/features/connectors/model/typePages';
import type {
  Connector,
  SyncHistoryEntry,
  PreviousVersion,
  UpdateConnectorInput,
} from '@/features/connectors/types';

const TAB_IDS = [
  'overview',
  'sources',
  'explorer',
  'debug',
  'configuration',
  'sync-history',
  'version-history',
] as const;
type DetailTab = (typeof TAB_IDS)[number];

/** Fallback read of a connector being created, while the socket is not delivering. */
const PROVISIONING_POLL_MS = 3000;

interface DetailSearch {
  tab?: DetailTab;
  storageUri?: string;
}

// eslint-disable-next-line @typescript-eslint/no-explicit-any -- Route tree regeneration will resolve this type
export const Route = createFileRoute('/_layout/settings/connectors/$connectorId' as any)({
  component: ConnectorDetailRoute,
  validateSearch: (search: Record<string, unknown>): DetailSearch => ({
    tab: TAB_IDS.includes(search.tab as DetailTab) ? (search.tab as DetailTab) : undefined,
    storageUri: typeof search.storageUri === 'string' ? search.storageUri : undefined,
  }),
});

function ConnectorDetailRoute() {
  // Read-level tier on top of the subtree's list gate (connectors.tsx):
  // the fleet list admits connectors:list, but a single connector's
  // configuration requires connectors:read — same scope the backend
  // authorizer enforces on GET /connectors/{id}.
  return (
    <RequirePermission action="read" subject="Connector">
      <ConnectorDetailPage />
    </RequirePermission>
  );
}

// Helpers

function getDuration(start: string, end?: string): string {
  if (!end) return '-';
  const ms = new Date(end).getTime() - new Date(start).getTime();
  const seconds = Math.floor(ms / 1000);
  if (seconds < 60) return `${seconds}s`;
  const minutes = Math.floor(seconds / 60);
  const remainingSeconds = seconds % 60;
  return `${minutes}m ${remainingSeconds}s`;
}

function getStatusClasses(status: string): string {
  const map: Record<string, string> = {
    completed: 'bg-status-success-bg text-status-success-text',
    failed: 'bg-status-error-bg text-status-error-text',
    cancelled: 'bg-status-warning-bg text-status-warning-text',
    running: 'bg-status-info-bg text-status-info-text',
    rolled_back: 'bg-status-warning-bg text-status-warning-text',
    active: 'bg-status-success-bg text-status-success-text',
    inactive: 'bg-status-warning-bg text-status-warning-text',
    error: 'bg-status-error-bg text-status-error-text',
    syncing: 'bg-status-info-bg text-status-info-text',
    provisioning: 'bg-status-info-bg text-status-info-text',
    awaiting_setup: 'bg-status-warning-bg text-status-warning-text',
  };
  return map[status] ?? 'bg-gray-500/20 text-gray-400';
}

function getStatusLabel(status: string, t: (key: string) => string): string {
  const map: Record<string, string> = {
    completed: t('CONNECTORS.DETAIL.STATUS_COMPLETED'),
    failed: t('CONNECTORS.DETAIL.STATUS_FAILED'),
    cancelled: t('CONNECTORS.DETAIL.STATUS_CANCELLED'),
    rolled_back: t('CONNECTORS.DETAIL.STATUS_ROLLED_BACK'),
    running: t('CONNECTORS.DETAIL.STATUS_RUNNING'),
    active: t('CONNECTORS.DETAIL.STATUS_ACTIVE'),
    inactive: t('CONNECTORS.DETAIL.STATUS_INACTIVE'),
    error: t('CONNECTORS.DETAIL.STATUS_ERROR'),
    syncing: t('CONNECTORS.DETAIL.STATUS_SYNCING'),
    provisioning: t('CONNECTORS.DETAIL.STATUS_PROVISIONING'),
    awaiting_setup: t('CONNECTORS.DETAIL.STATUS_AWAITING_SETUP'),
  };
  return map[status] ?? status;
}

/** `s3#4.0.0` or `4.0.0` → `4.0.0`: a version reads without its type, whatever the type. */
function formatConnectorVersion(version?: string): string {
  return version ? version.replace(/^[^#]+#/, '') : '-';
}

// Sub-components

interface QuickStatCardProps {
  icon: React.ReactNode;
  label: string;
  value: React.ReactNode;
  accent?: boolean;
  /** When set, the card is a shortcut (e.g. into the Explorer / Debug tabs). */
  onPress?: () => void;
}

function QuickStatCard({ icon, label, value, accent, onPress }: QuickStatCardProps) {
  const body = (
    <div className="flex items-center gap-3">
      <div className="text-text-secondary">{icon}</div>
      <div className="min-w-0 flex-1 text-left">
        <p className="text-xs text-text-secondary truncate">{label}</p>
        <div
          className={clsx('text-sm font-semibold truncate', accent ? 'text-primary' : 'text-text')}
        >
          {value}
        </div>
      </div>
    </div>
  );

  if (onPress) {
    return (
      <Surface variant="card" className="p-0">
        <button
          type="button"
          onClick={onPress}
          className="w-full p-4 rounded-[inherit] transition-colors hover:bg-overlay-light focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
          aria-label={label}
        >
          {body}
        </button>
      </Surface>
    );
  }
  return (
    <Surface variant="card" className="p-4">
      {body}
    </Surface>
  );
}

function ConfigRow({ label, value }: { label: string; value: React.ReactNode }) {
  return (
    <div className="flex items-start justify-between gap-4 py-2 border-b border-border/30 last:border-0">
      <span className="text-xs text-text-secondary shrink-0">{label}</span>
      <span className="text-sm text-text text-right">{value}</span>
    </div>
  );
}

/** Relative timestamp with the absolute datetime on the tooltip; '-' when absent. */
function TimestampValue({ iso }: { iso?: string }) {
  if (!iso) return <span className="text-text-secondary">-</span>;
  const date = new Date(iso);
  return <span title={date.toLocaleString()}>{formatRelativeTime(date.getTime())}</span>;
}

/** Role ARN: friendly role NAME primary, full ARN as labeled secondary detail. */
function RoleArnValue({ arn }: { arn?: string }) {
  if (!arn) return <span className="text-text-secondary">-</span>;
  const { name, full, parsed } = parseRoleArn(arn);
  return (
    <span className="inline-flex flex-col items-end" title={full}>
      <span className="font-mono text-xs break-all">{name}</span>
      {/* The partition/service/account prefix is identical for every role in a
          deployment, so it is secondary rather than the headline value. */}
      {parsed && (
        <span className="font-mono text-[10px] text-text-secondary break-all">{full}</span>
      )}
    </span>
  );
}

function StatusChip({ status, t }: { status: string; t: (key: string) => string }) {
  return (
    <Chip size="sm" className={clsx('px-2', getStatusClasses(status))}>
      {getStatusLabel(status, t)}
    </Chip>
  );
}

// Tab: Configuration

interface ConfigurationTabProps {
  connector: Connector;
  deployedVersion: string;
  onEdit: () => void;
  t: (key: string, opts?: Record<string, unknown>) => string;
}

/**
 * The connector's record and its settings. The settings table lists every top-level
 * parameter the version it runs declares, labelled by that declaration and valued from
 * `config` — no connector type is known here.
 */
function ConfigurationTab({ connector, deployedVersion, onEdit, t }: ConfigurationTabProps) {
  const declaration = connector.declaration;
  // Who may upload through this connector is set here, beside its upload permission.
  const isUploadEnabled = connector.config?.uploadPermission === 'read_write';

  return (
    <div className="space-y-6 pt-4">
      <div className="flex items-center justify-end">
        <PermissionGate action="update" subject="Connector">
          <Button
            variant="ghost"
            size="sm"
            onPress={onEdit}
            aria-label={t('CONNECTORS.DETAIL.EDIT_CONFIGURATION')}
          >
            <Pencil className="w-4 h-4 mr-1" />
            {t('CONNECTORS.DETAIL.EDIT_CONFIGURATION')}
          </Button>
        </PermissionGate>
      </div>

      {/* Nested inside the glass tab container — use the flat `raised` tier
          (no second backdrop blur) to avoid the muddy glass-on-glass effect,
          matching the workflow-canvas panel treatment. */}
      <div className="grid grid-cols-1 lg:grid-cols-2 gap-8">
        {/* Connection Details */}
        <Surface variant="raised" className="p-5">
          <h3 className="text-sm font-medium text-text-secondary mb-3">
            {t('CONNECTORS.DETAIL.CONNECTION_DETAILS')}
          </h3>
          <div className="space-y-0">
            <ConfigRow label={t('CONNECTORS.DETAIL.NAME')} value={connector.name} />
            <ConfigRow
              label={t('CONNECTORS.DETAIL.DESCRIPTION')}
              value={connector.description || '-'}
            />
            <ConfigRow
              label={t('CONNECTORS.DETAIL.TYPE')}
              value={
                <Chip size="sm" className="bg-primary/20 text-primary uppercase">
                  {connector.connectorType}
                </Chip>
              }
            />
            <ConfigRow label={t('CONNECTORS.DETAIL.VERSION')} value={deployedVersion} />
            <ConfigRow
              label={t('CONNECTORS.DETAIL.VERSION_DEPLOYED')}
              value={<TimestampValue iso={connector.versionDeployedAt} />}
            />
            {/* The Worker execution role the provisioner created (always present
                post-provision) — the identity the connector runs as. An access role
                a type takes, if any, is one of its settings. */}
            <ConfigRow
              label={t('CONNECTORS.DETAIL.WORKER_ROLE')}
              value={<RoleArnValue arn={connector.connectorRoleArn} />}
            />
            {connector.ownership === 'managed' && (
              <ConfigRow
                label={t('CONNECTORS.DETAIL.OWNERSHIP')}
                value={t('CONNECTORS.DETAIL.OWNERSHIP_MANAGED')}
              />
            )}
            <ConfigRow
              label={t('CONNECTORS.DETAIL.CREATED')}
              value={<TimestampValue iso={connector.createdAt} />}
            />
            {/* Bumped by the backend on EVERY mutation (config PATCH, pause/
                resume, upgrade, sync lifecycle) — background gauge sampling
                deliberately does not churn it. */}
            <ConfigRow
              label={t('CONNECTORS.DETAIL.LAST_UPDATED')}
              value={<TimestampValue iso={connector.updatedAt} />}
            />
          </div>
        </Surface>

        {/* Settings: every declared parameter, labelled by the version it runs */}
        <Surface variant="raised" className="p-5">
          <h3 className="text-sm font-medium text-text-secondary mb-3">
            {t('CONNECTORS.DETAIL.SETTINGS')}
          </h3>
          {Object.keys(connector.config ?? {}).length > 0 || declaration?.parameters?.length ? (
            <ConnectorSettingsList
              parameters={displayParameters(declaration, connector.config)}
              config={connector.config}
              data-testid="connector-settings-table"
            />
          ) : (
            <p className="text-xs text-text-secondary">{t('CONNECTORS.DETAIL.NONE_CONFIGURED')}</p>
          )}
          {isUploadEnabled && (
            <div className="space-y-0 mt-3">
              <ConfigRow
                label={t('UPLOAD_ACCESS.LABEL')}
                value={
                  <UploadAccessControl target={{ type: 'connector', id: connector.connectorId }} />
                }
              />
              <div className="py-2 border-b border-border/30">
                <ConnectorAliasesAccess connectorId={connector.connectorId} />
              </div>
            </div>
          )}
        </Surface>
      </div>
    </div>
  );
}

// Tab: Sync History

interface SyncHistoryTabProps {
  connectorId: string;
  /** Which engine runs this connector's syncs (a worker sync has no S3 Batch views). */
  engine: SyncEngine | null;
  syncHistory: SyncHistoryEntry[];
  t: (key: string, opts?: Record<string, unknown>) => string;
}

const RUNNING_SYNC = new Set(['running', 'pending', 'discovering', 'processing']);

function SyncHistoryTab({ connectorId, engine, syncHistory, t }: SyncHistoryTabProps) {
  // A running sync opens on its live view; any row can be opened for its details.
  const running = syncHistory.find((e) => RUNNING_SYNC.has(e.status))?.syncId;
  const [openId, setOpenId] = useState<string | null | undefined>(undefined);
  const expanded = openId === undefined ? running : openId;
  if (syncHistory.length === 0) {
    return (
      <div className="text-center py-12">
        <p className="text-sm text-text-secondary">{t('CONNECTORS.DETAIL.NO_SYNC_HISTORY')}</p>
      </div>
    );
  }

  return (
    <div className="overflow-x-auto pt-4">
      <table className="w-full text-sm" role="table">
        <thead>
          <tr className="border-b border-border text-left">
            <th className="pb-2 pr-4 text-xs font-medium text-text-secondary">
              {t('CONNECTORS.DETAIL.JOB_ID')}
            </th>
            <th className="pb-2 pr-4 text-xs font-medium text-text-secondary">
              {t('CONNECTORS.DETAIL.STARTED')}
            </th>
            <th className="pb-2 pr-4 text-xs font-medium text-text-secondary">
              {t('CONNECTORS.DETAIL.STATUS')}
            </th>
            <th className="pb-2 pr-4 text-xs font-medium text-text-secondary">
              {t('CONNECTORS.DETAIL.DURATION')}
            </th>
            <th className="pb-2 pr-4 text-xs font-medium text-text-secondary">
              {t('CONNECTORS.DETAIL.OBJECTS')}
            </th>
            <th className="pb-2 pr-4 text-xs font-medium text-text-secondary">
              {t('CONNECTORS.DETAIL.TRIGGERED_BY')}
            </th>
            <th className="pb-2 text-xs font-medium text-text-secondary">
              {t('common:LABELS.ACTIONS')}
            </th>
          </tr>
        </thead>
        <tbody>
          {syncHistory.map((entry) => (
            <Fragment key={entry.syncId}>
              <tr className="border-b border-border/50 last:border-0">
                <td className="py-3 pr-4 font-mono text-xs text-text">
                  {entry.syncId}
                  {/* One watched source, not the whole connector. */}
                  {entry.type === 'source' && (
                    <span
                      className="block font-sans text-text-secondary"
                      data-testid="sync-history-source"
                    >
                      {t('CONNECTORS.SYNC_SOURCE')}
                    </span>
                  )}
                </td>
                <td className="py-3 pr-4 text-text-secondary text-xs">
                  {formatRelativeTime(new Date(entry.startedAt).getTime())}
                </td>
                <td className="py-3 pr-4">
                  <StatusChip status={entry.status} t={t} />
                </td>
                <td className="py-3 pr-4 text-text-secondary text-xs">
                  {getDuration(entry.startedAt, entry.completedAt)}
                </td>
                <td className="py-3 pr-4 text-text text-xs">
                  {(() => {
                    const c = syncObjectCounts(entry.stats);
                    return (
                      <>
                        {t('CONNECTORS.DETAIL.OBJECTS_FORMAT', {
                          synced: c.processed,
                          total: c.total,
                        })}
                        {c.errors > 0 && (
                          <span className="ml-1 text-status-error-text">
                            {t('CONNECTORS.DETAIL.OBJECTS_ERRORS', { count: c.errors })}
                          </span>
                        )}
                      </>
                    );
                  })()}
                  {/* History import: present only when the run
                      imported version history. */}
                  {entry.stats.versionsImported !== undefined && (
                    <div className="text-text-secondary" data-testid="sync-history-versions">
                      {t('CONNECTORS.DETAIL.VERSIONS_FORMAT', {
                        imported: entry.stats.versionsImported ?? 0,
                        beyond: entry.stats.versionsBeyondRetention ?? 0,
                        skipped: entry.stats.versionsSkipped ?? 0,
                      })}
                    </div>
                  )}
                </td>
                <td className="py-3 pr-4 text-text-secondary text-xs" title={entry.triggeredBy}>
                  {/* Human-readable identity (denormalized at trigger time);
                    rows predating the field fall back to a shortened actor id,
                    with the full sub on the tooltip either way. */}
                  {entry.triggeredByEmail ?? `${entry.triggeredBy.slice(0, 8)}…`}
                </td>
                <td className="py-3">
                  <button
                    type="button"
                    aria-expanded={expanded === entry.syncId}
                    onClick={() => setOpenId(expanded === entry.syncId ? null : entry.syncId)}
                    className="text-xs text-primary hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary rounded"
                  >
                    {expanded === entry.syncId
                      ? t('CONNECTORS.SYNC_LIVE.HIDE')
                      : t('CONNECTORS.SYNC_LIVE.SHOW')}
                  </button>
                </td>
              </tr>
            </Fragment>
          ))}
        </tbody>
      </table>
      {/* The selected sync's live view, full width below the table. */}
      {expanded && (
        <div className="pt-3">
          <SyncJobLiveView
            connectorId={connectorId}
            jobId={expanded}
            engine={engine}
            stats={syncHistory.find((entry) => entry.syncId === expanded)?.stats}
          />
        </div>
      )}
    </div>
  );
}

// Tab: Version History

interface VersionHistoryTabProps {
  previousVersions: PreviousVersion[];
  hasUpgrade: boolean;
  connectorId: string;
  onUpgrade: () => void;
  onRollback: () => void;
  isRollingBack: boolean;
  t: (key: string, opts?: Record<string, unknown>) => string;
}

function VersionHistoryTab({
  previousVersions,
  hasUpgrade,
  onUpgrade,
  onRollback,
  isRollingBack,
  t,
}: VersionHistoryTabProps) {
  return (
    <div className="space-y-4 pt-4">
      {/* Action buttons */}
      <div className="flex items-center gap-3">
        {hasUpgrade && (
          <Button
            size="sm"
            onPress={onUpgrade}
            className={clsx('bg-primary text-text-on-primary')}
            aria-label={t('CONNECTORS.DETAIL.UPGRADE_CONNECTOR')}
          >
            <ArrowUpCircle className="w-4 h-4 mr-1" />
            {t('CONNECTORS.DETAIL.UPGRADE_CONNECTOR')}
          </Button>
        )}
        {previousVersions.length > 0 && (
          <Button
            size="sm"
            variant="ghost"
            onPress={onRollback}
            isPending={isRollingBack}
            aria-label={t('CONNECTORS.DETAIL.ROLLBACK_CONNECTOR')}
          >
            <RefreshCw className="w-4 h-4 mr-1" />
            {t('CONNECTORS.DETAIL.ROLLBACK_CONNECTOR')}
          </Button>
        )}
      </div>

      {previousVersions.length === 0 ? (
        <div className="text-center py-12">
          <p className="text-sm text-text-secondary">{t('CONNECTORS.DETAIL.NO_UPGRADE_HISTORY')}</p>
        </div>
      ) : (
        <div className="overflow-x-auto">
          <table className="w-full text-sm" role="table">
            <thead>
              <tr className="border-b border-border text-left">
                <th className="pb-2 pr-4 text-xs font-medium text-text-secondary">
                  {t('CONNECTORS.DETAIL.PREVIOUS_VERSION')}
                </th>
                <th className="pb-2 pr-4 text-xs font-medium text-text-secondary">
                  {t('CONNECTORS.DETAIL.DEPLOYED')}
                </th>
                <th className="pb-2 text-xs font-medium text-text-secondary">
                  {t('CONNECTORS.DETAIL.DEPLOYED_BY')}
                </th>
              </tr>
            </thead>
            <tbody>
              {previousVersions.map((entry, i) => (
                <tr
                  key={`${entry.version}-${entry.deployedAt}-${i}`}
                  className="border-b border-border/50 last:border-0"
                >
                  <td className="py-3 pr-4 font-mono text-xs text-text">
                    {formatConnectorVersion(entry.version)}
                  </td>
                  <td className="py-3 pr-4 text-text-secondary text-xs">
                    {entry.deployedAt
                      ? formatRelativeTime(new Date(entry.deployedAt).getTime())
                      : '-'}
                  </td>
                  <td className="py-3 text-text-secondary text-xs">{entry.deployedBy || '-'}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}

// Tab: Overview (health + activity + DLQ + recent failures)

interface OverviewTabProps {
  connectorId: string;
  /** The connector was provisioned with a queue: its queue/DLQ/Human Review cards apply. */
  hasQueue: boolean;
  /** The connector watches sources: its cards count them, and a failure opens Sources. */
  watchesSources: boolean;
  onInvestigate: (storageUri?: string) => void;
  onOpenSources: () => void;
  /** The connector type's own overview, shown instead of the generic cards (`model/typePages`). */
  typeOverview?: React.ReactNode;
  /** The shared copies overview, for a connector whose declaration has a landing bucket. */
  copiesOverview?: React.ReactNode;
  t: (key: string, opts?: Record<string, unknown>) => string;
}

function StatCard({
  label,
  value,
  display,
  tone,
  testId,
}: {
  label: string;
  value: number;
  /** How the value reads when it is not a bare count (e.g. a duration with its unit). */
  display?: string;
  /** `neutral` is for a count that is not a problem at any value (e.g. sources watched). */
  tone: 'neutral' | 'warning' | 'error';
  testId?: string;
}) {
  return (
    <Surface variant="raised" className="p-4" data-testid={testId}>
      <p className="text-xs text-text-secondary">{label}</p>
      <p
        className={clsx(
          'text-2xl font-bold mt-1',
          value > 0 && tone !== 'neutral'
            ? tone === 'error'
              ? 'text-status-error-text'
              : 'text-status-warning-text'
            : 'text-text'
        )}
      >
        {display ?? value}
      </p>
    </Surface>
  );
}

function OverviewTab({
  connectorId,
  hasQueue,
  watchesSources,
  onInvestigate,
  onOpenSources,
  typeOverview,
  copiesOverview,
  t,
}: OverviewTabProps) {
  const { data: dlqSummary } = useDlqSummary(connectorId);
  const { data: health } = useConnectorHealth(connectorId);
  const { data: metrics } = useConnectorMetrics(connectorId, '24h');
  const { data: sources } = useConnectorSources(watchesSources ? connectorId : undefined);
  // Failure-first preview: the top question this page answers is "what broke?".
  const { data: failures } = useInvocations(connectorId, {
    window: '24h',
    outcome: 'failed',
    limit: 5,
  });

  const sqsDepth = dlqSummary?.sqsDlqDepth ?? 0;
  const lambdaDepth = dlqSummary?.lambdaDlqDepth ?? 0;
  const humanReview = dlqSummary?.humanReviewPending ?? 0;
  const last24h = dlqSummary?.last24hFailed ?? 0;
  const counts = sourceCounts(sources ?? []);
  const stats = sourceStats(sources ?? []);
  // Served only to a connector whose worker reports them; `null` leaves the card out.
  const derivedAssets = seriesTotal(metrics?.series, 'derivedAssets');
  const windowsAnnounced = seriesTotal(metrics?.series, 'windowsAnnounced');
  // Served only to a connector that creates TAMS sources for its derived assets.
  const cutsWritten = seriesTotal(metrics?.series, 'cutsWritten');
  const cutSegments = seriesTotal(metrics?.series, 'cutSegments');
  const cutWriteFailures = seriesTotal(metrics?.series, 'cutWriteFailures');
  const cutsDeleted = seriesTotal(metrics?.series, 'cutsDeleted');
  const formatDuration = (seconds: number) => {
    const { value, unit } = durationParts(seconds);
    return t(`CONNECTORS.SOURCES.DURATION.${unit}`, { value });
  };
  // The connector's health is what `/health` scores (queues, errors, and a source
  // connector's observations); `unknown` while it has not loaded — never claim
  // healthy unread.
  const band = resolveBand(health?.band);

  const issues = health?.issues ?? [];

  // The backend flags the series this connector's chart plots, from what exists.
  const chartSeries: ChartSeries[] = (metrics?.series ?? [])
    .filter((s) => s.overview)
    .map((s) => ({ id: s.metric, label: s.label, datapoints: s.datapoints }));

  const failureRows = failures?.invocations ?? [];

  return (
    <div className="space-y-6 pt-4">
      {/* Health band + issues */}
      <div className="flex items-center gap-3">
        <h3 className="text-sm font-medium text-text">{t('CONNECTORS.DETAIL.HEALTH_STATUS')}</h3>
        <Chip size="sm" className={clsx('px-2', BAND_STATUS_CLASSES[band])}>
          {band === 'healthy' && <CheckCircle className="w-3 h-3 mr-1" />}
          {band === 'unknown' && <HelpCircle className="w-3 h-3 mr-1" />}
          {band === 'degraded' && <AlertTriangle className="w-3 h-3 mr-1" />}
          {band === 'error' && <XCircle className="w-3 h-3 mr-1" />}
          {t(`common:HEALTH.BAND.${bandLabelKey(band)}`)}
        </Chip>
      </div>

      {/* Active health issues — served by /health but previously never rendered. */}
      {issues.length > 0 && (
        <Surface variant="raised" className="p-4 space-y-2" data-testid="connector-health-issues">
          {issues.map((issue, i) => (
            <div key={`${issue.type}-${i}`} className="flex items-start gap-2 text-sm">
              <AlertTriangle
                className={clsx(
                  'w-4 h-4 shrink-0 mt-0.5',
                  issue.band === 'error' ? 'text-status-error-text' : 'text-status-warning-text'
                )}
              />
              <span className="text-text">
                {t(`CONNECTORS.HEALTH_ISSUE.${issue.type.toUpperCase()}`, {
                  defaultValue: issue.message,
                })}
              </span>
            </div>
          ))}
        </Surface>
      )}

      <ConnectorQueueDepths queues={health?.queues} />

      {copiesOverview}

      {typeOverview}

      {!typeOverview && (
        <>
          {/* Stat cards — `raised` (not `card`): nested inside the glass tab
          container, a second backdrop blur reads as the double-glass smear. Each is
          shown only for what the connector has. */}
          <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-4">
            {watchesSources && (
              <>
                <StatCard
                  label={t('CONNECTORS.DETAIL.SOURCES_WATCHED')}
                  value={counts.watched}
                  tone="neutral"
                  testId="connector-sources-watched"
                />
                <StatCard
                  label={t('CONNECTORS.DETAIL.SOURCES_LIVE')}
                  value={counts.live}
                  tone="neutral"
                  testId="connector-sources-live"
                />
                <StatCard
                  label={t('CONNECTORS.DETAIL.SOURCES_STALLED')}
                  value={counts.stalled}
                  tone="warning"
                  testId="connector-sources-stalled"
                />
                <StatCard
                  label={t('CONNECTORS.DETAIL.SOURCES_FAILING')}
                  value={counts.failing}
                  tone="error"
                  testId="connector-sources-failing"
                />
                {stats.maxHeadLagSeconds != null && (
                  <StatCard
                    label={t('CONNECTORS.DETAIL.SOURCES_HEAD_LAG')}
                    value={stats.maxHeadLagSeconds}
                    display={formatDuration(stats.maxHeadLagSeconds)}
                    tone="neutral"
                    testId="connector-sources-head-lag"
                  />
                )}
                {stats.maxFailureCount != null && (
                  <StatCard
                    label={t('CONNECTORS.DETAIL.SOURCES_FAILURES_IN_A_ROW')}
                    value={stats.maxFailureCount}
                    tone="error"
                    testId="connector-sources-failures-in-a-row"
                  />
                )}
                {derivedAssets != null && (
                  <StatCard
                    label={t('CONNECTORS.DETAIL.DERIVED_ASSETS_24H')}
                    value={derivedAssets}
                    tone="neutral"
                    testId="connector-derived-assets"
                  />
                )}
                {windowsAnnounced != null && (
                  <StatCard
                    label={t('CONNECTORS.DETAIL.WINDOWS_ANNOUNCED_24H')}
                    value={windowsAnnounced}
                    tone="neutral"
                    testId="connector-windows-announced"
                  />
                )}
                {cutsWritten != null && (
                  <StatCard
                    label={t('CONNECTORS.DETAIL.CUTS_WRITTEN_24H')}
                    value={cutsWritten}
                    tone="neutral"
                    testId="connector-cuts-written"
                  />
                )}
                {cutSegments != null && (
                  <StatCard
                    label={t('CONNECTORS.DETAIL.CUT_SEGMENTS_24H')}
                    value={cutSegments}
                    tone="neutral"
                    testId="connector-cut-segments"
                  />
                )}
                {cutWriteFailures != null && (
                  <StatCard
                    label={t('CONNECTORS.DETAIL.CUT_WRITE_FAILURES_24H')}
                    value={cutWriteFailures}
                    tone="error"
                    testId="connector-cut-write-failures"
                  />
                )}
                {cutsDeleted != null && (
                  <StatCard
                    label={t('CONNECTORS.DETAIL.CUTS_DELETED_24H')}
                    value={cutsDeleted}
                    tone="neutral"
                    testId="connector-cuts-deleted"
                  />
                )}
              </>
            )}
            {hasQueue && (
              <>
                <StatCard
                  label={t('CONNECTORS.DETAIL.SQS_DEPTH')}
                  value={sqsDepth}
                  tone="warning"
                  testId="connector-sqs-dlq"
                />
                <StatCard
                  label={t('CONNECTORS.DETAIL.LAMBDA_DEPTH')}
                  value={lambdaDepth}
                  tone="warning"
                  testId="connector-lambda-dlq"
                />
              </>
            )}
            {hasQueue && !watchesSources && (
              <StatCard
                label={t('CONNECTORS.DETAIL.HUMAN_REVIEW')}
                value={humanReview}
                tone="error"
                testId="connector-human-review"
              />
            )}
            <StatCard
              label={t('CONNECTORS.DETAIL.LAST_24H_FAILED')}
              value={last24h}
              tone="error"
              testId="connector-last-24h-failed"
            />
          </div>

          {/* 24h activity chart */}
          <Surface variant="raised" className="p-4">
            <div className="flex items-center gap-2 mb-3">
              <Activity className="w-4 h-4 text-primary" />
              <h3 className="text-sm font-medium text-text">
                {t('CONNECTORS.DETAIL.ACTIVITY_24H')}
              </h3>
            </div>
            <TimeSeriesChart
              series={chartSeries}
              ariaLabel={t('CONNECTORS.DETAIL.ACTIVITY_24H')}
              emptyLabel={t('CONNECTORS.MONITORING.EMPTY_CHART')}
              colors={[
                'var(--color-primary)',
                'var(--color-secondary)',
                'var(--color-accent)',
                'var(--color-danger)',
              ]}
              formatTime={(ms: number) =>
                new Date(ms).toLocaleString(undefined, { hour: '2-digit', minute: '2-digit' })
              }
              formatValue={(v: number) => Math.round(v).toLocaleString()}
            />
          </Surface>

          {/* Recent failures preview → Debug tab with the object pre-traced */}
          <Surface variant="raised" className="p-4 space-y-3">
            <div className="flex items-center justify-between">
              <h3 className="text-sm font-medium text-text">
                {t('CONNECTORS.DETAIL.RECENT_FAILURES')}
              </h3>
              <Button size="sm" variant="ghost" onPress={() => onInvestigate()}>
                <Signal className="w-4 h-4 mr-1" />
                {t('CONNECTORS.DETAIL.DEBUG_CONSOLE')}
              </Button>
            </div>
            {failureRows.length === 0 ? (
              <p className="text-sm text-text-secondary">
                {t('CONNECTORS.DETAIL.NO_RECENT_FAILURES')}
              </p>
            ) : (
              <div className="space-y-1" data-testid="connector-recent-failures">
                {failureRows.map((inv, i) => (
                  <button
                    key={`${inv.objectKey}-${inv.timestamp}-${i}`}
                    type="button"
                    // A source connector's failure is a source's: its history is on Sources.
                    onClick={() =>
                      watchesSources ? onOpenSources() : onInvestigate(inv.objectKey)
                    }
                    className="flex w-full items-center justify-between gap-3 rounded-lg px-2 py-1.5 text-left transition-colors hover:bg-overlay-light focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
                  >
                    <span
                      className="min-w-0 flex-1 truncate font-mono text-xs text-text"
                      title={inv.objectKey}
                    >
                      {inv.objectKey}
                    </span>
                    <span className="shrink-0 font-mono text-xs text-status-error-text">
                      {inv.errorCode ?? ''}
                    </span>
                    <span className="shrink-0 text-xs text-text-secondary">{inv.timestamp}</span>
                  </button>
                ))}
              </div>
            )}
          </Surface>
        </>
      )}
    </div>
  );
}

// Main Page Component

function ConnectorDetailPage() {
  const { connectorId } = Route.useParams() as { connectorId: string };
  const { tab, storageUri } = Route.useSearch() as DetailSearch;
  const navigate = useNavigate();
  const { t } = useI18n(['settings', 'common']);

  // URL-synced tab (?tab=) — see `activeTab` below, once the connector's
  // capabilities are known.
  const setTab = useCallback(
    (next: DetailTab, nextStorageUri?: string) => {
      navigate({
        to: '/settings/connectors/$connectorId',
        params: { connectorId },
        search: {
          tab: next === 'overview' ? undefined : next,
          storageUri: nextStorageUri,
        },
        // eslint-disable-next-line @typescript-eslint/no-explicit-any -- Route tree regeneration will resolve this type
      } as any);
    },
    [navigate, connectorId]
  );

  // Modal state
  const [isEditOpen, setIsEditOpen] = useState(false);
  const [isUpgradeOpen, setIsUpgradeOpen] = useState(false);
  const [triggeredSyncJobId, setTriggeredSyncJobId] = useState<string | null>(null);
  // A manual sync is a full-scope, billable run: Sync Now confirms it first.
  const [isSyncConfirmOpen, setIsSyncConfirmOpen] = useState(false);

  // Data hooks
  const live = useConnectorLive();
  const {
    data: connectorData,
    isLoading,
    error,
  } = useConnector(connectorId, {
    // Fallback: while the connector is being created and the socket is not delivering,
    // read it again every few seconds. The poll stops once the run ends or the page unmounts.
    refetchInterval: (query) =>
      query.state.data?.status === 'provisioning' && !live?.isLive ? PROVISIONING_POLL_MS : false,
  });
  const connector = connectorData as Connector | undefined;
  // A connector being created has no worker yet: its stats and actions wait for it, and the
  // progress panel stands in. A failed creation keeps the panel, with Retry and Delete.
  const showsProvisioning = isProvisioning(connector) || hasProvisioningFailed(connector);
  const provisionConnector = useProvisionConnector();
  // What the connector's worker answers decides which actions and tabs it gets —
  // never its type.
  const canBrowse = hasCapability(connector, 'browse');
  const canSync = hasCapability(connector, 'sync');
  const canUpload = hasCapability(connector, 'upload');
  const canWatchSources = hasCapability(connector, 'sources');
  const typePage = connectorTypePage(connector?.connectorType);
  const sourcesWords = sourcesKeys(connector?.connectorType);
  const hasQueue = connector?.hasQueue === true;
  const { data: syncHistoryData } = useSyncHistory(canSync ? connectorId : '');
  const { data: versionStatus } = useConnectorVersionStatus(showsProvisioning ? '' : connectorId);
  const { data: health } = useConnectorHealth(showsProvisioning ? '' : connectorId);
  const { data: dlqSummary } = useDlqSummary(showsProvisioning ? '' : connectorId);
  const triggerSync = useTriggerSync();
  const testConnectivity = useTestConnectivity();
  const rollbackConnector = useRollbackConnector();
  const updateConnector = useUpdateConnector();

  // URL-synced tab (?tab=): deep-linkable, and the old /explorer + /debug
  // routes redirect here with it set. Overview is the unmarked default, and a tab
  // the connector has no capability for reads as it.
  const tabAvailable = (candidate: DetailTab) =>
    (candidate !== 'explorer' || canBrowse) &&
    (candidate !== 'sync-history' || canSync) &&
    (candidate !== 'sources' || canWatchSources);
  const activeTab: DetailTab = tab && tabAvailable(tab) ? tab : 'overview';

  // Real sync history only (no placeholder data — UI truthfulness).
  const syncHistory: SyncHistoryEntry[] = syncHistoryData ?? [];

  // Derived values
  const isUploadEnabled = canUpload && connector?.config?.uploadPermission === 'read_write';
  const deployedVersion = formatConnectorVersion(connector?.deployedVersion);
  const hasUpgrade = versionStatus?.canUpgrade ?? false;
  // Live queue + DLQ depth from real signals (no mocks).
  const queueDepth = health?.metrics?.messagesVisible ?? health?.metrics?.queueBacklog ?? 0;
  const dlqTotal = (dlqSummary?.sqsDlqDepth ?? 0) + (dlqSummary?.lambdaDlqDepth ?? 0);
  const { data: watchedSources } = useConnectorSources(canWatchSources ? connectorId : undefined);
  const sourceTotals = sourceCounts(watchedSources ?? []);
  const isPaused = connector?.status === 'inactive';
  // Waiting for the customer's setup: the API refuses pause, resume and sync (409), so they
  // are not offered. The setup panel says why and carries the way out.
  const waitingForSetup = isAwaitingSetup(connector);
  // "Setup details" can be opened again after activation, for a type that declares a setup.
  const [isSetupOpen, setIsSetupOpen] = useState(false);
  const showsSetupPanel = waitingForSetup || (isSetupOpen && hasSetup(connector));
  // Before the first copy: the count of what is in the source, and Start copy.
  const showsCount = showsCountPanel(connector);
  // Media Lake owns a managed connector's remote system (the intake bucket): it
  // cannot be deleted, so deleting is not offered.
  const isManaged = connector?.ownership === 'managed';
  // What the connector connects to: the settings fixed when it was created, labelled
  // by the declaration of the version it runs.
  const identity = identityParameters(connector?.declaration);

  // Handlers
  const handleBack = useCallback(() => {
    navigate({ to: '/settings/connectors' });
  }, [navigate]);

  // Jump into the Debug tab, optionally pre-tracing an object. Invocation rows
  // carry bare object keys; the trace endpoint expects a full storage URI.
  const handleInvestigate = useCallback(
    (objectKeyOrUri?: string) => {
      const uri =
        objectKeyOrUri && connector ? objectStorageUri(connector, objectKeyOrUri) : undefined;
      setTab('debug', uri);
    },
    [connector, setTab]
  );

  const handleSync = useCallback(() => {
    triggerSync.mutate(
      { connectorId, mode: 'copy' },
      {
        onSuccess: (data) => {
          if (data?.syncId) setTriggeredSyncJobId(data.syncId);
          toast.success(t('CONNECTORS.TOAST.SYNC_TRIGGERED'));
        },
        onError: (err) => {
          logger.error('[ConnectorDetail] Sync failed', { error: err });
          toast.error(t(provisioningRefusalKey(err, 'CONNECTORS.TOAST.SYNC_FAILED')));
        },
      }
    );
  }, [connectorId, triggerSync, t]);

  // The active sync job to show live progress for: the just-triggered one, or a job the
  // connector reports as active (survives a page reload). "NONE" is the idle sentinel.
  const activeSyncJobId =
    triggeredSyncJobId ||
    (connector?.activeSyncJobId && connector.activeSyncJobId !== 'NONE'
      ? connector.activeSyncJobId
      : '');

  // Poll the active job on every tab (the header badge shows it too) and, once it is
  // terminal, refresh the connector and sync history and drop the triggered id.
  const clearTriggeredSync = useCallback(() => setTriggeredSyncJobId(null), []);
  useActiveSyncJob(connectorId, activeSyncJobId, clearTriggeredSync);

  const handleTestConnectivity = useCallback(() => {
    testConnectivity.mutate(connectorId, {
      onSuccess: (result) => {
        const allPassed = result.canListBucket && result.canReadObjects;
        if (allPassed) {
          toast.success(t('CONNECTORS.DETAIL.TEST_PASSED'));
        } else {
          toast.error(t('CONNECTORS.DETAIL.TEST_FAILED'));
        }
      },
      onError: (err) => {
        logger.error('[ConnectorDetail] Connectivity test failed', { error: err });
        toast.error(t('CONNECTORS.DETAIL.TEST_FAILED'));
      },
    });
  }, [connectorId, testConnectivity, t]);

  // The editor awaits the save: a refusal keeps it open and shows what was refused.
  const handleSave = useCallback(
    async (updates: UpdateConnectorInput) => {
      if (!connector) return;
      try {
        await updateConnector.mutateAsync({ id: connector.connectorId, data: updates });
      } catch (err) {
        toast.error(t(provisioningRefusalKey(err, 'CONNECTORS.TOAST.UPDATE_FAILED')));
        throw err;
      }
      setIsEditOpen(false);
      toast.success(t('CONNECTORS.TOAST.UPDATE_SUCCESS'));
    },
    [connector, updateConnector, t]
  );

  const handleRollback = useCallback(() => {
    rollbackConnector.mutate(
      { connectorId },
      {
        onSuccess: () => toast.success(t('CONNECTORS.TOAST.ROLLBACK_SUCCESS')),
        onError: (err) => {
          logger.error('[ConnectorDetail] Rollback failed', { error: err });
          toast.error(t('CONNECTORS.TOAST.ROLLBACK_FAILED'));
        },
      }
    );
  }, [connectorId, rollbackConnector, t]);

  const handleTogglePause = useCallback(() => {
    if (!connector) return;
    const newStatus = isPaused ? 'active' : 'inactive';
    updateConnector.mutate(
      { id: connector.connectorId, data: { status: newStatus } },
      {
        onSuccess: () => toast.success(t('CONNECTORS.TOAST.UPDATE_SUCCESS')),
        onError: (err) =>
          toast.error(t(provisioningRefusalKey(err, 'CONNECTORS.TOAST.UPDATE_FAILED'))),
      }
    );
  }, [connector, isPaused, updateConnector, t]);

  // Deletion goes through the safeguarded dialog: disposition
  // choice + type-to-confirm, then the API's confirm:true two-phase contract.
  const [isDeleteDialogOpen, setIsDeleteDialogOpen] = useState(false);
  const handleDelete = useCallback(() => {
    setIsDeleteDialogOpen(true);
  }, [setIsDeleteDialogOpen]);

  const handleRetryProvisioning = useCallback(() => {
    provisionConnector.mutate(connectorId, {
      onSuccess: () => toast.success(t('CONNECTORS.PROVISIONING.RETRY_STARTED')),
      onError: (err) => {
        logger.error('[ConnectorDetail] Provision retry failed', { error: err });
        toast.error(t(provisioningRefusalKey(err, 'CONNECTORS.PROVISIONING.RETRY_FAILED')));
      },
    });
  }, [connectorId, provisionConnector, t]);

  // Loading state
  if (isLoading) {
    return (
      <div className="flex items-center justify-center py-24">
        <Spinner size="lg" />
      </div>
    );
  }

  // Error state
  if (error) {
    return (
      <div className="text-center py-24">
        <p className="text-lg text-danger">{t('common:ERRORS.LOAD_FAILED')}</p>
        <Button variant="ghost" onPress={handleBack} className="mt-4">
          <ArrowLeft className="w-4 h-4 mr-1.5" />
          {t('CONNECTORS.DETAIL.BACK')}
        </Button>
      </div>
    );
  }

  // Not found state
  if (!connector) {
    return (
      <div className="text-center py-24">
        <p className="text-lg text-text-secondary">{t('CONNECTORS.DETAIL.CONNECTOR_NOT_FOUND')}</p>
        <Button variant="ghost" onPress={handleBack} className="mt-4">
          <ArrowLeft className="w-4 h-4 mr-1.5" />
          {t('CONNECTORS.DETAIL.BACK')}
        </Button>
      </div>
    );
  }

  return (
    <motion.div
      initial={{ opacity: 0, y: 12 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.3 }}
      className="space-y-6"
      data-testid="connector-detail"
    >
      {/* ================================================================ */}
      {/* Header                                                          */}
      {/* ================================================================ */}
      <div className="flex items-start justify-between gap-4 flex-wrap">
        <div className="space-y-2">
          <div className="flex items-center gap-3 flex-wrap">
            <Button
              isIconOnly
              variant="ghost"
              onPress={handleBack}
              className="h-9 w-9"
              aria-label={t('CONNECTORS.DETAIL.BACK')}
            >
              <ArrowLeft className="w-4 h-4" />
            </Button>
            <h1 className="text-2xl font-bold text-text">{connector.name}</h1>
            <Chip size="sm" className="bg-primary/20 text-primary uppercase">
              {connector.connectorType}
            </Chip>
            {canUpload && (
              <Chip
                size="sm"
                className={clsx(
                  isUploadEnabled
                    ? 'bg-status-success-bg text-status-success-text'
                    : 'bg-status-warning-bg text-status-warning-text'
                )}
              >
                {isUploadEnabled
                  ? t('CONNECTORS.DETAIL.UPLOAD_ENABLED')
                  : t('CONNECTORS.DETAIL.READ_ONLY')}
              </Chip>
            )}
            <StatusChip status={connector.status} t={t} />
            {connector.satelliteMode && connector.deploymentRegion && (
              <Chip size="sm" className="bg-primary/10 text-primary">
                {t('CONNECTORS.SATELLITE.DEPLOYMENT_REGION', {
                  region: connector.deploymentRegion,
                })}
              </Chip>
            )}
            {connector.satelliteMode && (
              <Chip size="sm" className="bg-secondary/20 text-secondary">
                {t('CONNECTORS.SATELLITE.MODE')}
              </Chip>
            )}
            <ConnectorLiveBadge />
          </div>
          {connector.description && (
            <p className="text-sm text-text-secondary ml-12">{connector.description}</p>
          )}
          {connector.statusMessage && (
            <p className="text-xs text-text-secondary ml-12">{connector.statusMessage}</p>
          )}
          {connector.authorization?.state === 'lost' && (
            <div className="ml-12">
              <ConnectorAuthorizationLost authorization={connector.authorization} />
            </div>
          )}
        </div>

        {/* Right side actions — each offered by the capability that answers it; none
            while the connector is being created (the API refuses them with 409) */}
        {!showsProvisioning && (
          <div className="flex items-center gap-3">
            <PermissionGate action="update" subject="Connector">
              <Button variant="outline" size="sm" onPress={() => setIsEditOpen(true)}>
                <Pencil className="w-4 h-4 mr-1.5" />
                {t('common:ACTIONS.EDIT')}
              </Button>
            </PermissionGate>
            {canBrowse && (
              <PermissionGate action="update" subject="Connector">
                <Button
                  variant="ghost"
                  size="sm"
                  onPress={handleTestConnectivity}
                  isPending={testConnectivity.isPending}
                  aria-label={t('CONNECTORS.DETAIL.TEST_CONNECTIVITY')}
                >
                  <Signal className="w-4 h-4 mr-1.5" />
                  {testConnectivity.isPending
                    ? t('CONNECTORS.DETAIL.TESTING')
                    : t('CONNECTORS.DETAIL.TEST_CONNECTIVITY')}
                </Button>
              </PermissionGate>
            )}
            {hasSetup(connector) && !waitingForSetup && (
              <Button
                variant="ghost"
                size="sm"
                onPress={() => setIsSetupOpen((open) => !open)}
                data-testid="setup-details-toggle"
              >
                <ListChecks className="w-4 h-4 mr-1.5" aria-hidden="true" />
                {t('CONNECTORS.SETUP.DETAILS')}
              </Button>
            )}
            {canSync && !waitingForSetup && (
              <PermissionGate action="update" subject="Connector">
                <Button
                  onPress={() => setIsSyncConfirmOpen(true)}
                  isPending={triggerSync.isPending}
                  isDisabled={connector.status === 'syncing'}
                  className={clsx('bg-primary text-text-on-primary')}
                  aria-label={t('CONNECTORS.DETAIL.SYNC_NOW')}
                >
                  <RefreshCw className="w-4 h-4 mr-1.5" />
                  {t('CONNECTORS.DETAIL.SYNC_NOW')}
                </Button>
              </PermissionGate>
            )}
          </div>
        )}
      </div>

      {showsProvisioning && (
        <ConnectorProvisioningPanel
          connector={connector}
          onRetry={handleRetryProvisioning}
          isRetrying={provisionConnector.isPending}
          onDelete={handleDelete}
        />
      )}

      {!showsProvisioning && showsSetupPanel && <ConnectorSetupPanel connector={connector} />}

      {!showsProvisioning && showsCount && (
        <ConnectorCountPanel connector={connector} onSyncStarted={setTriggeredSyncJobId} />
      )}

      {!showsProvisioning && (
        <>
          {/* ================================================================ */}
          {/* Quick Stats Row                                                  */}
          {/* ================================================================ */}
          <div className="grid grid-cols-1 sm:grid-cols-2 xl:grid-cols-4 gap-4">
            {/* What it connects to: the settings fixed at create, as the type labels
            them — a bucket and region, a store and Source. */}
            {identity.length > 0 && (
              <Surface
                variant="card"
                className="p-4 sm:col-span-2"
                data-testid="connector-identity"
              >
                <div className="flex items-center justify-between gap-2 mb-2">
                  <div className="flex items-center gap-2 text-text-secondary">
                    <Database className="w-5 h-5" aria-hidden="true" />
                    <span className="text-xs">{t('CONNECTORS.DETAIL.CONNECTS_TO')}</span>
                  </div>
                  {canBrowse && (
                    <Button size="sm" variant="ghost" onPress={() => setTab('explorer')}>
                      <FolderSearch className="w-4 h-4 mr-1" aria-hidden="true" />
                      {t('CONNECTORS.DETAIL.TAB_EXPLORER')}
                    </Button>
                  )}
                </div>
                <ConnectorSettingsList
                  parameters={identity}
                  config={connector.config}
                  variant="compact"
                  skipEmpty="all"
                />
              </Surface>
            )}
            {hasQueue && (
              <QuickStatCard
                icon={<ListOrdered className="w-5 h-5" />}
                label={t('CONNECTORS.DETAIL.QUEUE_DLQ')}
                value={
                  <span>
                    <span className="text-lg font-bold">{queueDepth}</span>
                    {' / '}
                    <span
                      className={clsx(
                        'text-lg font-bold',
                        dlqTotal > 0 && 'text-status-error-text'
                      )}
                    >
                      {dlqTotal}
                    </span>
                  </span>
                }
                onPress={() => setTab('debug')}
              />
            )}
            {canWatchSources && (
              <QuickStatCard
                icon={<Radio className="w-5 h-5" />}
                label={t(sourcesWords.quickStat)}
                value={
                  <span data-testid="connector-quick-sources">
                    <span className="text-lg font-bold">
                      {sourceTotals[sourcesWords.quickStatCount]}
                    </span>
                    {' / '}
                    <span
                      className={clsx(
                        'text-lg font-bold',
                        sourceTotals.failing > 0 && 'text-status-error-text'
                      )}
                    >
                      {sourceTotals.failing}
                    </span>
                  </span>
                }
                onPress={() => setTab('sources')}
              />
            )}
            <QuickStatCard
              icon={<ArrowUpCircle className="w-5 h-5" />}
              label={t('CONNECTORS.DETAIL.VERSION')}
              value={
                <span className="flex items-center gap-1.5">
                  {deployedVersion}
                  {hasUpgrade && (
                    <Chip size="sm" className="bg-primary/20 text-primary text-[10px] px-1.5">
                      {t('CONNECTORS.DETAIL.UPGRADE_AVAILABLE')}
                    </Chip>
                  )}
                </span>
              }
              accent={hasUpgrade}
              onPress={() => setTab('version-history')}
            />
          </div>

          {/* A webhook-mode connector's store webhook: its state and the key rotation. */}
          {connector.webhook && <ConnectorWebhookStatus connector={connector} />}

          {/* ================================================================ */}
          {/* Tabbed Content Area                                              */}
          {/* ================================================================ */}
          <Surface variant="card" className="p-6">
            <Tabs
              selectedKey={activeTab}
              onSelectionChange={(key) => setTab(key as DetailTab)}
              aria-label={t('CONNECTORS.DETAIL.TAB_OVERVIEW')}
            >
              <TabList aria-label={t('CONNECTORS.DETAIL.TAB_OVERVIEW')}>
                <Tab id="overview">
                  <div className="flex items-center gap-1.5">
                    <Activity className="w-4 h-4" />
                    {t('CONNECTORS.DETAIL.TAB_OVERVIEW')}
                  </div>
                </Tab>
                {canWatchSources && (
                  <Tab id="sources">
                    <div className="flex items-center gap-1.5">
                      <Radio className="w-4 h-4" />
                      {t(sourcesWords.tab)}
                    </div>
                  </Tab>
                )}
                {canBrowse && (
                  <Tab id="explorer">
                    <div className="flex items-center gap-1.5">
                      <FolderSearch className="w-4 h-4" />
                      {t('CONNECTORS.DETAIL.TAB_EXPLORER')}
                    </div>
                  </Tab>
                )}
                <Tab id="debug">
                  <div className="flex items-center gap-1.5">
                    <Signal className="w-4 h-4" />
                    {t('CONNECTORS.DETAIL.TAB_DEBUG')}
                  </div>
                </Tab>
                <Tab id="configuration">
                  <div className="flex items-center gap-1.5">
                    <ShieldCheck className="w-4 h-4" />
                    {t('CONNECTORS.DETAIL.TAB_CONFIGURATION')}
                  </div>
                </Tab>
                {canSync && (
                  <Tab id="sync-history">
                    <div className="flex items-center gap-1.5">
                      <RefreshCw className="w-4 h-4" />
                      {t('CONNECTORS.DETAIL.TAB_SYNC_HISTORY')}
                    </div>
                  </Tab>
                )}
                <Tab id="version-history">
                  <div className="flex items-center gap-1.5">
                    <ArrowUpCircle className="w-4 h-4" />
                    {t('CONNECTORS.DETAIL.TAB_VERSION_HISTORY')}
                  </div>
                </Tab>
              </TabList>

              <TabPanel id="overview">
                <OverviewTab
                  connectorId={connectorId}
                  hasQueue={hasQueue}
                  watchesSources={canWatchSources}
                  onInvestigate={handleInvestigate}
                  onOpenSources={() => setTab('sources')}
                  copiesOverview={
                    connector && showsCopiesOverview(connector) ? (
                      <CopiesOverview connector={connector} />
                    ) : undefined
                  }
                  typeOverview={
                    typePage.overview === 'box' ? (
                      <BoxOverview
                        connector={connector}
                        syncHistory={syncHistory}
                        canSyncNow={canSync && connector.status === 'active'}
                        onSyncNow={() => setIsSyncConfirmOpen(true)}
                        onOpenSources={() => setTab('sources')}
                      />
                    ) : undefined
                  }
                  t={t}
                />
              </TabPanel>

              {canWatchSources && (
                <TabPanel id="sources">
                  <ConnectorSourcesSection
                    connectorId={connectorId}
                    declaration={connector?.declaration}
                    connectorType={connector?.connectorType}
                    capabilities={connector?.capabilities}
                    canSyncSources={
                      canSyncSources(connector) &&
                      connector?.status === 'active' &&
                      !activeSyncJobId
                    }
                    onSyncStarted={setTriggeredSyncJobId}
                    previewIntegrationId={
                      hasCapability(connector, 'source_preview')
                        ? previewIntegrationId(
                            formParameters(connector?.declaration?.parameters),
                            connector?.config
                          )
                        : null
                    }
                  />
                </TabPanel>
              )}

              {canBrowse && (
                <TabPanel id="explorer">
                  <div className="pt-4">
                    {/* Read-write path management is gated on connectors:update,
                    mirroring the standalone explorer page this tab replaces. */}
                    <PermissionGate
                      action="update"
                      subject="Connector"
                      showFallback
                      fallback={<ConnectorExplorer connector={connector} readWrite={false} />}
                    >
                      <ConnectorExplorer connector={connector} readWrite />
                    </PermissionGate>
                  </div>
                </TabPanel>
              )}

              <TabPanel id="debug">
                <div className="pt-4">
                  {/* keyed on the deep-linked object so a new ?storageUri= re-seeds
                  the console's trace input (it captures the initial value). */}
                  <DebugConsole
                    key={storageUri ?? 'debug'}
                    connectorId={connectorId}
                    initialStorageUri={storageUri}
                    canTrace={canBrowse}
                    hasBreaker={connector.hasBreaker === true}
                    capabilities={connector.capabilities}
                  />
                </div>
              </TabPanel>

              <TabPanel id="configuration">
                <ConfigurationTab
                  connector={connector}
                  deployedVersion={deployedVersion}
                  onEdit={() => setIsEditOpen(true)}
                  t={t}
                />
              </TabPanel>

              {canSync && (
                <TabPanel id="sync-history">
                  <div className="space-y-4 pt-4">
                    {activeSyncJobId ? (
                      <ConnectorSyncProgress
                        connectorId={connectorId}
                        jobId={activeSyncJobId}
                        onDone={() => setTriggeredSyncJobId(null)}
                      />
                    ) : null}
                    <SyncHistoryTab
                      connectorId={connectorId}
                      engine={syncEngine(connector)}
                      syncHistory={syncHistory}
                      t={t}
                    />
                  </div>
                </TabPanel>
              )}

              <TabPanel id="version-history">
                <VersionHistoryTab
                  previousVersions={versionStatus?.previousVersions ?? []}
                  hasUpgrade={hasUpgrade}
                  connectorId={connectorId}
                  onUpgrade={() => setIsUpgradeOpen(true)}
                  onRollback={handleRollback}
                  isRollingBack={rollbackConnector.isPending}
                  t={t}
                />
              </TabPanel>
            </Tabs>
          </Surface>

          {/* ================================================================ */}
          {/* Action Bar                                                       */}
          {/* ================================================================ */}
          <div className="flex items-center justify-between pt-2">
            {isManaged ? (
              <span />
            ) : (
              <PermissionGate action="delete" subject="Connector">
                <Button
                  variant="ghost"
                  size="sm"
                  onPress={handleDelete}
                  className={clsx('border-danger/40 text-danger hover:bg-danger/10')}
                  aria-label={t('CONNECTORS.DETAIL.DELETE_CONNECTOR')}
                >
                  <Trash2 className="w-4 h-4 mr-1.5" />
                  {t('CONNECTORS.DETAIL.DELETE_CONNECTOR')}
                </Button>
              </PermissionGate>
            )}
            {!waitingForSetup && (
              <PermissionGate action="update" subject="Connector">
                <Button
                  variant="ghost"
                  size="sm"
                  onPress={handleTogglePause}
                  isPending={updateConnector.isPending}
                  aria-label={
                    isPaused
                      ? t('CONNECTORS.DETAIL.RESUME_CONNECTOR')
                      : t('CONNECTORS.DETAIL.PAUSE_CONNECTOR')
                  }
                >
                  {isPaused ? (
                    <>
                      <Play className="w-4 h-4 mr-1.5" />
                      {t('CONNECTORS.DETAIL.RESUME_CONNECTOR')}
                    </>
                  ) : (
                    <>
                      <Pause className="w-4 h-4 mr-1.5" />
                      {t('CONNECTORS.DETAIL.PAUSE_CONNECTOR')}
                    </>
                  )}
                </Button>
              </PermissionGate>
            )}
          </div>
        </>
      )}

      {/* ================================================================ */}
      {/* Modals                                                           */}
      {/* ================================================================ */}
      <ConnectorEditModal
        connector={connector}
        isOpen={isEditOpen}
        onClose={() => setIsEditOpen(false)}
        onSave={handleSave}
      />

      <UpgradeVersionModal
        isOpen={isUpgradeOpen}
        onClose={() => setIsUpgradeOpen(false)}
        connectorId={connectorId}
        onUpgradeComplete={() => setIsUpgradeOpen(false)}
      />

      {connector && (
        <SyncConfirmDialog
          connector={connector}
          isOpen={isSyncConfirmOpen}
          onClose={() => setIsSyncConfirmOpen(false)}
          onConfirm={handleSync}
        />
      )}

      <DeleteConnectorDialog
        connector={connector ?? null}
        isOpen={isDeleteDialogOpen}
        onClose={() => setIsDeleteDialogOpen(false)}
        onDeleted={() => navigate({ to: '/settings/connectors' })}
      />
    </motion.div>
  );
}
