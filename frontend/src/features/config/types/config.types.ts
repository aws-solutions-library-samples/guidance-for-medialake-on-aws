import type { MemberRole } from '@/shared/types/memberRole';
/**
 * Configuration Service Types
 *
 * TypeScript interfaces matching the backend Pydantic models.
 */

export interface TenantLimits {
  maxUsers: number;
  maxStorageGb: number;
  maxAssets: number;
  maxCollections: number;
}

export interface TenantFeatureFlags {
  semanticSearch: boolean;
  workflowCanvas: boolean;
  apiKeys: boolean;
  onboardingEnabled: boolean;
}

export interface TenantBranding {
  logoUrl?: string | null;
  primaryColor?: string | null;
  appName?: string | null;
}

export interface Tenant {
  tenantId: string;
  name: string;
  isDefault: boolean;
  status: 'provisioning' | 'active' | 'inactive' | 'suspended';
  limits: TenantLimits;
  featureFlags: TenantFeatureFlags;
  branding: TenantBranding;
  createdAt?: string | null;
  updatedAt?: string | null;
}

/**
 * First tenant admin identity supplied at tenant creation.
 * A tenant is never provisioned permissionless, so the creating platform admin
 * designates the first admin inline; the backend threads this onto
 * ``TenantCreated`` and the provisioning worker creates the Cognito user +
 * binds membership + grants the tenant's Admin set. REQUIRED by the API.
 */
export interface FirstAdminInput {
  email: string;
  givenName?: string;
  familyName?: string;
}

export interface CreateTenantInput {
  name: string;
  // tenantId is auto-generated server-side (short prefixed UID); never sent by the client.
  firstAdmin: FirstAdminInput;
  limits?: Partial<TenantLimits>;
  featureFlags?: Partial<TenantFeatureFlags>;
  branding?: Partial<TenantBranding>;
}

export interface UpdateTenantInput {
  name: string;
}

export interface UpdateTenantLimitsInput {
  maxUsers?: number;
  maxStorageGb?: number;
  maxAssets?: number;
  maxCollections?: number;
}

export interface UpdateTenantFeaturesInput {
  semanticSearch?: boolean;
  workflowCanvas?: boolean;
  apiKeys?: boolean;
  onboardingEnabled?: boolean;
}

export interface UpdateTenantBrandingInput {
  logoUrl?: string | null;
  primaryColor?: string | null;
  appName?: string | null;
}

export interface CollectionType {
  id: string;
  tenantId: string;
  name: string;
  description?: string;
  color: string;
  icon: string;
  isActive: boolean;
  isSystem: boolean;
  allowedItemTypes: string[];
  createdAt?: string | null;
  updatedAt?: string | null;
}

export interface SystemSettings {
  buckets?: {
    mediaAssets?: string;
    thumbnails?: string;
    processing?: string;
  };
  featureFlags?: TenantFeatureFlags;
  defaultTenantId?: string;
}

/**
 * Partial update for platform system settings ("tenant defaults").
 * Only the feature-flag catalog new tenants inherit is editable; buckets and
 * defaultTenantId are deploy-time infrastructure. `onboardingEnabled` is NOT a
 * system-settings flag (it lives in the system-onboarding record), so only the
 * three real defaults are toggleable here.
 */
export interface UpdateSystemSettingsInput {
  featureFlags?: {
    semanticSearch?: boolean;
    workflowCanvas?: boolean;
    apiKeys?: boolean;
  };
}

// Tenant Membership Types

export interface TenantMembership {
  tenantId: string;
  name: string;
  role: MemberRole;
  isActive: boolean;
  /** False when the tenant is suspended or inactive; it cannot be switched to. */
  available?: boolean;
  joinedAt?: string | null;
  /** Branding for the switcher's logo Avatar + re-theme on switch. */
  branding?: TenantBranding | null;
}

export interface ActiveTenant {
  tenantId: string;
  name: string;
  role: string;
  /** The active tenant's branding drives the console theme. */
  branding?: TenantBranding | null;
}

export interface TenantMember {
  userId: string;
  tenantId: string;
  role: string;
  joinedAt?: string | null;
  invitedBy?: string | null;
}

export interface AddMemberInput {
  userId: string;
  role: MemberRole;
}

export interface UpdateMemberRoleInput {
  role: MemberRole;
}
