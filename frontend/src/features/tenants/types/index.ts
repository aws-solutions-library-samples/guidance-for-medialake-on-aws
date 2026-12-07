/**
 * Tenant Types
 *
 * Re-exports tenant-related types from the config module for use
 * with the standalone Tenants Service at `/tenants/*`.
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
  TenantMember,
  AddMemberInput,
  UpdateMemberRoleInput,
} from '@/features/config/types/config.types';

/** Filters for tenant list queries */
export interface TenantFilters {
  status?: 'provisioning' | 'active' | 'inactive' | 'suspended';
}
