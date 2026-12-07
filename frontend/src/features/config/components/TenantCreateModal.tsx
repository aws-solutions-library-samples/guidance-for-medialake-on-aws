/**
 * TenantCreateModal Component
 *
 * Modal form for creating a new tenant with name, ID, limits, and feature flags.
 */

import { useState, useCallback, useMemo } from 'react';
import { Dialog, Button, Input, Switch } from '@/config/design-system';
import { Select, SelectItem, ignoreCleared } from '@/shared/components/ui/primitives';
import { Building2 } from 'lucide-react';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { useGlobalUsers } from '@/features/users/api';
import { useDebouncedValue } from '@/hooks/useDebouncedValue';
import type { CreateTenantInput } from '../types/config.types';

interface TenantCreateModalProps {
  isOpen: boolean;
  onClose: () => void;
  onSubmit: (input: CreateTenantInput) => void;
  isPending: boolean;
}

const DEFAULT_LIMITS = {
  maxUsers: 50,
  maxStorageGb: 100,
  maxAssets: 10000,
  maxCollections: 100,
};

const DEFAULT_FEATURES = {
  semanticSearch: true,
  workflowCanvas: false,
  apiKeys: false,
};

export function TenantCreateModal({
  isOpen,
  onClose,
  onSubmit,
  isPending,
}: TenantCreateModalProps) {
  const { t } = useI18n('settings');

  const [name, setName] = useState('');
  // First-admin can be an EXISTING user (picked from the list) or a NEW invite
  // (manual email + names). Default to picking an existing user when any exist.
  const [adminMode, setAdminMode] = useState<'existing' | 'new'>('existing');
  const [selectedUserId, setSelectedUserId] = useState('');
  const [adminEmail, setAdminEmail] = useState('');
  const [adminFirstName, setAdminFirstName] = useState('');
  const [adminLastName, setAdminLastName] = useState('');
  const [limits, setLimits] = useState(DEFAULT_LIMITS);
  const [features, setFeatures] = useState(DEFAULT_FEATURES);

  // Every user on the platform, searched by email prefix. GET /users would list
  // only the platform admin's own current tenant (first page), so anyone in
  // another tenant could never be chosen as the new tenant's first admin.
  const [userSearch, setUserSearch] = useState('');
  const debouncedUserSearch = useDebouncedValue(userSearch);
  const { data: usersData } = useGlobalUsers({
    pageSize: 60,
    q: debouncedUserSearch,
    enabled: isOpen && adminMode === 'existing',
  });
  const users = useMemo(() => usersData?.data.items ?? [], [usersData]);
  const userLabel = (u: (typeof users)[number]) => {
    const full = [u.givenName, u.familyName].filter(Boolean).join(' ').trim();
    return full ? `${full} · ${u.email}` : u.email;
  };
  const selectedUser = users.find((u) => u.userId === selectedUserId);

  const resetForm = useCallback(() => {
    setName('');
    setAdminMode('existing');
    setSelectedUserId('');
    setUserSearch('');
    setAdminEmail('');
    setAdminFirstName('');
    setAdminLastName('');
    setLimits(DEFAULT_LIMITS);
    setFeatures(DEFAULT_FEATURES);
  }, []);

  const handleClose = useCallback(() => {
    resetForm();
    onClose();
  }, [resetForm, onClose]);

  const emailValid = adminEmail.includes('@') && adminEmail.includes('.');
  // The admin section is satisfied by either a picked existing user or a valid
  // manually-entered email.
  const adminValid = adminMode === 'existing' ? !!selectedUser : emailValid;

  const handleSubmit = useCallback(() => {
    if (!name.trim() || !adminValid) return;

    // The tenant id is auto-generated server-side (a short prefixed UID) — the
    // caller provides the name, the REQUIRED first admin (a tenant
    // is never provisioned permissionless), and limits/features. The first admin
    // is either an existing user (picked) or a new invite (manual entry).
    const firstAdmin =
      adminMode === 'existing' && selectedUser
        ? {
            email: selectedUser.email,
            ...(selectedUser.givenName ? { givenName: selectedUser.givenName } : {}),
            ...(selectedUser.familyName ? { familyName: selectedUser.familyName } : {}),
          }
        : {
            email: adminEmail.trim(),
            ...(adminFirstName.trim() ? { givenName: adminFirstName.trim() } : {}),
            ...(adminLastName.trim() ? { familyName: adminLastName.trim() } : {}),
          };

    const input: CreateTenantInput = {
      name: name.trim(),
      firstAdmin,
      limits,
      featureFlags: features,
    };

    logger.debug('[TenantCreateModal] Creating tenant', { name: input.name });
    onSubmit(input);
  }, [
    name,
    adminValid,
    adminMode,
    selectedUser,
    adminEmail,
    adminFirstName,
    adminLastName,
    limits,
    features,
    onSubmit,
  ]);

  const isValid = name.trim().length > 0 && adminValid;

  return (
    <Dialog isOpen={isOpen} onClose={handleClose} size="lg">
      <div className="flex items-center gap-2 mb-4">
        <Building2 className="w-5 h-5 text-primary" />
        <h2 className="text-lg font-semibold text-text">{t('TENANTS.ADD_TENANT')}</h2>
      </div>

      <div className="space-y-5">
        {/* Name */}
        <div className="space-y-1.5">
          <label className="text-sm font-medium text-text">
            {t('TENANTS.TENANT_NAME')} <span className="text-danger">*</span>
          </label>
          <Input
            value={name}
            onChange={(val) => setName(val)}
            aria-label={t('TENANTS.TENANT_NAME')}
          />
        </div>

        {/* Tenant ID is auto-generated server-side (short prefixed UID) — no input. */}

        {/* First Administrator (REQUIRED — a tenant is never
            provisioned permissionless). Threaded to the backend as firstAdmin. */}
        <div className="space-y-3">
          <div className="space-y-1">
            <h3 className="text-sm font-semibold text-text">
              {t('TENANTS.FIRST_ADMIN_SECTION')} <span className="text-danger">*</span>
            </h3>
            <p className="text-xs text-text-secondary">{t('TENANTS.FIRST_ADMIN_HELP')}</p>
          </div>

          {/* Mode toggle: pick an existing user, or invite a new admin by email */}
          <div className="flex gap-2">
            <Button
              variant={adminMode === 'existing' ? 'primary' : 'ghost'}
              size="sm"
              onPress={() => setAdminMode('existing')}
            >
              {t('TENANTS.FIRST_ADMIN_EXISTING')}
            </Button>
            <Button
              variant={adminMode === 'new' ? 'primary' : 'ghost'}
              size="sm"
              onPress={() => setAdminMode('new')}
            >
              {t('TENANTS.FIRST_ADMIN_NEW')}
            </Button>
          </div>

          {adminMode === 'existing' ? (
            <div className="space-y-1.5">
              <label className="text-xs text-text-secondary">
                {t('TENANTS.FIRST_ADMIN_PICK_USER')} <span className="text-danger">*</span>
              </label>
              <Input
                aria-label={t('TENANTS.SEARCH_USERS_BY_EMAIL')}
                placeholder={t('TENANTS.SEARCH_USERS_BY_EMAIL')}
                value={userSearch}
                onChange={setUserSearch}
              />
              <Select
                items={users}
                selectedKey={selectedUserId || null}
                onSelectionChange={ignoreCleared((key) => setSelectedUserId(key))}
                placeholder={t('TENANTS.FIRST_ADMIN_PICK_USER')}
              >
                {(u) => <SelectItem id={u.userId}>{userLabel(u)}</SelectItem>}
              </Select>
            </div>
          ) : (
            <>
              <div className="space-y-1.5">
                <label className="text-xs text-text-secondary">
                  {t('TENANTS.FIRST_ADMIN_EMAIL')} <span className="text-danger">*</span>
                </label>
                <Input
                  type="email"
                  value={adminEmail}
                  onChange={(val) => setAdminEmail(val)}
                  aria-label={t('TENANTS.FIRST_ADMIN_EMAIL')}
                />
              </div>
              <div className="grid grid-cols-2 gap-3">
                <div className="space-y-1">
                  <label className="text-xs text-text-secondary">
                    {t('TENANTS.FIRST_ADMIN_GIVEN_NAME')}
                  </label>
                  <Input
                    value={adminFirstName}
                    onChange={(val) => setAdminFirstName(val)}
                    aria-label={t('TENANTS.FIRST_ADMIN_GIVEN_NAME')}
                  />
                </div>
                <div className="space-y-1">
                  <label className="text-xs text-text-secondary">
                    {t('TENANTS.FIRST_ADMIN_FAMILY_NAME')}
                  </label>
                  <Input
                    value={adminLastName}
                    onChange={(val) => setAdminLastName(val)}
                    aria-label={t('TENANTS.FIRST_ADMIN_FAMILY_NAME')}
                  />
                </div>
              </div>
            </>
          )}
        </div>

        {/* Limits */}
        <div className="space-y-3">
          <h3 className="text-sm font-semibold text-text">{t('TENANTS.LIMITS_TAB')}</h3>
          <div className="grid grid-cols-2 gap-3">
            <div className="space-y-1">
              <label className="text-xs text-text-secondary">{t('TENANTS.MAX_USERS')}</label>
              <Input
                type="number"
                value={String(limits.maxUsers)}
                onChange={(val) => setLimits((l) => ({ ...l, maxUsers: Number(val) || 0 }))}
                aria-label={t('TENANTS.MAX_USERS')}
              />
            </div>
            <div className="space-y-1">
              <label className="text-xs text-text-secondary">{t('TENANTS.MAX_STORAGE_GB')}</label>
              <Input
                type="number"
                value={String(limits.maxStorageGb)}
                onChange={(val) => setLimits((l) => ({ ...l, maxStorageGb: Number(val) || 0 }))}
                aria-label={t('TENANTS.MAX_STORAGE_GB')}
              />
            </div>
            <div className="space-y-1">
              <label className="text-xs text-text-secondary">{t('TENANTS.MAX_ASSETS')}</label>
              <Input
                type="number"
                value={String(limits.maxAssets)}
                onChange={(val) => setLimits((l) => ({ ...l, maxAssets: Number(val) || 0 }))}
                aria-label={t('TENANTS.MAX_ASSETS')}
              />
            </div>
            <div className="space-y-1">
              <label className="text-xs text-text-secondary">{t('TENANTS.MAX_COLLECTIONS')}</label>
              <Input
                type="number"
                value={String(limits.maxCollections)}
                onChange={(val) => setLimits((l) => ({ ...l, maxCollections: Number(val) || 0 }))}
                aria-label={t('TENANTS.MAX_COLLECTIONS')}
              />
            </div>
          </div>
        </div>

        {/* Feature Flags */}
        <div className="space-y-3">
          <h3 className="text-sm font-semibold text-text">{t('TENANTS.FEATURES_TAB')}</h3>
          <div className="space-y-2">
            {(Object.keys(features) as Array<keyof typeof features>).map((key) => {
              const labelMap: Record<string, string> = {
                semanticSearch: t('TENANTS.SEMANTIC_SEARCH'),
                workflowCanvas: t('TENANTS.WORKFLOW_CANVAS'),
                apiKeys: t('TENANTS.API_KEYS'),
              };
              return (
                <div key={key} className="flex items-center justify-between py-1">
                  <span className="text-sm text-text">{labelMap[key]}</span>
                  <Switch
                    isSelected={features[key]}
                    onChange={(selected) => setFeatures((f) => ({ ...f, [key]: selected }))}
                    aria-label={labelMap[key]}
                  />
                </div>
              );
            })}
          </div>
        </div>
      </div>

      <div className="flex justify-end gap-2 pt-6">
        <Button variant="ghost" onPress={handleClose} isDisabled={isPending}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button variant="primary" onPress={handleSubmit} isDisabled={!isValid || isPending}>
          {isPending ? t('common:STATUS.LOADING') : t('TENANTS.ADD_TENANT')}
        </Button>
      </div>
    </Dialog>
  );
}
