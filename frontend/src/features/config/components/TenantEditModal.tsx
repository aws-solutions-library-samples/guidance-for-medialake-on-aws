/**
 * TenantEditModal Component
 *
 * Modal with tabs for editing tenant General info, Limits, Features, and Branding.
 */

import { useState, useCallback, useMemo } from 'react';
import { MEMBER_ROLES, memberRoleLabelKey, type MemberRole } from '@/shared/types/memberRole';
import {
  Dialog,
  Button,
  Input,
  Switch,
  Tabs,
  TabList,
  Tab,
  TabPanel,
} from '@/config/design-system';
import { Pencil, UserPlus, Trash2 } from 'lucide-react';
import { useI18n } from '@/i18n';
import { formatDate } from '@/shared/utils';
import { logger } from '@/utils/logger';
import clsx from 'clsx';
import {
  useTenantMembers,
  useAddTenantMember,
  useRemoveTenantMember,
  useUpdateTenantMemberRole,
} from '@/features/tenants/api/tenantHooks';
import { useGlobalUsers } from '@/features/users/api';
import { useDebouncedValue } from '@/hooks/useDebouncedValue';
import type {
  Tenant,
  TenantLimits,
  TenantFeatureFlags,
  TenantBranding,
} from '../types/config.types';

interface TenantEditModalProps {
  isOpen: boolean;
  onClose: () => void;
  tenant: Tenant;
  onUpdateName: (name: string) => void;
  onUpdateLimits: (limits: Partial<TenantLimits>) => void;
  onUpdateFeatures: (features: Partial<TenantFeatureFlags>) => void;
  onUpdateBranding: (branding: Partial<TenantBranding>) => void;
  isPending: boolean;
}

const FEATURE_KEYS: Array<keyof TenantFeatureFlags> = [
  'semanticSearch',
  'workflowCanvas',
  'apiKeys',
];

// Defaults so the modal never crashes when opened from the tenant LIST (which
// returns a compact summary without limits/featureFlags/branding). The full
// detail is fetched by the caller and replaces these once loaded.
const FALLBACK_LIMITS: TenantLimits = {
  maxUsers: 100,
  maxStorageGb: 100,
  maxAssets: 10000,
  maxCollections: 1000,
};
const FALLBACK_FEATURES: TenantFeatureFlags = {
  semanticSearch: true,
  workflowCanvas: false,
  apiKeys: false,
  onboardingEnabled: true,
};
const FALLBACK_BRANDING: TenantBranding = {};

