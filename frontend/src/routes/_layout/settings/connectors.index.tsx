/**
 * Storage Connectors List Page (v2 Redesign)
 *
 * Composes: Dashboard summary, filter bar, connector card grid,
 * new connector wizard. Edit opens the editor in place.
 *
 * Route: /settings/connectors (index)
 */

import { createFileRoute, useNavigate } from '@tanstack/react-router';
import { useState, useMemo, useCallback } from 'react';
import { useI18n } from '@/i18n';
import { Button, Chip, Spinner, toast } from '@/shared/components/ui/primitives';
import { Plus, AlertTriangle, Activity, CheckCircle2, XCircle } from 'lucide-react';
import { motion } from 'framer-motion';
import clsx from 'clsx';
import { logger } from '@/utils/logger';

import { PermissionGate } from '@/authorization';
import { ConnectorsDashboard } from '@/features/connectors/components/ConnectorsDashboard';
import { ConnectorLiveBadge } from '@/features/connectors/components/ConnectorLiveBadge';
import {
  ConnectorsFilterBar,
  type ConnectorFilterKey,
} from '@/features/connectors/components/ConnectorsFilterBar';
import { StorageConnectorCard } from '@/features/connectors/components/StorageConnectorCard';
import { ConnectorModal } from '@/features/connectors/components/ConnectorModal';
import { UpgradeVersionModal } from '@/features/connectors/components/UpgradeVersionModal';
import { DeleteConnectorDialog } from '@/features/connectors/components/DeleteConnectorDialog';
import { ConnectorEditModal } from '@/features/connectors/components/ConnectorEditModal';

import {
  useConnectors,
  useCreateConnector,
  useUpdateConnector,
  useTriggerSync,
  useEnableConnector,
  useDisableConnector,
  useUpgradableConnectorIds,
} from '@/features/connectors/api';
import { useIsCreateModalOpen, useConnectorActions } from '@/features/connectors/store';
import { hasCapability } from '@/features/connectors/model/settings';
import { provisioningRefusalKey } from '@/features/connectors/model/provisioning';
import { isAwaitingSetup } from '@/features/connectors/model/setup';
import {
  fleetSortRank,
  useFleetHealth,
  type ConnectorFleetStatus,
} from '@/features/connectors/hooks/useFleetHealth';
import type {
  Connector,
  CreateConnectorInput,
  UpdateConnectorInput,
} from '@/features/connectors/types';

export const Route = createFileRoute('/_layout/settings/connectors/')({
  component: ConnectorsListPage,
});

const gridVariants = {
  hidden: { opacity: 0 },
  visible: { opacity: 1, transition: { staggerChildren: 0.08 } },
};

