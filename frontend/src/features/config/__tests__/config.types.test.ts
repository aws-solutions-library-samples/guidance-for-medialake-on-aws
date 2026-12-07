/**
 * Tests for Configuration Service TypeScript types.
 *
 * Validates tenant, membership, and member type contracts.
 */
import { describe, it, expect } from 'vitest';
import type {
  Tenant,
  TenantLimits,
  TenantFeatureFlags,
  TenantBranding,
  CreateTenantInput,
  UpdateTenantFeaturesInput,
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
      featureFlags: {
        semanticSearch: true,
        workflowCanvas: true,
        apiKeys: true,
        onboardingEnabled: true,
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
      featureFlags: {
        semanticSearch: false,
        workflowCanvas: false,
        apiKeys: false,
        onboardingEnabled: false,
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

  it('TenantFeatureFlags has all flag fields', () => {
    const flags: TenantFeatureFlags = {
      semanticSearch: true,
      workflowCanvas: false,
      apiKeys: true,
      onboardingEnabled: true,
    };
    expect(flags.semanticSearch).toBe(true);
    expect(flags.workflowCanvas).toBe(false);
  });

  it('TenantFeatureFlags carries exactly the four standard flags', () => {
    const flags: TenantFeatureFlags = {
      semanticSearch: true,
      workflowCanvas: true,
      apiKeys: true,
      onboardingEnabled: true,
    };
    expect(Object.keys(flags).sort()).toEqual([
      'apiKeys',
      'onboardingEnabled',
      'semanticSearch',
      'workflowCanvas',
    ]);
  });

  it('UpdateTenantFeaturesInput accepts a single flag as a partial patch', () => {
    const input: UpdateTenantFeaturesInput = { apiKeys: true };
    expect(input.apiKeys).toBe(true);
    expect(input.semanticSearch).toBeUndefined();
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
