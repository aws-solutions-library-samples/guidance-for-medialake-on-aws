/**
 * TenantPicker
 *
 * Interstitial shown when a signed-in user has 2+ memberships but no active
 * tenant. Selection uses the existing tenant-switch orchestration.
 */

import { useEffect, useRef, useState } from 'react';
import { Building2, Check } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Avatar, Badge, Button, Surface, Spinner } from '@/config/design-system';
import { ListBox, ListBoxItem } from '@/shared/components/ui/primitives';
import { logger } from '@/utils/logger';
import { useMyTenants } from '../api/configHooks';
import { useTenantSwitch } from '../hooks/useTenantSwitch';
import type { TenantMembership } from '../types/config.types';

export function TenantPicker() {
  const { t } = useI18n('settings');
  const { data: tenants } = useMyTenants();
  const { switchTenant, isPending, isError } = useTenantSwitch();
  const headingRef = useRef<HTMLHeadingElement>(null);
  const [selectedTenantId, setSelectedTenantId] = useState<string | null>(null);

  useEffect(() => {
    headingRef.current?.focus();
  }, []);

  // One switch at a time: a double activation lands before `isPending` hides the rows.
  const switching = useRef(false);
  const handleSelect = (tenantId: string) => {
    if (switching.current) return;
    switching.current = true;
    setSelectedTenantId(tenantId);
    void switchTenant(tenantId)
      .catch((error) => {
        logger.error('[TenantPicker] Failed to select tenant', { tenantId, error });
      })
      .finally(() => {
        switching.current = false;
      });
  };

  const roleLabel = (role: string) => t(`TENANTS.ROLE_${role.toUpperCase()}` as string);

  return (
    <div
      className="fixed inset-0 z-50 flex items-center justify-center p-6 bg-overlay-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby="tenant-picker-heading"
    >
      <Surface className="max-w-md w-full p-8 space-y-5">
        <div className="text-center space-y-2">
          <h1
            id="tenant-picker-heading"
            ref={headingRef}
            tabIndex={-1}
            className="text-xl font-semibold text-text outline-none"
          >
            {t('TENANTS.PICKER_TITLE')}
          </h1>
          <p className="text-sm text-text-secondary">{t('TENANTS.PICKER_BODY')}</p>
        </div>

        {isPending ? (
          <div className="flex items-center justify-center gap-2 py-6 text-text-secondary">
            <Spinner size="sm" aria-hidden="true" />
            <span>{t('TENANTS.SWITCHING')}</span>
          </div>
        ) : (
          <ListBox
            aria-label={t('TENANTS.PICKER_TITLE')}
            items={tenants ?? []}
            selectionMode="single"
            onAction={(key) => handleSelect(String(key))}
          >
            {(tenant: TenantMembership) => (
              <ListBoxItem
                key={tenant.tenantId}
                id={tenant.tenantId}
                textValue={tenant.name}
                isDisabled={tenant.available === false}
              >
                <span className="flex items-center gap-2 w-full">
                  <Avatar
                    size="sm"
                    src={tenant.branding?.logoUrl ?? undefined}
                    alt={tenant.name}
                    initials={tenant.name.slice(0, 1).toUpperCase()}
                  />
                  <span className="flex-1 min-w-0 block truncate text-text">{tenant.name}</span>
                  {tenant.available === false ? (
                    <span
                      className="text-xs text-text-secondary"
                      title={t('TENANTS.UNAVAILABLE_HINT')}
                    >
                      {t('TENANTS.UNAVAILABLE')}
                    </span>
                  ) : (
                    <Badge variant={tenant.role === 'admin' ? 'primary' : 'default'}>
                      {roleLabel(tenant.role)}
                    </Badge>
                  )}
                  {tenant.isActive && (
                    <Check className="w-4 h-4 text-primary shrink-0" aria-hidden="true" />
                  )}
                </span>
              </ListBoxItem>
            )}
          </ListBox>
        )}

        {isError && selectedTenantId && !isPending && (
          <div className="space-y-3 text-center" role="alert">
            <p className="text-sm text-danger">{t('TENANTS.SWITCH_ERROR_RECOVERABLE')}</p>
            <Button variant="primary" onPress={() => handleSelect(selectedTenantId)}>
              {t('TENANTS.RETRY')}
            </Button>
          </div>
        )}

        <p className="flex items-center justify-center gap-1 text-xs text-text-secondary pt-2">
          <Building2 className="w-3 h-3" aria-hidden="true" />
          {t('TENANTS.PICKER_HINT')}
        </p>
      </Surface>
    </div>
  );
}