export function TenantEditModal({
  isOpen,
  onClose,
  tenant,
  onUpdateName,
  onUpdateLimits,
  onUpdateFeatures,
  onUpdateBranding,
  isPending,
}: TenantEditModalProps) {
  const { t } = useI18n('settings');

  const [name, setName] = useState(tenant.name);
  const [limits, setLimits] = useState<TenantLimits>(tenant.limits ?? FALLBACK_LIMITS);
  const [features, setFeatures] = useState<TenantFeatureFlags>(
    tenant.featureFlags ?? FALLBACK_FEATURES
  );
  const [branding, setBranding] = useState<TenantBranding>(tenant.branding ?? FALLBACK_BRANDING);

  // Re-sync local form state when a different tenant is passed in
  // (state adjustment during render, per React docs, instead of an effect).
  const [prevTenant, setPrevTenant] = useState(tenant);
  if (prevTenant !== tenant) {
    setPrevTenant(tenant);
    setName(tenant.name);
    setLimits(tenant.limits ?? FALLBACK_LIMITS);
    setFeatures(tenant.featureFlags ?? FALLBACK_FEATURES);
    setBranding(tenant.branding ?? FALLBACK_BRANDING);
  }

  const handleSaveGeneral = useCallback(() => {
    if (!name.trim()) return;
    logger.debug('[TenantEditModal] Updating name', { tenantId: tenant.tenantId });
    onUpdateName(name.trim());
  }, [name, tenant.tenantId, onUpdateName]);

  const handleSaveLimits = useCallback(() => {
    logger.debug('[TenantEditModal] Updating limits', { tenantId: tenant.tenantId });
    onUpdateLimits(limits);
  }, [limits, tenant.tenantId, onUpdateLimits]);

  const handleSaveFeatures = useCallback(() => {
    logger.debug('[TenantEditModal] Updating features', { tenantId: tenant.tenantId });
    onUpdateFeatures(features);
  }, [features, tenant.tenantId, onUpdateFeatures]);

  const handleSaveBranding = useCallback(() => {
    logger.debug('[TenantEditModal] Updating branding', { tenantId: tenant.tenantId });
    onUpdateBranding(branding);
  }, [branding, tenant.tenantId, onUpdateBranding]);

  const featureLabelMap: Record<string, string> = {
    semanticSearch: t('TENANTS.SEMANTIC_SEARCH'),
    workflowCanvas: t('TENANTS.WORKFLOW_CANVAS'),
    apiKeys: t('TENANTS.API_KEYS'),
  };

  return (
    <Dialog isOpen={isOpen} onClose={onClose} size="xl">
      <div className="flex items-center gap-2 mb-4">
        <Pencil className="w-5 h-5 text-primary" />
        <h2 className="text-lg font-semibold text-text">{t('TENANTS.EDIT_TENANT')}</h2>
        <span className="text-sm text-text-secondary font-normal">— {tenant.name}</span>
      </div>

      <Tabs aria-label={t('TENANTS.EDIT_TENANT')}>
        <TabList aria-label={t('TENANTS.EDIT_TENANT')}>
          <Tab id="general">{t('TENANTS.GENERAL_TAB')}</Tab>
          <Tab id="limits">{t('TENANTS.LIMITS_TAB')}</Tab>
          <Tab id="features">{t('TENANTS.FEATURES_TAB')}</Tab>
          <Tab id="branding">{t('TENANTS.BRANDING_TAB')}</Tab>
          <Tab id="members">{t('TENANTS.MEMBERS')}</Tab>
        </TabList>

        {/* General Tab */}
        <TabPanel id="general">
          <div className="space-y-5 py-4">
            <div className="space-y-1.5">
              <label className="text-sm font-medium text-text">{t('TENANTS.TENANT_NAME')}</label>
              <Input
                value={name}
                onChange={(val) => setName(val)}
                aria-label={t('TENANTS.TENANT_NAME')}
              />
            </div>
            <div className="space-y-1.5">
              <label className="text-sm font-medium text-text-secondary">
                {t('TENANTS.TENANT_ID')}
              </label>
              <p className="text-sm font-mono text-text bg-surface/30 px-3 py-2 rounded-lg">
                {tenant.tenantId}
              </p>
            </div>
            <div className="flex justify-end">
              <Button
                variant="primary"
                onPress={handleSaveGeneral}
                isDisabled={!name.trim() || isPending}
              >
                {t('ACTIONS.SAVE_CHANGES')}
              </Button>
            </div>
          </div>
        </TabPanel>

        {/* Limits Tab */}
        <TabPanel id="limits">
          <div className="space-y-4 py-4">
            <div className="grid grid-cols-2 gap-4">
              <div className="space-y-1.5">
                <label className="text-xs text-text-secondary">{t('TENANTS.MAX_USERS')}</label>
                <Input
                  type="number"
                  value={String(limits.maxUsers)}
                  onChange={(val) => setLimits((l) => ({ ...l, maxUsers: Number(val) || 0 }))}
                  aria-label={t('TENANTS.MAX_USERS')}
                />
              </div>
              <div className="space-y-1.5">
                <label className="text-xs text-text-secondary">{t('TENANTS.MAX_STORAGE_GB')}</label>
                <Input
                  type="number"
                  value={String(limits.maxStorageGb)}
                  onChange={(val) =>
                    setLimits((l) => ({
                      ...l,
                      maxStorageGb: Number(val) || 0,
                    }))
                  }
                  aria-label={t('TENANTS.MAX_STORAGE_GB')}
                />
              </div>
              <div className="space-y-1.5">
                <label className="text-xs text-text-secondary">{t('TENANTS.MAX_ASSETS')}</label>
                <Input
                  type="number"
                  value={String(limits.maxAssets)}
                  onChange={(val) => setLimits((l) => ({ ...l, maxAssets: Number(val) || 0 }))}
                  aria-label={t('TENANTS.MAX_ASSETS')}
                />
              </div>
              <div className="space-y-1.5">
                <label className="text-xs text-text-secondary">
                  {t('TENANTS.MAX_COLLECTIONS')}
                </label>
                <Input
                  type="number"
                  value={String(limits.maxCollections)}
                  onChange={(val) =>
                    setLimits((l) => ({
                      ...l,
                      maxCollections: Number(val) || 0,
                    }))
                  }
                  aria-label={t('TENANTS.MAX_COLLECTIONS')}
                />
              </div>
            </div>
            <div className="flex justify-end">
              <Button variant="primary" onPress={handleSaveLimits} isDisabled={isPending}>
                {t('ACTIONS.SAVE_CHANGES')}
              </Button>
            </div>
          </div>
        </TabPanel>

        {/* Features Tab */}
        <TabPanel id="features">
          <div className="space-y-3 py-4">
            {FEATURE_KEYS.map((key) => (
              <div key={key} className="flex items-center justify-between py-1.5">
                <span className="text-sm text-text">{featureLabelMap[key]}</span>
                <Switch
                  isSelected={features[key]}
                  onChange={(selected) => setFeatures((f) => ({ ...f, [key]: selected }))}
                  aria-label={featureLabelMap[key]}
                />
              </div>
            ))}
            <div className="flex justify-end pt-2">
              <Button variant="primary" onPress={handleSaveFeatures} isDisabled={isPending}>
                {t('ACTIONS.SAVE_CHANGES')}
              </Button>
            </div>
          </div>
        </TabPanel>

        {/* Branding Tab */}
        <TabPanel id="branding">
          <div className="space-y-4 py-4">
            <div className="space-y-1.5">
              <label className="text-xs text-text-secondary">{t('TENANTS.APP_NAME')}</label>
              <Input
                value={branding.appName ?? ''}
                onChange={(val) => setBranding((b) => ({ ...b, appName: val || null }))}
                aria-label={t('TENANTS.APP_NAME')}
              />
            </div>
            <div className="space-y-1.5">
              <label className="text-xs text-text-secondary">{t('TENANTS.LOGO_URL')}</label>
              <Input
                value={branding.logoUrl ?? ''}
                onChange={(val) => setBranding((b) => ({ ...b, logoUrl: val || null }))}
                aria-label={t('TENANTS.LOGO_URL')}
              />
            </div>
            <div className="space-y-1.5">
              <label className="text-xs text-text-secondary">{t('TENANTS.PRIMARY_COLOR')}</label>
              <Input
                value={branding.primaryColor ?? ''}
                onChange={(val) =>
                  setBranding((b) => ({
                    ...b,
                    primaryColor: val || null,
                  }))
                }
                aria-label={t('TENANTS.PRIMARY_COLOR')}
              />
            </div>
            <div className="flex justify-end">
              <Button variant="primary" onPress={handleSaveBranding} isDisabled={isPending}>
                {t('ACTIONS.SAVE_CHANGES')}
              </Button>
            </div>
          </div>
        </TabPanel>

        {/* Members Tab */}
        <TabPanel id="members">
          <TenantMembersPanel tenantId={tenant.tenantId} />
        </TabPanel>
      </Tabs>
    </Dialog>
  );
}

