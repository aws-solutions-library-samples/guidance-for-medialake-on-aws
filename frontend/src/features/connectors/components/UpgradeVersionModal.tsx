/**
 * UpgradeVersionModal Component
 *
 * Modal for upgrading a connector to the latest available version.
 * Shows current vs available version with breaking change warnings.
 */

import { useCallback } from 'react';
import { Button, Chip, Dialog, Spinner, toast } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { ArrowUpCircle, AlertTriangle, CheckCircle, Clock } from 'lucide-react';
import clsx from 'clsx';
import { logger } from '@/utils/logger';
import { formatRelativeTime } from '@/features/asset-detail/utils/metadata-formatters';
import { useConnectorVersionStatus, useUpgradeConnector } from '../api';

export interface UpgradeVersionModalProps {
  isOpen: boolean;
  onClose: () => void;
  connectorId: string;
  onUpgradeComplete?: () => void;
}

function formatVersion(version: string): string {
  const parts = version.split('#');
  return parts.length > 1 ? parts[1] : version;
}

export function UpgradeVersionModal({
  isOpen,
  onClose,
  connectorId,
  onUpgradeComplete,
}: UpgradeVersionModalProps) {
  const { t } = useI18n(['settings', 'common']);

  const { data: versionStatus, isLoading } = useConnectorVersionStatus(connectorId);
  const upgrade = useUpgradeConnector();

  const currentVersion = versionStatus?.current?.version
    ? formatVersion(versionStatus.current.version)
    : '-';
  const availableVersion = versionStatus?.available?.version
    ? formatVersion(versionStatus.available.version)
    : null;
  const isBreaking = versionStatus?.breakingChange ?? false;
  const canUpgrade = versionStatus?.canUpgrade ?? false;

  const handleUpgrade = useCallback(() => {
    if (!availableVersion) return;
    logger.info('[UpgradeVersionModal] Upgrading', {
      connectorId,
      targetVersion: availableVersion,
    });
    upgrade.mutate(
      { connectorId, targetVersion: availableVersion },
      {
        onSuccess: () => {
          toast.success(t('CONNECTORS.UPGRADE_MODAL.SUCCESS'));
          onUpgradeComplete?.();
          onClose();
        },
        onError: (err) => {
          // Surface the failure visibly and keep the modal open so the operator sees
          // the connector stayed on its prior working version and can retry.
          logger.error('[UpgradeVersionModal] Upgrade failed', { error: err });
          toast.error(t('CONNECTORS.UPGRADE_MODAL.FAILED'));
        },
      }
    );
  }, [connectorId, availableVersion, upgrade, onUpgradeComplete, onClose, t]);

  return (
    <Dialog isOpen={isOpen} onClose={onClose} size="md">
      <div role="dialog" aria-labelledby="upgrade-modal-title">
        <div className="flex items-center gap-2 mb-4">
          <ArrowUpCircle className="w-5 h-5 text-primary" />
          <h2 id="upgrade-modal-title" className="text-xl font-semibold text-text">
            {t('CONNECTORS.UPGRADE_MODAL.TITLE')}
          </h2>
        </div>

        {isLoading ? (
          <div className="flex items-center justify-center py-8">
            <Spinner size="sm" />
          </div>
        ) : !canUpgrade ? (
          <div className="flex items-center gap-2 py-6 text-sm text-status-success-text">
            <CheckCircle className="w-5 h-5" />
            {t('CONNECTORS.VERSION.UP_TO_DATE')}
          </div>
        ) : (
          <div className="space-y-4">
            {/* Current version */}
            <div className="p-3 rounded-xl border border-border/50">
              <span className="text-xs font-medium text-text-secondary">
                {t('CONNECTORS.VERSION.CURRENT')}
              </span>
              <div className="flex items-center gap-2 mt-1">
                <span className="font-mono text-sm font-semibold text-text">{currentVersion}</span>
                <Chip size="sm" color="success">
                  <CheckCircle className="w-3 h-3 mr-0.5" />
                  {t('CONNECTORS.VERSION.DEPLOYED')}
                </Chip>
              </div>
              {versionStatus?.current?.deployedAt && (
                <div className="flex items-center gap-1 mt-1 text-xs text-text-secondary">
                  <Clock className="w-3 h-3" />
                  {formatRelativeTime(new Date(versionStatus.current.deployedAt).getTime())}
                </div>
              )}
            </div>

            {/* Arrow */}
            <div className="flex justify-center">
              <ArrowUpCircle className="w-6 h-6 text-primary rotate-180" />
            </div>

            {/* Available version */}
            <div
              className={clsx(
                'p-3 rounded-xl border',
                isBreaking ? 'border-warning/50 bg-warning/5' : 'border-primary/50 bg-primary/5'
              )}
            >
              <span className="text-xs font-medium text-text-secondary">
                {t('CONNECTORS.VERSION.AVAILABLE')}
              </span>
              <div className="flex items-center gap-2 mt-1">
                <span className="font-mono text-sm font-semibold text-text">
                  {availableVersion}
                </span>
                <Chip size="sm" className="bg-primary/20 text-primary">
                  {t('CONNECTORS.VERSION.UPDATE_AVAILABLE')}
                </Chip>
                {isBreaking && (
                  <Chip size="sm" color="warning">
                    <AlertTriangle className="w-3 h-3 mr-0.5" />
                    {t('CONNECTORS.VERSION.BREAKING_CHANGE')}
                  </Chip>
                )}
              </div>
              {versionStatus?.available?.releaseDate && (
                <div className="flex items-center gap-1 mt-1 text-xs text-text-secondary">
                  <Clock className="w-3 h-3" />
                  {t('CONNECTORS.VERSION.RELEASED')}{' '}
                  {formatRelativeTime(new Date(versionStatus.available.releaseDate).getTime())}
                </div>
              )}
            </div>

            {/* Breaking change warning */}
            {isBreaking && (
              <div className="flex items-start gap-2 p-3 rounded-lg bg-warning/10 border border-warning/30">
                <AlertTriangle className="w-4 h-4 text-warning shrink-0 mt-0.5" />
                <p className="text-xs text-warning">{t('CONNECTORS.VERSION.BREAKING_TOOLTIP')}</p>
              </div>
            )}
          </div>
        )}

        {/* Upgrade-failed state — the connector stays on its prior working version. */}
        {upgrade.isError && (
          <div className="mt-3 flex items-start gap-2 rounded-lg border border-danger/30 bg-danger/10 p-3">
            <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-danger" />
            <p className="text-xs text-danger">{t('CONNECTORS.UPGRADE_MODAL.FAILED_DETAIL')}</p>
          </div>
        )}

        <div className="flex justify-end gap-2 pt-4">
          <Button variant="ghost" onPress={onClose} className="text-text-secondary">
            {t('ACTIONS.CANCEL')}
          </Button>
          {canUpgrade && (
            <Button
              onPress={handleUpgrade}
              isPending={upgrade.isPending}
              isDisabled={!availableVersion || upgrade.isPending}
              className={clsx(
                isBreaking
                  ? 'bg-status-warning-bg text-status-warning-text hover:bg-status-warning-bg/80'
                  : 'bg-primary text-text-on-primary'
              )}
              aria-label={t('CONNECTORS.UPGRADE_MODAL.UPGRADE_TO', {
                version: availableVersion ?? '',
              })}
            >
              <ArrowUpCircle className="w-4 h-4 mr-1" />
              {t('CONNECTORS.UPGRADE_MODAL.UPGRADE_TO', {
                version: availableVersion ?? '',
              })}
            </Button>
          )}
        </div>
      </div>
    </Dialog>
  );
}
