/**
 * CreateUserDialog
 *
 * Modal dialog for creating a new user: tenant (platform scope only) and role.
 * Teams are added afterwards from the user's details drawer.
 */

import { useState } from 'react';
import { RefreshCw } from 'lucide-react';
import { useI18n } from '@/i18n';
import clsx from 'clsx';
import { Skeleton } from '@/shared/components/ui/primitives';
import { Dialog, Button } from '@/shared/components/ui/primitives';
import { useAvailableTenants } from '../api';
import type { CreateUserInput } from '../types/users.types';
import { MEMBER_ROLES, memberRoleLabelKey, type MemberRole } from '@/shared/types/memberRole';

interface CreateUserDialogProps {
  isOpen: boolean;
  onClose: () => void;
  onSubmit: (input: CreateUserInput) => void;
  isPending: boolean;
  /**
   * The tenant the new user is created in. In the tenant-admin (Organization
   * Console) context this is the admin's OWN active tenant and the tenant
   * picker is hidden — a tenant admin never creates users cross-tenant. Pass a
   * non-empty value here to fix the tenant; leave it empty ONLY for a
   * platform-scope invocation that also sets ``showTenantSelector``.
   */
  tenantId?: string;
  /** Show the cross-tenant picker (platform scope only). Defaults to false. */
  showTenantSelector?: boolean;
}

