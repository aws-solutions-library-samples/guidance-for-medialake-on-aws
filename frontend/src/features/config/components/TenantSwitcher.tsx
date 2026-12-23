/**
 * TenantSwitcher
 *
 * The active-tenant chip in the app chrome. Renders a chip `Button` that opens a
 * `Menu` of the user's memberships (logo `Avatar` + name + role `Badge` + an
 * active check). At more than 7 memberships it upgrades to a `ComboBox` with
 * type-to-filter and a "Manage my tenants" footer. On a successful switch, the
 * active tenant's branding re-themes the console (`useTenantBranding`, app-wide).
 *
 * Switch feedback: the chip shows a `Spinner` while pending, a
 * polite `aria-live` region announces begin/success/failure, and a confirming
 * `toast` fires on success. On failure the switch is fail-closed — the mutation
 * is all-or-nothing, so the prior tenant remains active — and the error is
 * surfaced via banner + toast + aria-live.
 *
 * Enforcement note: the switch itself is server-authorized — `set_active_tenant`
 * rejects a tenant the caller is not a member of (403 NOT_A_MEMBER). This chip
 * only lists the caller's own memberships.
 */

import { useState } from 'react';
import { useNavigate } from '@tanstack/react-router';
import { Building2, Check, ChevronDown } from 'lucide-react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { Avatar, Badge, Button, Menu, MenuItem, Spinner } from '@/config/design-system';
import { ComboBox, ComboBoxItem, toast } from '@/shared/components/ui/primitives';
import type { BadgeVariant } from '@/shared/components/ui/primitives/Badge';
import { useMyTenants, useActiveTenant } from '../api/configHooks';
import { useTenantSwitch } from '../hooks/useTenantSwitch';
import type { TenantMembership } from '../types/config.types';

// Above this many memberships the Menu upgrades to a filterable ComboBox.
const COMBOBOX_THRESHOLD = 7;

const ROLE_BADGE_VARIANT: Record<string, BadgeVariant> = {
  admin: 'primary',
  editor: 'default',
  viewer: 'default',
};

function roleBadge(role: string, label: string) {
  return <Badge variant={ROLE_BADGE_VARIANT[role] ?? 'default'}>{label}</Badge>;
}