function ConnectorsListPage() {
  const { t } = useI18n(['settings', 'common']);
  const navigate = useNavigate();

  const isModalOpen = useIsCreateModalOpen();
  const { openCreateModal, closeCreateModal } = useConnectorActions();

  const [activeFilter, setActiveFilter] = useState<ConnectorFilterKey>('all');
  const [upgradeConnectorId, setUpgradeConnectorId] = useState<string | null>(null);
  const [deleteTarget, setDeleteTarget] = useState<Connector | null>(null);
  const [editTarget, setEditTarget] = useState<Connector | null>(null);

  const { data: connectorsData, isLoading, error } = useConnectors();
  const connectors = useMemo(() => (connectorsData ?? []) as Connector[], [connectorsData]);

  // Live queue/DLQ gauges are subscribed by the connectors LAYOUT route
  // (shared with the detail page); this page only renders the degrade badge
  // via <ConnectorLiveBadge />.

  const createMutation = useCreateConnector();
  const updateMutation = useUpdateConnector();
  const syncMutation = useTriggerSync();
  const enableMutation = useEnableConnector();
  const disableMutation = useDisableConnector();

  const connectorIds = useMemo(() => connectors.map((c) => c.connectorId), [connectors]);
  const upgradable = useUpgradableConnectorIds(connectorIds);

  const filterCounts = useMemo(() => {
    const healthy = connectors.filter((c) => c.status === 'active').length;
    // A connector waiting for its setup needs a person to act, so it counts here; it is
    // not an alert, so it stays out of the critical count.
    const attention = connectors.filter(
      (c) => c.status === 'error' || c.status === 'inactive' || isAwaitingSetup(c)
    ).length;
    // A paused connector needs attention, but pausing is an operator's choice, not an
    // alert: the critical count is connectors in error only.
    const critical = connectors.filter((c) => c.status === 'error').length;
    return { all: connectors.length, healthy, attention, critical, updates: upgradable.size };
  }, [connectors, upgradable]);

  // Waiting connectors are out of the health rollup (their band does not apply), so they
  // get a count of their own beside it.
  const awaitingSetupCount = connectors.filter((c) => isAwaitingSetup(c)).length;

  const filteredConnectors = useMemo(() => {
    switch (activeFilter) {
      case 'healthy':
        return connectors.filter((c) => c.status === 'active');
      case 'attention':
        return connectors.filter(
          (c) => c.status === 'error' || c.status === 'inactive' || isAwaitingSetup(c)
        );
      case 'updates':
        return connectors.filter((c) => upgradable.has(c.connectorId));
      default:
        return connectors;
    }
  }, [connectors, activeFilter, upgradable]);

  // Fleet health rollup: derive each connector's health band + tenant-isolated
  // counts, then surface degraded/error connectors first.
  const fleet = useFleetHealth(connectors);
  const sortedConnectors = useMemo(() => {
    // A connector missing from the map has told us nothing, so it sorts as `unknown`
    // rather than as healthy — it must not be pushed to the bottom of the list as
    // though it had been checked and found fine.
    const neutral: ConnectorFleetStatus = {
      band: 'unknown',
      lifecycle: 'active',
      showsBand: true,
    };
    return [...filteredConnectors].sort(
      (a, b) =>
        fleetSortRank(fleet.statusById[a.connectorId] ?? neutral) -
        fleetSortRank(fleet.statusById[b.connectorId] ?? neutral)
    );
  }, [filteredConnectors, fleet]);

  // The wizard awaits the create: a refusal keeps it open and shows what was refused.
  const handleCreate = useCallback(
    async (input: CreateConnectorInput) => {
      logger.info('[ConnectorsPage] Creating connector', {
        name: input.name,
        connectorType: input.connectorType,
      });
      let created: Connector | undefined;
      try {
        created = await createMutation.mutateAsync(input);
      } catch (err: unknown) {
        logger.error('[ConnectorsPage] Create failed', {
          error: err instanceof Error ? err.message : String(err),
        });
        toast.error(t('CONNECTORS.TOAST.CREATE_FAILED'));
        throw err;
      }
      logger.info('[ConnectorsPage] Create succeeded');
      closeCreateModal();
      toast.success(t('CONNECTORS.PROVISIONING.ACCEPTED'));
      // The create is accepted, not finished: open the new connector's page, where its
      // setup progress shows. A connector that watches sources does nothing until it is
      // given some, so its page opens on them (the progress shows until it is ready).
      if (created) {
        const watchesSources =
          hasCapability(created, 'sources') ||
          created.declaration?.capabilities?.includes('sources');
        navigate({
          to: '/settings/connectors/$connectorId' as string,
          params: { connectorId: created.connectorId } as Record<string, string>,
          ...(watchesSources ? { search: { tab: 'sources' } as Record<string, string> } : {}),
        });
      }
    },
    [createMutation, closeCreateModal, navigate, t]
  );

  const handleSync = useCallback(
    (id: string) => {
      syncMutation.mutate(
        { connectorId: id, mode: 'copy' },
        {
          onSuccess: () => toast.success(t('CONNECTORS.TOAST.SYNC_TRIGGERED')),
          onError: (err: unknown) =>
            toast.error(t(provisioningRefusalKey(err, 'CONNECTORS.TOAST.SYNC_FAILED'))),
        }
      );
    },
    [syncMutation, t]
  );

  // "Edit" edits in place — the card button opens the editor directly instead
  // of bouncing through the detail page (UX finding from the per-role QA pass).
  const handleEdit = useCallback((connector: Connector) => {
    setEditTarget(connector);
  }, []);

  // The editor awaits the save: a refusal keeps it open and shows what was refused.
  const handleSaveEdit = useCallback(
    async (updates: UpdateConnectorInput) => {
      if (!editTarget) return;
      try {
        await updateMutation.mutateAsync({ id: editTarget.connectorId, data: updates });
      } catch (err: unknown) {
        toast.error(t(provisioningRefusalKey(err, 'CONNECTORS.TOAST.UPDATE_FAILED')));
        throw err;
      }
      setEditTarget(null);
      toast.success(t('CONNECTORS.TOAST.UPDATE_SUCCESS'));
    },
    [editTarget, updateMutation, t]
  );

  // Deletion goes through the safeguarded dialog — the API's
  // two-phase contract only deletes on `confirm: true` + a disposition mode,
  // so a direct un-confirmed mutation would no-op while toasting success.
  const handleDelete = useCallback(
    (id: string) => {
      setDeleteTarget(connectors.find((c) => c.connectorId === id) ?? null);
    },
    [connectors]
  );

  const handleUpgrade = useCallback((id: string) => {
    setUpgradeConnectorId(id);
  }, []);

  const handleToggleActive = useCallback(
    (connector: Connector) => {
      const isActive = connector.status === 'active';
      const mutation = isActive ? disableMutation : enableMutation;
      mutation.mutate(connector.connectorId, {
        onSuccess: () =>
          toast.success(
            t(isActive ? 'CONNECTORS.TOAST.DISABLE_SUCCESS' : 'CONNECTORS.TOAST.ENABLE_SUCCESS')
          ),
        onError: (err: unknown) => {
          logger.error('[Connectors] toggle failed', { error: err });
          toast.error(
            t(
              provisioningRefusalKey(
                err,
                isActive ? 'CONNECTORS.TOAST.DISABLE_FAILED' : 'CONNECTORS.TOAST.ENABLE_FAILED'
              )
            )
          );
        },
      });
    },
    [disableMutation, enableMutation, t]
  );

  return (
    <div className="space-y-6">
      <div
        className="flex items-center justify-between flex-wrap gap-4"
        data-onboarding="connectors-header"
      >
        <div>
          <h1 className="text-2xl font-bold text-text">{t('CONNECTORS.TITLE')}</h1>
          <p className="text-sm text-text-secondary mt-1">{t('CONNECTORS.DESC')}</p>
        </div>
        <div className="flex items-center gap-3">
          <Button
            variant="outline"
            aria-label={t('CONNECTORS.MONITORING.NAV')}
            onPress={() => navigate({ to: '/settings/connectors/monitoring' })}
            data-onboarding="connectors-monitoring"
          >
            <Activity className="w-4 h-4 mr-1.5" />
            {t('CONNECTORS.MONITORING.NAV')}
          </Button>
          <PermissionGate action="create" subject="Connector">
            <Button
              className={clsx('bg-primary text-text-on-primary')}
              onPress={openCreateModal}
              data-testid="new-connector-btn"
              data-onboarding="connectors-new"
            >
              <Plus className="w-4 h-4 mr-1.5" />
              {t('CONNECTORS.NEW_CONNECTOR')}
            </Button>
          </PermissionGate>
        </div>
      </div>

      {!isLoading && connectors.length > 0 && (
        <div
          role="status"
          aria-label={t('CONNECTORS.HEALTH_ROLLUP.ARIA')}
          className="flex items-center gap-2 flex-wrap"
        >
          <Chip size="sm" className="gap-1 bg-status-success-bg text-status-success-text">
            <CheckCircle2 className="w-3.5 h-3.5" aria-hidden="true" />
            {t('CONNECTORS.HEALTH_ROLLUP.HEALTHY', { count: fleet.counts.healthy })}
          </Chip>
          <Chip size="sm" className="gap-1 bg-status-warning-bg text-status-warning-text">
            <AlertTriangle className="w-3.5 h-3.5" aria-hidden="true" />
            {t('CONNECTORS.HEALTH_ROLLUP.DEGRADED', { count: fleet.counts.degraded })}
          </Chip>
          <Chip size="sm" className="gap-1 bg-status-error-bg text-status-error-text">
            <XCircle className="w-3.5 h-3.5" aria-hidden="true" />
            {t('CONNECTORS.HEALTH_ROLLUP.ERROR', { count: fleet.counts.error })}
          </Chip>
          {awaitingSetupCount > 0 && (
            <Chip
              size="sm"
              className="gap-1 bg-status-neutral-bg text-status-neutral-text"
              data-testid="health-rollup-awaiting-setup"
            >
              {t('CONNECTORS.HEALTH_ROLLUP.AWAITING_SETUP', { count: awaitingSetupCount })}
            </Chip>
          )}
          <ConnectorLiveBadge />
        </div>
      )}

      {!isLoading && connectors.length > 0 && (
        <ConnectorsDashboard
          connectors={connectors}
          criticalAlerts={filterCounts.critical}
          updatesAvailable={filterCounts.updates}
        />
      )}

      {!isLoading && connectors.length > 0 && (
        <ConnectorsFilterBar
          activeFilter={activeFilter}
          counts={filterCounts}
          onFilterChange={setActiveFilter}
        />
      )}

      {isLoading && (
        <div className="flex items-center justify-center py-16">
          <Spinner size="lg" />
        </div>
      )}

      {error && (
        <div className="text-center py-16">
          <p className="text-lg text-danger">{t('common:ERRORS.LOAD_FAILED')}</p>
          <p className="text-sm text-text-secondary mt-1">{String(error)}</p>
        </div>
      )}

      {!isLoading && !error && connectors.length === 0 && (
        <div className="text-center py-16">
          <p className="text-lg text-text-secondary">{t('CONNECTORS.EMPTY_TITLE')}</p>
          <p className="text-sm text-text-secondary mt-1">{t('CONNECTORS.EMPTY_DESC')}</p>
          <PermissionGate action="create" subject="Connector">
            <Button
              className={clsx('bg-primary text-text-on-primary mt-4')}
              onPress={openCreateModal}
            >
              <Plus className="w-4 h-4 mr-1.5" />
              {t('CONNECTORS.NEW_CONNECTOR')}
            </Button>
          </PermissionGate>
        </div>
      )}

      {!isLoading && sortedConnectors.length > 0 && (
        <motion.div
          variants={gridVariants}
          initial="hidden"
          animate="visible"
          className="grid grid-cols-1 lg:grid-cols-2 xl:grid-cols-3 gap-4"
          data-onboarding="connectors-list"
        >
          {sortedConnectors.map((connector) => (
            <StorageConnectorCard
              key={connector.connectorId}
              connector={connector}
              onSync={handleSync}
              onEdit={handleEdit}
              onDelete={handleDelete}
              onUpgrade={handleUpgrade}
              canUpgrade={upgradable.has(connector.connectorId)}
              onToggleActive={handleToggleActive}
              isTogglingActive={
                (enableMutation.isPending || disableMutation.isPending) &&
                (enableMutation.variables === connector.connectorId ||
                  disableMutation.variables === connector.connectorId)
              }
            />
          ))}
        </motion.div>
      )}

      {/*
        Remount the modal each time it opens so its internal form state starts
        clean. This covers every close path — including a successful create,
        which closes via the store without going through the modal's own
        cancel handler.
      */}
      <ConnectorModal
        key={isModalOpen ? 'open' : 'closed'}
        isOpen={isModalOpen}
        onClose={closeCreateModal}
        onCreate={handleCreate}
        isPending={createMutation.isPending}
      />

      {upgradeConnectorId && (
        <UpgradeVersionModal
          isOpen={!!upgradeConnectorId}
          onClose={() => setUpgradeConnectorId(null)}
          connectorId={upgradeConnectorId}
          onUpgradeComplete={() => setUpgradeConnectorId(null)}
        />
      )}
      <DeleteConnectorDialog
        connector={deleteTarget}
        isOpen={!!deleteTarget}
        onClose={() => setDeleteTarget(null)}
      />
      {editTarget && (
        <ConnectorEditModal
          connector={editTarget}
          isOpen={!!editTarget}
          onClose={() => setEditTarget(null)}
          onSave={handleSaveEdit}
        />
      )}
    </div>
  );
}
