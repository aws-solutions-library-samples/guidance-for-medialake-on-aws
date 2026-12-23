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

/** A tenant's lasting on/off choices, set by a platform administrator. */
export interface TenantSettings {
  apiKeysEnabled: boolean;
}

/** What a signed-in member can read about their own active tenant. */
export interface MemberTenantSettings {
  tenantId: string;
  apiKeysEnabled: boolean;
}

/**
 * The reference-library flags, served per tenant by Config (`GET config/policy`).
 * Read by every user of the tenant — the Tenants record needs
 * `platform.tenants:read`, which is why these do not live on `TenantSettings`.
 */
export interface LibraryFeatureFlags {
  voiceLibrary: boolean;
  characterLibrary: boolean;
  styleLibrary: boolean;
}

/** Whether a run must be confirmed when its estimated cost crosses a threshold. */
export interface CostConfirmationPolicy {
  enabled: boolean;
  thresholdUsd: number;
}

/** `GET/PUT config/policy` — the tenant's own effective policy. */
export interface TenantPolicy {
  featureFlags: LibraryFeatureFlags;
  costConfirmation: CostConfirmationPolicy;
  updatedBy?: string | null;
  updatedAt?: string | null;
}

export interface UpdateTenantPolicyInput {
  featureFlags?: Partial<LibraryFeatureFlags>;
  costConfirmation?: Partial<CostConfirmationPolicy>;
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
  settings: TenantSettings;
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
  settings?: Partial<TenantSettings>;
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

export interface UpdateTenantSettingsInput {
  apiKeysEnabled?: boolean;
}

export interface UpdateTenantBrandingInput {
  logoUrl?: string | null;
  primaryColor?: string | null;
  appName?: string | null;
}

export interface SystemSettings {
  buckets?: {
    thumbnails?: string;
    processing?: string;
  };
  tenantDefaults?: TenantSettings & Partial<LibraryFeatureFlags>;
  defaultTenantId?: string;
}

/**
 * Partial update for platform system settings ("tenant defaults").
 * Only the tenant settings new tenants inherit are editable; buckets and
 * defaultTenantId are deploy-time infrastructure. `apiKeysEnabled` is the one
 * default that is toggleable here.
 */
export interface UpdateSystemSettingsInput {
  tenantDefaults?: Partial<TenantSettings>;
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
