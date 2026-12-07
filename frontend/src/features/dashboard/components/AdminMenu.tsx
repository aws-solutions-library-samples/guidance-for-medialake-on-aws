/**
 * AdminMenu Component
 *
 * Admin overflow "⋯" menu for dashboard management.
 * Visible only to holders of dashboards:manage permission.
 * Provides "Save as tenant standard…" and "Remove tenant standard…" actions.
 */

import type React from 'react';
import { useState, useCallback } from 'react';
import { Button, Dialog, Menu, MenuSeparator } from '@/shared/components/ui/primitives';
import { MoreHorizontal } from 'lucide-react';
import { useI18n } from '@/i18n';
import { usePermission } from '@/authorization/hooks/usePermission';
import { useTenantStandard, useSaveTenantStandard, useDeleteTenantStandard } from '../api';
import type { ActiveDashboard } from '../api/types';

interface AdminMenuProps {
  activeDashboard: ActiveDashboard;
}

export function AdminMenu({ activeDashboard }: AdminMenuProps) {
  const { t } = useI18n(['dashboard', 'common']);
  const { can } = usePermission();
  const canManage = can('manage', 'Dashboard');
  // Only holders of the manage permission ever see this menu, so only they need
  // to know whether a tenant standard exists. Gating the query avoids an
  // expected 404 probe for every other user on dashboard load.
  const { data: tenantStandard } = useTenantStandard(canManage);
  const saveTenantStandard = useSaveTenantStandard();
  const deleteTenantStandard = useDeleteTenantStandard();

  const [isSaveOpen, setIsSaveOpen] = useState(false);
  const [isRemoveOpen, setIsRemoveOpen] = useState(false);
  const [allowCustomization, setAllowCustomization] = useState(true);

  const handleAction = useCallback(
    (key: string | number) => {
      if (key === 'save-standard') {
        setAllowCustomization(tenantStandard?.enforcement.allowUserCustomization ?? true);
        setIsSaveOpen(true);
      } else if (key === 'remove-standard') {
        setIsRemoveOpen(true);
      }
    },
    [tenantStandard]
  );

  if (!canManage) return null;

  const handleSave = () => {
    saveTenantStandard.mutate(
      {
        widgets: activeDashboard.widgets,
        layouts: activeDashboard.layouts,
        enforcement: { allowUserCustomization: allowCustomization },
        // Guard against concurrent admin edits when a standard already exists.
        ...(tenantStandard ? { version: tenantStandard.version } : {}),
      },
      { onSuccess: () => setIsSaveOpen(false) }
    );
  };

  const handleRemove = () => {
    deleteTenantStandard.mutate(undefined, {
      onSuccess: () => setIsRemoveOpen(false),
    });
  };

  return (
    <>
      <Menu onAction={handleAction}>
        <Button
          variant="ghost"
          size="sm"
          className="px-1.5 h-8"
          aria-label={t('MANAGEMENT.ADMIN_ACTIONS')}
        >
          <MoreHorizontal className="w-4 h-4" />
        </Button>
        <Menu.Popover>
          <Menu.Menu aria-label={t('MANAGEMENT.ADMIN_ACTIONS')}>
            <Menu.Item id="save-standard">{t('MANAGEMENT.SAVE_AS_STANDARD')}</Menu.Item>
            {tenantStandard && (
              <>
                <MenuSeparator />
                <Menu.Item id="remove-standard">{t('MANAGEMENT.REMOVE_STANDARD')}</Menu.Item>
              </>
            )}
          </Menu.Menu>
        </Menu.Popover>
      </Menu>

      {/* Save as Standard Dialog. The Dialog primitive owns the padding (p-6),
          so these sections add none of their own. */}
      <Dialog
        isOpen={isSaveOpen}
        onClose={() => setIsSaveOpen(false)}
        size="sm"
        aria-label={t('MANAGEMENT.SAVE_AS_STANDARD')}
      >
        <div className="flex flex-col gap-3">
          <h3 className="text-lg font-semibold">{t('MANAGEMENT.SAVE_AS_STANDARD')}</h3>
          <p className="text-sm text-text-secondary">{t('MANAGEMENT.SAVE_STANDARD_DESC')}</p>
          <label className="flex items-center gap-2 text-sm cursor-pointer">
            <input
              type="checkbox"
              checked={allowCustomization}
              onChange={(e: React.ChangeEvent<HTMLInputElement>) =>
                setAllowCustomization(e.target.checked)
              }
              className="rounded border-border"
            />
            <span>{t('MANAGEMENT.ALLOW_CUSTOMIZATION')}</span>
          </label>
          <div className="flex gap-3">
            <Button variant="ghost" onPress={() => setIsSaveOpen(false)} className="flex-1">
              {t('common:ACTIONS.CANCEL')}
            </Button>
            <Button
              variant="primary"
              onPress={handleSave}
              isDisabled={saveTenantStandard.isPending}
              className="flex-1"
            >
              {t('common:ACTIONS.SAVE')}
            </Button>
          </div>
        </div>
      </Dialog>

      {/* Remove Standard Dialog */}
      <Dialog
        isOpen={isRemoveOpen}
        onClose={() => setIsRemoveOpen(false)}
        size="sm"
        aria-label={t('MANAGEMENT.REMOVE_STANDARD')}
      >
        <div className="flex flex-col gap-3">
          <h3 className="text-lg font-semibold">{t('MANAGEMENT.REMOVE_STANDARD')}</h3>
          <p className="text-sm text-text-secondary">{t('MANAGEMENT.REMOVE_STANDARD_CONFIRM')}</p>
          <div className="flex gap-3">
            <Button variant="ghost" onPress={() => setIsRemoveOpen(false)} className="flex-1">
              {t('common:ACTIONS.CANCEL')}
            </Button>
            <Button
              variant="danger"
              onPress={handleRemove}
              isDisabled={deleteTenantStandard.isPending}
              className="flex-1"
            >
              {t('common:ACTIONS.DELETE')}
            </Button>
          </div>
        </div>
      </Dialog>
    </>
  );
}