// Members Panel Sub-component

function TenantMembersPanel({ tenantId }: { tenantId: string }) {
  const { t } = useI18n('settings');
  const { data: members, isLoading } = useTenantMembers(tenantId);
  // Candidates come from every tenant, searched by email prefix: GET /users is
  // the platform admin's own tenant, so users of other tenants never appeared.
  const [userSearch, setUserSearch] = useState('');
  const debouncedUserSearch = useDebouncedValue(userSearch);
  const { data: usersData } = useGlobalUsers({ pageSize: 60, q: debouncedUserSearch });
  const addMember = useAddTenantMember(tenantId);
  const removeMember = useRemoveTenantMember(tenantId);
  const updateRole = useUpdateTenantMemberRole(tenantId);

  const [selectedUserId, setSelectedUserId] = useState('');
  const [newRole, setNewRole] = useState<MemberRole>('viewer');

  // Build a list of users NOT already members, for the dropdown
  const memberUserIds = useMemo(() => {
    const ids = new Set<string>();
    for (const m of members ?? []) {
      ids.add(m.userId);
    }
    return ids;
  }, [members]);

  const availableUsers = useMemo(() => {
    const allUsers = usersData?.data.items ?? [];
    return allUsers.filter((u) => !memberUserIds.has(u.userId));
  }, [usersData, memberUserIds]);

  // Build an email lookup for displaying emails in the members list
  const userEmailMap = useMemo(() => {
    const map = new Map<string, string>();
    for (const u of usersData?.data.items ?? []) {
      map.set(u.userId, u.email);
    }
    return map;
  }, [usersData]);

  const handleAdd = useCallback(() => {
    if (!selectedUserId) return;
    addMember.mutate(
      { userId: selectedUserId, role: newRole },
      {
        onSuccess: () => {
          setSelectedUserId('');
          logger.info('[TenantMembers] Member added', { tenantId, userId: selectedUserId });
        },
      }
    );
  }, [selectedUserId, newRole, tenantId, addMember]);

  const roles = MEMBER_ROLES;

  return (
    <div className="space-y-4 py-4">
      <p className="text-sm text-text-secondary">{t('TENANTS.MEMBERS_DESC')}</p>

      {/* Add member form — search, then pick */}
      <Input
        aria-label={t('TENANTS.SEARCH_USERS_BY_EMAIL')}
        placeholder={t('TENANTS.SEARCH_USERS_BY_EMAIL')}
        value={userSearch}
        onChange={setUserSearch}
      />
      <div className="flex gap-2">
        <select
          value={selectedUserId}
          onChange={(e) => setSelectedUserId(e.target.value)}
          className={clsx(
            'flex-1 px-3 py-2 rounded-lg text-sm text-text',
            'bg-surface/50 border border-border',
            !selectedUserId && 'text-text-secondary'
          )}
          aria-label={t('TENANTS.SELECT_USER_LABEL')}
        >
          <option value="">{t('TENANTS.SELECT_USER_PLACEHOLDER')}</option>
          {availableUsers.map((user) => (
            <option key={user.userId} value={user.userId}>
              {user.email}
              {user.givenName || user.familyName
                ? ` (${[user.givenName, user.familyName].filter(Boolean).join(' ')})`
                : ''}
            </option>
          ))}
        </select>
        <select
          value={newRole}
          onChange={(e) => setNewRole(e.target.value as MemberRole)}
          className={clsx(
            'px-3 py-2 rounded-lg text-sm text-text',
            'bg-surface/50 border border-border'
          )}
          aria-label={t('TENANTS.MEMBER_ROLE')}
        >
          {roles.map((r) => (
            <option key={r} value={r}>
              {t(memberRoleLabelKey(r))}
            </option>
          ))}
        </select>
        <Button
          variant="primary"
          onPress={handleAdd}
          isDisabled={!selectedUserId || addMember.isPending}
        >
          <UserPlus className="w-4 h-4" />
        </Button>
      </div>

      {/* Members list */}
      {isLoading ? (
        <p className="text-sm text-text-secondary">{t('common:STATUS.LOADING')}</p>
      ) : !members?.length ? (
        <p className="text-sm text-text-secondary">{t('TENANTS.NO_MEMBERS')}</p>
      ) : (
        <div className="space-y-2">
          {members.map((member) => (
            <div
              key={member.userId}
              className="flex items-center justify-between py-2 px-3 rounded-lg bg-surface/30"
            >
              <div className="min-w-0">
                <p className="text-sm text-text truncate">
                  {userEmailMap.get(member.userId) ?? member.userId}
                </p>
                <p className="text-xs text-text-secondary">
                  {userEmailMap.has(member.userId) && (
                    <span className="font-mono mr-2">{member.userId.slice(0, 8)}…</span>
                  )}
                  {member.joinedAt ? formatDate(member.joinedAt) : ''}
                </p>
              </div>
              <div className="flex items-center gap-2 shrink-0">
                <select
                  value={member.role}
                  onChange={(e) =>
                    updateRole.mutate({
                      userId: member.userId,
                      role: e.target.value,
                    })
                  }
                  className={clsx(
                    'px-2 py-1 rounded text-xs text-text',
                    'bg-surface/50 border border-border'
                  )}
                  aria-label={t('TENANTS.MEMBER_ROLE')}
                >
                  {roles.map((r) => (
                    <option key={r} value={r}>
                      {t(memberRoleLabelKey(r))}
                    </option>
                  ))}
                </select>
                <button
                  onClick={() => removeMember.mutate(member.userId)}
                  className="p-1 rounded text-danger hover:bg-danger/10 transition-colors"
                  aria-label={t('TENANTS.REMOVE_MEMBER')}
                >
                  <Trash2 className="w-3.5 h-3.5" />
                </button>
              </div>
            </div>
          ))}
        </div>
      )}
    </div>
  );
}