export function TenantSwitcher({ look = 'chip' }: { look?: 'chip' | 'bar' } = {}) {
  const { t } = useI18n('settings');
  const navigate = useNavigate();
  const { data: tenants } = useMyTenants();
  const { data: activeTenant } = useActiveTenant();
  const { switchTenant, isPending, isError, error } = useTenantSwitch();
  const [switchError, setSwitchError] = useState<string | null>(null);
  // aria-live announcement text — screen readers hear the switch
  // begin/succeed/fail without a visual focus change.
  const [liveMessage, setLiveMessage] = useState('');

  // Single-tenant users have nothing to switch between.
  if (!tenants || tenants.length <= 1) {
    return null;
  }

  const activeId = activeTenant?.tenantId;
  const activeName = activeTenant?.name ?? t('TENANTS.DEFAULT_TENANT');

  const handleSwitch = async (tenantId: string | null) => {
    if (!tenantId || tenantId === activeId) return;
    setSwitchError(null);

    const target = tenants?.find((tn) => tn.tenantId === tenantId);
    const targetName = target?.name ?? tenantId;
    setLiveMessage(t('TENANTS.SWITCHING'));

    try {
      const result = await switchTenant(tenantId);
      const name = result?.name ?? targetName;
      // Confirming toast + aria-live success.
      toast.success(t('TENANTS.SWITCH_SUCCESS', { tenantName: name }));
      setLiveMessage(t('TENANTS.SWITCH_SUCCESS', { tenantName: name }));
      logger.info('[TenantSwitcher] Switched tenant', { tenantId });
    } catch (err) {
      // Fail-closed: the switch mutation is all-or-nothing —
      // if the backend POST or the token re-issue fails it throws before any
      // client state moves, so the prior active tenant remains authoritative.
      // Surface the failure via banner + toast + aria-live; the chip reverts to
      // showing the (unchanged) prior tenant on the next render.
      const message = err instanceof Error ? err.message : t('TENANTS.SWITCH_ERROR');
      setSwitchError(message);
      setLiveMessage(t('TENANTS.SWITCH_ERROR'));
      toast.error(message);
      logger.error('[TenantSwitcher] Failed to switch tenant', { tenantId, error: err });
    }
  };

  const roleLabel = (role: string) => t(`TENANTS.ROLE_${role.toUpperCase()}` as string);

  const chipLabel = isPending ? t('TENANTS.SWITCHING') : activeName;

  const errorBanner =
    isError || switchError ? (
      <div
        className="px-3 py-2 mb-1 rounded-lg bg-status-error-bg text-status-error-text text-xs"
        role="alert"
      >
        {switchError ?? error?.message ?? t('TENANTS.SWITCH_ERROR')}
      </div>
    ) : null;

  // Visually-hidden polite live region announcing switch begin/success/failure.
  const liveRegion = (
    <span aria-live="polite" role="status" className="sr-only">
      {liveMessage}
    </span>
  );

  // ---- Chip (ToggleButton-style trigger) ----
  // `look="bar"`: the Spaces shell bar's "/ <name>" text with a small arrow (the launcher mock-up).
  const chip =
    look === 'bar' ? (
      <Button
        variant="unstyled"
        isDisabled={isPending}
        aria-label={t('TENANTS.SWITCH_TENANT')}
        className={clsx(
          'flex h-8 min-w-0 items-center gap-1 rounded-md px-1 text-sm text-text-secondary',
          'transition-colors duration-150 hover:text-text',
          'focus-visible:outline focus-visible:outline-2 focus-visible:outline-offset-2 focus-visible:outline-primary'
        )}
      >
        {isPending ? <Spinner size="sm" aria-hidden="true" /> : null}
        <span className="truncate max-w-[140px]">{chipLabel}</span>
        <ChevronDown className="h-4 w-4 shrink-0" aria-hidden="true" />
      </Button>
    ) : (
      <Button
        variant="secondary"
        size="sm"
        isDisabled={isPending}
        aria-label={t('TENANTS.SWITCH_TENANT')}
      >
        {isPending ? (
          <Spinner size="sm" aria-hidden="true" />
        ) : (
          <Building2 className="w-4 h-4 text-primary" aria-hidden="true" />
        )}
        <span className="truncate max-w-[140px]">{chipLabel}</span>
      </Button>
    );

  const renderRow = (tenant: TenantMembership) => (
    <span className="flex items-center gap-2 w-full">
      <Avatar
        size="sm"
        src={tenant.branding?.logoUrl ?? undefined}
        alt={tenant.name}
        initials={tenant.name.slice(0, 1).toUpperCase()}
      />
      <span className="flex-1 min-w-0">
        <span className="block truncate text-text">{tenant.name}</span>
      </span>
      {tenant.available === false ? (
        <span
          className="text-xs text-text-secondary shrink-0"
          title={t('TENANTS.UNAVAILABLE_HINT')}
        >
          {t('TENANTS.UNAVAILABLE')}
        </span>
      ) : (
        roleBadge(tenant.role, roleLabel(tenant.role))
      )}
      {tenant.tenantId === activeId && (
        <Check className="w-4 h-4 text-primary shrink-0" aria-label={t('TENANTS.ACTIVE')} />
      )}
    </span>
  );

  if (tenants.length > COMBOBOX_THRESHOLD) {
    return (
      <div className="flex flex-col gap-1">
        {errorBanner}
        {liveRegion}
        <ComboBox
          label={t('TENANTS.SWITCH_TENANT')}
          items={tenants}
          placeholder={activeName}
          isDisabled={isPending}
          onSelectionChange={(key) => handleSwitch(key)}
        >
          {(tenant: TenantMembership) => (
            <ComboBoxItem
              key={tenant.tenantId}
              id={tenant.tenantId}
              textValue={tenant.name}
              isDisabled={tenant.available === false}
            >
              {renderRow(tenant)}
            </ComboBoxItem>
          )}
        </ComboBox>
        <button
          type="button"
          className="text-xs text-primary hover:underline text-left px-1 py-1"
          onClick={() => navigate({ to: '/me' })}
        >
          {t('TENANTS.MANAGE_MY_TENANTS')}
        </button>
      </div>
    );
  }

  return (
    <div className="flex flex-col gap-1">
      {errorBanner}
      {liveRegion}
      <Menu
        aria-label={t('TENANTS.SWITCH_TENANT')}
        onAction={(key) => handleSwitch(String(key))}
        menuChildren={tenants.map((tenant) => (
          <MenuItem
            key={tenant.tenantId}
            id={tenant.tenantId}
            textValue={tenant.name}
            isDisabled={tenant.available === false}
          >
            {renderRow(tenant)}
          </MenuItem>
        ))}
      >
        {chip}
      </Menu>
    </div>
  );
}
