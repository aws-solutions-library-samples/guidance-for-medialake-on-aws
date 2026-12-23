/**
 * ConnectorCard Component
 *
 * Displays a connector summary card with status, the connector's identity (the
 * settings fixed when it was created, labelled by its type's declaration) and
 * action buttons — each offered by the capability that answers it.
 */

import { motion } from 'framer-motion';
import { Surface, Chip, Tooltip, Button, Badge } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { formatDate } from '@/shared/utils';
import { RefreshCw, Pencil, Trash2, FlaskConical, Database, Clock, Satellite } from 'lucide-react';
import { clsx } from 'clsx';
import { useConnectorTypeEntry } from '../api';
import { connectorTypeLabel, hasCapability, identityParameters } from '../model/settings';
import { isAwaitingSetup } from '../model/setup';
import type { Connector, ConnectorStatus, ConnectorType } from '../types';
import { ConnectorSettingsList } from './ConnectorSettingsList';

const cardVariants = {
  hidden: { opacity: 0, y: 20, scale: 0.95 },
  visible: { opacity: 1, y: 0, scale: 1, transition: { duration: 0.4, ease: 'easeOut' as const } },
};

export interface ConnectorCardProps {
  connector: Connector;
  onSync: (id: string) => void;
  onEdit: (connector: Connector) => void;
  onDelete: (id: string) => void;
  onTest: (id: string) => void;
  onUpgrade: (id: string) => void;
}

export const getStatusColor = (
  status: ConnectorStatus
): 'success' | 'default' | 'danger' | 'accent' => {
  switch (status) {
    case 'active':
      return 'success';
    case 'inactive':
      return 'default';
    case 'error':
      return 'danger';
    case 'syncing':
    case 'provisioning':
    case 'awaiting_setup':
      return 'accent';
    default:
      return 'default';
  }
};

/** One icon for every connector type: a type is catalog content, not a brand in code. */
export const getConnectorTypeIcon = (type: ConnectorType): React.ReactNode => (
  <Database className="w-6 h-6" aria-hidden="true" data-connector-type={type} />
);

export function ConnectorCard({ connector, onSync, onEdit, onDelete, onTest }: ConnectorCardProps) {
  const { t } = useI18n(['settings', 'common']);
  const entry = useConnectorTypeEntry(connector.connectorType);
  const hasDescription = connector.description && connector.description.trim().length > 0;
  const identity = identityParameters(entry);

  return (
    <motion.div variants={cardVariants} data-testid="connector-card">
      <Surface variant="card">
        <Surface.Header className="flex flex-col gap-3 p-4 pb-2">
          <div className="flex items-center justify-between w-full">
            <div className="flex items-center gap-3">
              <div
                className={clsx(
                  'w-10 h-10 rounded-lg flex items-center justify-center',
                  'bg-status-warning-bg text-status-warning-text'
                )}
                data-testid="connector-type-icon"
              >
                {getConnectorTypeIcon(connector.connectorType)}
              </div>
              <div>
                <h3 className="text-lg font-semibold text-text" data-testid="connector-name">
                  {connector.name}
                </h3>
                <p className="text-xs text-text-secondary" data-testid="connector-type">
                  {connectorTypeLabel(connector.connectorType, entry)}
                </p>
              </div>
            </div>
            <Chip
              size="sm"
              color={getStatusColor(connector.status)}
              className="capitalize"
              data-testid="connector-status"
            >
              {isAwaitingSetup(connector)
                ? t('CONNECTORS.STATUS_AWAITING_SETUP')
                : connector.status}
            </Chip>
          </div>
        </Surface.Header>

        <Surface.Body className="p-4 pt-2 space-y-3">
          {hasDescription && (
            <p className="text-sm text-text-secondary" data-testid="connector-description">
              {connector.description}
            </p>
          )}

          <ConnectorSettingsList
            parameters={identity}
            config={connector.config}
            variant="compact"
            skipEmpty="all"
            data-testid="connector-identity"
          />

          {connector.satelliteMode && (
            <div
              className="flex flex-wrap items-center gap-1.5"
              data-testid="connector-satellite-info"
            >
              <Badge variant="primary">
                <Satellite className="w-3 h-3 mr-1" />
                {t('CONNECTORS.SATELLITE.MODE')}
              </Badge>
              {connector.deploymentRegion && (
                <Badge variant="default">
                  {t('CONNECTORS.SATELLITE.DEPLOYMENT_REGION', {
                    region: connector.deploymentRegion,
                  })}
                </Badge>
              )}
            </div>
          )}

          <div className="flex items-center gap-1.5 text-xs text-text-secondary">
            <Clock className="w-3.5 h-3.5" />
            <span data-testid="connector-last-updated">
              {t('CONNECTORS.LAST_UPDATED')}{' '}
              {formatDate(connector.updatedAt, {
                month: 'short',
                day: 'numeric',
                year: 'numeric',
              })}
            </span>
          </div>

          {connector.deployedVersion && (
            <div className="flex items-center justify-between text-xs">
              <span className="text-text-secondary" data-testid="connector-version">
                {t('CONNECTORS.VERSION_LABEL')}{' '}
                <span className="font-medium">{connector.deployedVersion}</span>
              </span>
            </div>
          )}

          <div className="flex items-center gap-2 pt-2">
            {hasCapability(connector, 'sync') && !isAwaitingSetup(connector) && (
              <Button
                size="sm"
                onPress={() => onSync(connector.connectorId)}
                aria-label={t('CONNECTORS.SYNC')}
                data-testid="connector-sync-btn"
              >
                <RefreshCw className="w-4 h-4 mr-1" />
                {t('CONNECTORS.SYNC')}
              </Button>
            )}
            <div className="flex items-center gap-1 ml-auto">
              <Tooltip content={t('common:ACTIONS.EDIT')}>
                <Button
                  size="sm"
                  variant="ghost"
                  onPress={() => onEdit(connector)}
                  aria-label={t('common:ACTIONS.EDIT')}
                  className="min-w-8 w-8 h-8 text-text-secondary"
                  data-testid="connector-edit-btn"
                >
                  <Pencil className="w-4 h-4" />
                </Button>
              </Tooltip>
              {hasCapability(connector, 'browse') && (
                <Tooltip content={t('CONNECTORS.TEST_CONNECTIVITY')}>
                  <Button
                    size="sm"
                    variant="ghost"
                    onPress={() => onTest(connector.connectorId)}
                    aria-label={t('CONNECTORS.TEST_CONNECTIVITY')}
                    className="min-w-8 w-8 h-8 text-text-secondary"
                    data-testid="connector-test-btn"
                  >
                    <FlaskConical className="w-4 h-4" />
                  </Button>
                </Tooltip>
              )}
              {connector.ownership !== 'managed' && (
                <Tooltip content={t('common:ACTIONS.DELETE')}>
                  <Button
                    size="sm"
                    variant="ghost"
                    onPress={() => onDelete(connector.connectorId)}
                    aria-label={t('common:ACTIONS.DELETE')}
                    className="min-w-8 w-8 h-8 text-text-secondary hover:text-status-error-text"
                    data-testid="connector-delete-btn"
                  >
                    <Trash2 className="w-4 h-4" />
                  </Button>
                </Tooltip>
              )}
            </div>
          </div>
        </Surface.Body>
      </Surface>
    </motion.div>
  );
}
