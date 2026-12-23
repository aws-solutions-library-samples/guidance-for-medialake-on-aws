/**
 * Configuration Service Feature Module
 *
 * NOTE: Tenant CRUD hooks have moved to @/features/tenants/api/tenantHooks.ts
 */

export type {
  Tenant,
  TenantLimits,
  TenantSettings,
  MemberTenantSettings,
  TenantBranding,
  CreateTenantInput,
  UpdateTenantInput,
  UpdateTenantLimitsInput,
  UpdateTenantSettingsInput,
  UpdateTenantBrandingInput,
  SystemSettings,
  UpdateSystemSettingsInput,
  LibraryFeatureFlags,
  CostConfirmationPolicy,
  TenantPolicy,
  UpdateTenantPolicyInput,
} from './types/config.types';

export {
  useSystemSettings,
  useUpdateSystemSettings,
  useTenantPolicy,
  useUpdateTenantPolicy,
  useMyTenants,
  useActiveTenant,
  useSwitchTenant,
  configKeys,
} from './api/configHooks';

export { TenantOverview } from './components/TenantOverview';
export { TenantCreateModal } from './components/TenantCreateModal';
export { TenantEditModal } from './components/TenantEditModal';
export { TenantDeleteDialog } from './components/TenantDeleteDialog';
export { TenantSwitcher } from './components/TenantSwitcher';
export { SettingsMenuContent } from './components/SettingsMenuContent';
export type { SettingsMenuItem } from './components/SettingsMenuContent';
