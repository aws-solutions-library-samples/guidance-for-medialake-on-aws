/**
 * Configuration Service Feature Module
 *
 * NOTE: Tenant CRUD hooks have moved to @/features/tenants/api/tenantHooks.ts
 */

export type {
  Tenant,
  TenantLimits,
  TenantFeatureFlags,
  TenantBranding,
  CreateTenantInput,
  UpdateTenantInput,
  UpdateTenantLimitsInput,
  UpdateTenantFeaturesInput,
  UpdateTenantBrandingInput,
  CollectionType,
  SystemSettings,
  UpdateSystemSettingsInput,
} from './types/config.types';

export {
  useCollectionTypes,
  useSystemSettings,
  useUpdateSystemSettings,
  useMyTenants,
  useActiveTenant,
  useSwitchTenant,
  configKeys,
} from './api/configHooks';

export { useFeatureFlag } from './hooks/useFeatureFlag';
export type { FeatureFlagState } from './hooks/useFeatureFlag';
export { TenantOverview } from './components/TenantOverview';
export { TenantCreateModal } from './components/TenantCreateModal';
export { TenantEditModal } from './components/TenantEditModal';
export { TenantDeleteDialog } from './components/TenantDeleteDialog';
export { TenantSwitcher } from './components/TenantSwitcher';
export { SettingsMenuContent } from './components/SettingsMenuContent';
export type { SettingsMenuItem } from './components/SettingsMenuContent';
