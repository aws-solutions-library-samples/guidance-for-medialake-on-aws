/**
 * Tests for Configuration Service TypeScript types.
 *
 * Validates tenant, membership, and member type contracts.
 */
import { describe, it, expect } from 'vitest';
import type {
  Tenant,
  TenantLimits,
  TenantSettings,
  TenantBranding,
  CreateTenantInput,
  UpdateTenantSettingsInput,
  MemberTenantSettings,
  TenantMembership,
  ActiveTenant,
  TenantMember,
  AddMemberInput,
} from '../types/config.types';

describe('Config Types', () => {
  it('Tenant has all required fields including status', () => {
    const tenant: Tenant = {
      tenantId: 'acme-corp',
      name: 'Acme Corporation',
      isDefault: false,
      status: 'active',
      limits: { maxUsers: 100, maxStorageGb: 100, maxAssets: 10000, maxCollections: 1000 },
      settings: {
        apiKeysEnabled: true,
      },
      branding: {},
    };
    expect(tenant.status).toBe('active');
    expect(tenant.isDefault).toBe(false);
  });

  it('Tenant status can be inactive', () => {
    const tenant: Tenant = {
      tenantId: 'old-corp',
      name: 'Old Corp',
      isDefault: false,
      status: 'inactive',
      limits: { maxUsers: 50, maxStorageGb: 50, maxAssets: 5000, maxCollections: 500 },
      settings: {
        apiKeysEnabled: false,
      },
      branding: {},
    };
    expect(tenant.status).toBe('inactive');
  });

  it('TenantLimits has all limit fields', () => {
    const limits: TenantLimits = {
      maxUsers: 500,
      maxStorageGb: 1000,
      maxAssets: 100000,
      maxCollections: 5000,
    };
    expect(limits.maxUsers).toBe(500);
    expect(limits.maxStorageGb).toBe(1000);
  });

  it('TenantSettings carries exactly the one tenant setting', () => {
    // The type check is the test: a removed key here fails `tsc`.
    const settings: TenantSettings = {
      apiKeysEnabled: true,
    };
    expect(Object.keys(settings)).toEqual(['apiKeysEnabled']);
  });

  it('UpdateTenantSettingsInput accepts a single setting as a partial patch', () => {
    const input: UpdateTenantSettingsInput = { apiKeysEnabled: true };
    expect(input.apiKeysEnabled).toBe(true);
  });

  it('UpdateTenantSettingsInput refuses a removed setting', () => {
    // @ts-expect-error semanticSearch is no longer a tenant setting
    const removed: UpdateTenantSettingsInput = { semanticSearch: true };
    expect(removed).toBeDefined();
  });

  it('the old flag names are gone from the tenant types', () => {
    const tenant: Tenant = {
      tenantId: 't',
      name: 'T',
      isDefault: false,
      status: 'active',
      limits: { maxUsers: 1, maxStorageGb: 1, maxAssets: 1, maxCollections: 1 },
      settings: { apiKeysEnabled: true },
      branding: {},
    };
    // @ts-expect-error featureFlags was renamed to settings
    expect(tenant.featureFlags).toBeUndefined();
    // @ts-expect-error apiKeys was renamed to apiKeysEnabled
    expect(tenant.settings.apiKeys).toBeUndefined();
    // @ts-expect-error apiKeys was renamed to apiKeysEnabled
    const old: UpdateTenantSettingsInput = { apiKeys: true };
    expect(old).toBeDefined();
  });

  it('MemberTenantSettings is the member read shape', () => {
    const member: MemberTenantSettings = { tenantId: 't-abc', apiKeysEnabled: false };
    expect(member.apiKeysEnabled).toBe(false);
  });

  it('TenantBranding supports null values', () => {
    const branding: TenantBranding = {
      logoUrl: null,
      primaryColor: '#FF6600',
      appName: null,
    };
    expect(branding.logoUrl).toBeNull();
    expect(branding.primaryColor).toBe('#FF6600');
  });

  it('CreateTenantInput requires name and a first admin (id is auto-generated)', () => {
    const input: CreateTenantInput = {
      name: 'New Org',
      firstAdmin: { email: 'admin@new-org.example', givenName: 'Ada' },
    };
    expect(input.name).toBe('New Org');
    expect(input.firstAdmin.email).toBe('admin@new-org.example');
    expect(input.limits).toBeUndefined();
  });

  it('TenantMembership has isActive flag', () => {
    const membership: TenantMembership = {
      tenantId: 'acme',
      name: 'Acme',
      role: 'admin',
      isActive: true,
    };
    expect(membership.isActive).toBe(true);
    expect(membership.role).toBe('admin');
  });

  it('ActiveTenant has tenantId, name, and role', () => {
    const active: ActiveTenant = {
      tenantId: 'default',
      name: 'Default Organization',
      role: 'viewer',
    };
    expect(active.tenantId).toBe('default');
  });

  it('TenantMember has userId and role', () => {
    const member: TenantMember = {
      userId: 'user-123',
      tenantId: 'acme',
      role: 'editor',
      joinedAt: '2026-03-08T10:00:00Z',
    };
    expect(member.role).toBe('editor');
  });

  it('AddMemberInput validates role values', () => {
    const input: AddMemberInput = {
      userId: 'user-456',
      role: 'viewer',
    };
    expect(input.role).toBe('viewer');
  });
});
