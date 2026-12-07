/**
 * Integrations Feature
 *
 * Centralized credential management for external service connections.
 */

// API hooks
export {
  // Query keys
  integrationKeys,
  // CRUD hooks
  useIntegrations,
  useIntegration,
  useCreateIntegration,
  useUpdateIntegration,
  useDeleteIntegration,
  // Action hooks
  useTestConnection,
  useRotateCredentials,
  // Audit hook
  useIntegrationAudit,
} from './api';

// Components
export { IntegrationsPage } from './components/IntegrationsPage';
export { IntegrationsTable } from './components/IntegrationsTable';
export { IntegrationAuditTrail } from './components/IntegrationAuditTrail';
export { RotationBadge } from './components/RotationBadge';
export {
  IntegrationFilterBar,
  EMPTY_FILTERS,
  matchesFilters,
} from './components/IntegrationFilterBar';
export type { IntegrationFilterValues } from './components/IntegrationFilterBar';

// Types
export type {
  Integration,
  IntegrationType,
  AuthMethod,
  IntegrationStatus,
  HealthStatusLevel,
  IntegrationFilters,
  CreateIntegrationInput,
  UpdateIntegrationInput,
  ConnectionTestResult,
  RotationResult,
} from './types';