export function CreateUserDialog({
  isOpen,
  onClose,
  onSubmit,
  isPending,
  tenantId = '',
  showTenantSelector = false,
}: CreateUserDialogProps) {
  const { t } = useI18n('settings');
  const [email, setEmail] = useState('');
  const [firstName, setFirstName] = useState('');
  const [lastName, setLastName] = useState('');
  const [selectedTenantId, setSelectedTenantId] = useState('');
  const [role, setRole] = useState<MemberRole>('viewer');

  // Effective tenant: the fixed prop (tenant-admin) wins; otherwise the picker.
  const effectiveTenantId = showTenantSelector ? selectedTenantId : tenantId;

  const {
    data: tenants,
    isLoading: tenantsLoading,
    isFetching: tenantsFetching,
    refetch: refetchTenants,
  } = useAvailableTenants({ enabled: showTenantSelector });

  // A tenant choice is only mandatory when the cross-tenant picker is shown
  // (platform scope). In the tenant-admin context the API defaults to the
  // caller's token tenant, so an empty tenantId prop must not block creation.
  const isValid =
    email.includes('@') && email.includes('.') && (!showTenantSelector || selectedTenantId !== '');

  const handleSubmit = () => {
    const input: CreateUserInput = { email };
    // Only send an explicit tenant when one was actually chosen/fixed — the
    // backend derives the tenant from the caller's token otherwise.
    if (effectiveTenantId) input.tenantId = effectiveTenantId;
    if (firstName) input.givenName = firstName;
    if (lastName) input.familyName = lastName;
    input.role = role;
    onSubmit(input);
  };

  return (
    <Dialog isOpen={isOpen} onClose={onClose} size="md">
      <h2 className="text-lg font-semibold text-text mb-4">{t('USERS.CREATE_USER')}</h2>

      <div className="space-y-4" data-onboarding="users-invite-form">
        {/* Tenant selector — platform scope only. In the tenant-admin context
            the tenant is fixed to the admin's active tenant (no picker). */}
        {showTenantSelector && (
          <div>
            <div className="flex items-center justify-between mb-1">
              <label htmlFor="tenant-select" className="text-sm font-medium text-text">
                {t('USERS.TENANT')} <span className="text-danger">*</span>
              </label>
              <RefreshButton
                onClick={() => refetchTenants()}
                isRefreshing={tenantsFetching && !tenantsLoading}
                ariaLabel={t('USERS.REFRESH_TENANTS')}
              />
            </div>
            {tenantsLoading ? (
              <Skeleton className="w-full h-10 rounded-lg" />
            ) : (
              <select
                id="tenant-select"
                value={selectedTenantId}
                onChange={(e) => setSelectedTenantId(e.target.value)}
                className={clsx(
                  'w-full px-3 py-2 rounded-lg text-sm text-text',
                  'bg-surface/50 border border-border',
                  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/50'
                )}
                aria-label={t('USERS.TENANT')}
              >
                <option value="">{t('USERS.SELECT_TENANT')}</option>
                {(tenants ?? []).map((tenant) => (
                  <option key={tenant.tenantId} value={tenant.tenantId}>
                    {tenant.name}
                  </option>
                ))}
              </select>
            )}
          </div>
        )}

        {/* Role — the user's baseline access in this tenant. Teams add to it. */}
        <div>
          <label htmlFor="role-select" className="text-sm font-medium text-text block mb-1">
            {t('USERS.ROLE')}
          </label>
          <p className="text-xs text-text-secondary mb-1">{t('USERS.ROLE_BASELINE_HELP')}</p>
          <select
            id="role-select"
            value={role}
            onChange={(e) => setRole(e.target.value as MemberRole)}
            className={clsx(
              'w-full px-3 py-2 rounded-lg text-sm text-text',
              'bg-surface/50 border border-border',
              'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/50'
            )}
            aria-label={t('USERS.ROLE')}
          >
            {MEMBER_ROLES.map((r) => (
              <option key={r} value={r}>
                {t(memberRoleLabelKey(r))}
              </option>
            ))}
          </select>
        </div>

        <div>
          <label className="text-sm font-medium text-text block mb-1">
            {t('USERS.EMAIL')} <span className="text-danger">*</span>
          </label>
          <input
            type="email"
            value={email}
            onChange={(e) => setEmail(e.target.value)}
            className={clsx(
              'w-full px-3 py-2 rounded-lg text-sm text-text',
              'bg-surface/50 border border-border',
              'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/50'
            )}
            aria-label={t('USERS.EMAIL')}
          />
        </div>

        <div className="grid grid-cols-2 gap-3">
          <div>
            <label className="text-sm font-medium text-text block mb-1">
              {t('USERS.FIRST_NAME')}
            </label>
            <input
              value={firstName}
              onChange={(e) => setFirstName(e.target.value)}
              className={clsx(
                'w-full px-3 py-2 rounded-lg text-sm text-text',
                'bg-surface/50 border border-border',
                'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/50'
              )}
              aria-label={t('USERS.FIRST_NAME')}
            />
          </div>
          <div>
            <label className="text-sm font-medium text-text block mb-1">
              {t('USERS.LAST_NAME')}
            </label>
            <input
              value={lastName}
              onChange={(e) => setLastName(e.target.value)}
              className={clsx(
                'w-full px-3 py-2 rounded-lg text-sm text-text',
                'bg-surface/50 border border-border',
                'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/50'
              )}
              aria-label={t('USERS.LAST_NAME')}
            />
          </div>
        </div>
      </div>

      <div className="flex justify-end gap-2 mt-6">
        <Button variant="ghost" onPress={onClose} isDisabled={isPending}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button variant="primary" onPress={handleSubmit} isDisabled={!isValid || isPending}>
          {isPending ? t('common:LOADING.ACTION') : t('USERS.CREATE_USER')}
        </Button>
      </div>
    </Dialog>
  );
}

// Internal helper
function RefreshButton({
  onClick,
  isRefreshing,
  ariaLabel,
}: {
  onClick: () => void;
  isRefreshing: boolean;
  ariaLabel: string;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      disabled={isRefreshing}
      className={clsx(
        'p-1.5 rounded-lg text-text-secondary hover:text-text hover:bg-surface/50',
        'transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary/50',
        isRefreshing && 'opacity-50 cursor-not-allowed'
      )}
      aria-label={ariaLabel}
    >
      <RefreshCw className={clsx('w-3.5 h-3.5', isRefreshing && 'animate-spin')} />
    </button>
  );
}
