/**
 * Connectors Feature Module
 */

// Types
export type {
  Capability,
  Connector,
  ConnectorDeclaration,
  ConnectorDetail,
  ConnectorOwnership,
  ConnectorSettings,
  ConnectorSummary,
  ConnectorStatus,
  ConnectorType,
  ConnectorFilters,
  ConnectorTypeEntry,
  CreateConnectorInput,
  UpdateConnectorInput,
  DeleteConnectorInput,
  ConnectivityTestResult,
  DlqSummary,
  SyncHistoryEntry,
  VersionStatus,
  PreviousVersion,
} from './types';

// API Hooks
export {
  connectorKeys,
  useConnectors,
  useConnector,
  useCreateConnector,
  useUpdateConnector,
  useDeleteConnector,
  useTestConnectivity,
  useTriggerSync,
  useSyncHistory,
  useSyncJobStatus,
  useCancelSync,
  useDlqSummary,
  useConnectorVersionStatus,
  useUpgradeConnector,
  useRollbackConnector,
  useRotateExternalId,
  useAvailableBuckets,
  useConnectorCatalog,
  useConnectorTypeEntry,
  useConnectorHealth,
} from './api';

// Store
export {
  useSelectedConnectorId,
  useIsCreateModalOpen,
  useIsEditModalOpen,
  useIsDeleteModalOpen,
  useActiveTab,
  useConnectorActions,
} from './store';

// Components
export { ConnectorCard } from './components/ConnectorCard';
export { StorageConnectorCard } from './components/StorageConnectorCard';
export { ConnectorsDashboard } from './components/ConnectorsDashboard';
export { ConnectorsFilterBar } from './components/ConnectorsFilterBar';
export { ConnectorModal } from './components/ConnectorModal';
export { ConnectorEditModal } from './components/ConnectorEditModal';
export { ConnectorSettingsList } from './components/ConnectorSettingsList';
export { ConnectorVersionStatus } from './components/ConnectorVersionStatus';
export { ConnectorDlqSummary } from './components/ConnectorDlqSummary';
export { ConnectorSyncHistory } from './components/ConnectorSyncHistory';
export { ConnectorTestResult } from './components/ConnectorTestResult';
export { UpgradeVersionModal } from './components/UpgradeVersionModal';
