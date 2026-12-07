/**
 * ConnectorVersionStatus Component
 *
 * Displays version information and upgrade/rollback controls for a connector.
 */

import { useState } from 'react';
import { Spinner, Separator, Button, Card, Chip, Tooltip } from '@/config/design-system';
import { surfaceClasses } from '@/config/surface';
import { useI18n } from '@/i18n';
import { ArrowUpCircle, Undo2, AlertTriangle, CheckCircle, Clock } from 'lucide-react';
import { clsx } from 'clsx';
import { useConnectorVersionStatus, useUpgradeConnector, useRollbackConnector } from '../api';
import { UpdateAvailabilityChip } from '@/shared/components/updateAvailability/UpdateAvailabilityChip';
import { connectorVersionStatusToUpdateAvailability } from '../model/versionUpdateAvailability';
import { formatRelativeTime } from '@/features/asset-detail/utils/metadata-formatters';
import type { PreviousVersion } from '../types';

export interface ConnectorVersionStatusProps {
  /** Connector ID */
  connectorId: string;
  /** Previous versions from connector record */
  previousVersions?: PreviousVersion[];
  /** Callback when upgrade completes */
  onUpgradeComplete?: () => void;
  /** Callback when rollback completes */
  onRollbackComplete?: () => void;
}

/** Format version string for display (remove type prefix) */
function formatVersion(version: string): string {
  const parts = version.split('#');
  return parts.length > 1 ? parts[1] : version;
}

export function ConnectorVersionStatus({
  connectorId,
  previousVersions = [],
  onUpgradeComplete,
  onRollbackComplete,
}: ConnectorVersionStatusProps) {
  const { t } = useI18n(['settings', 'common']);
  const [showHistory, setShowHistory] = useState(false);

  // Fetch version status
  const { data: status, isLoading, error } = useConnectorVersionStatus(connectorId);

  // Mutations
  const upgrade = useUpgradeConnector();
  const rollback = useRollbackConnector();

  const handleUpgrade = async () => {
    await upgrade.mutateAsync({ connectorId });
    onUpgradeComplete?.();
  };

  const handleRollback = async () => {
    await rollback.mutateAsync({ connectorId });
    onRollbackComplete?.();
  };

  if (isLoading) {
    return (
      <div className="flex items-center justify-center p-4">
        <Spinner size="sm" />
      </div>
    );
  }

  if (error || !status) {
    return <div className="text-sm text-status-error-text">{t('common:ERRORS.LOAD_FAILED')}</div>;
  }

  const hasUpgrade = status.canUpgrade;
  const hasBreakingChange = status.breakingChange;
  const canRollback = previousVersions.length > 0;

  return (
    <Card className={clsx(surfaceClasses('card'), 'p-4 space-y-4')}>
      {/* Current Version */}
      <div className="flex items-center justify-between">
        <div className="space-y-1">
          <span className="text-xs font-medium text-text-secondary">
            {t('CONNECTORS.VERSION.CURRENT')}
          </span>
          <div className="flex items-center gap-2">
            <span className="text-lg font-semibold text-text">
              {formatVersion(status.current.version)}
            </span>
            <Chip size="sm" color="success">
              <CheckCircle className="w-3 h-3 mr-1" />
              {t('CONNECTORS.VERSION.DEPLOYED')}
            </Chip>
          </div>
          <div className="flex items-center gap-1 text-xs text-text-secondary">
            <Clock className="w-3 h-3" />
            {formatRelativeTime(new Date(status.current.deployedAt).getTime())}
          </div>
        </div>
      </div>

      <Separator className="bg-border" />

      {/* Available Version */}
      {hasUpgrade && (
        <div className="space-y-2">
          <div className="flex items-center justify-between">
            <div className="space-y-1">
              <span className="text-xs font-medium text-text-secondary">
                {t('CONNECTORS.VERSION.AVAILABLE')}
              </span>
              <div className="flex items-center gap-2">
                <span className="text-lg font-semibold text-text">
                  {formatVersion(status.available.version)}
                </span>
                {/* The one shared version-status chip (update-availability
                    standardization): the connector maps its own build-version
                    status onto the shared shape and renders the same nudge every
                    resource does. */}
                <UpdateAvailabilityChip
                  surface="row"
                  item={connectorVersionStatusToUpdateAvailability(status)}
                />
                {hasBreakingChange && (
                  <Tooltip>
                    <Tooltip.Trigger>
                      <Chip size="sm" color="warning">
                        <AlertTriangle className="w-3 h-3 mr-1" />
                        {t('CONNECTORS.VERSION.BREAKING_CHANGE')}
                      </Chip>
                    </Tooltip.Trigger>
                    <Tooltip.Content>{t('CONNECTORS.VERSION.BREAKING_TOOLTIP')}</Tooltip.Content>
                  </Tooltip>
                )}
              </div>
              <div className="flex items-center gap-1 text-xs text-text-secondary">
                <Clock className="w-3 h-3" />
                {t('CONNECTORS.VERSION.RELEASED')}{' '}
                {formatRelativeTime(new Date(status.available.releaseDate).getTime())}
              </div>
            </div>
          </div>

          {/* Upgrade Button */}
          <Button
            size="sm"
            variant={hasBreakingChange ? 'secondary' : 'primary'}
            onPress={handleUpgrade}
            isPending={upgrade.isPending}
            isDisabled={upgrade.isPending || rollback.isPending}
            className={clsx(
              'w-full',
              hasBreakingChange && 'bg-warning/20 text-warning hover:bg-warning/30'
            )}
          >
            <ArrowUpCircle className="w-4 h-4 mr-1" />
            {hasBreakingChange
              ? t('CONNECTORS.VERSION.UPGRADE_BREAKING')
              : t('CONNECTORS.VERSION.UPGRADE')}
          </Button>
        </div>
      )}

      {/* No Update Available */}
      {!hasUpgrade && (
        <div className="flex items-center gap-2 text-sm text-status-success-text">
          <CheckCircle className="w-4 h-4" />
          {t('CONNECTORS.VERSION.UP_TO_DATE')}
        </div>
      )}

      {/* Rollback Section */}
      {canRollback && (
        <>
          <Separator className="bg-border" />
          <div className="space-y-2">
            <button
              type="button"
              onClick={() => setShowHistory(!showHistory)}
              className={clsx(
                'flex items-center gap-1 text-xs font-medium',
                'text-text-secondary',
                'hover:text-text',
                'transition-colors cursor-pointer'
              )}
            >
              {t('CONNECTORS.VERSION.HISTORY')}
              <span className="text-xs">({previousVersions.length})</span>
            </button>

            {showHistory && (
              <div className="space-y-2 pl-2 border-l-2 border-border">
                {previousVersions.slice(0, 5).map((prev, index) => (
                  <div
                    key={`${prev.version}-${index}`}
                    className="flex items-center justify-between text-xs"
                  >
                    <div className="space-y-0.5">
                      <span className="font-medium text-text">{formatVersion(prev.version)}</span>
                      <div className="text-text-secondary">
                        {formatRelativeTime(new Date(prev.deployedAt).getTime())}
                      </div>
                    </div>
                  </div>
                ))}
              </div>
            )}

            <Button
              size="sm"
              variant="ghost"
              onPress={handleRollback}
              isPending={rollback.isPending}
              isDisabled={upgrade.isPending || rollback.isPending}
              className="w-full"
            >
              <Undo2 className="w-4 h-4 mr-1" />
              {t('CONNECTORS.VERSION.ROLLBACK')}
              <span className="ml-1 opacity-70">
                ({formatVersion(previousVersions[0]?.version || '')})
              </span>
            </Button>
          </div>
        </>
      )}
    </Card>
  );
}
