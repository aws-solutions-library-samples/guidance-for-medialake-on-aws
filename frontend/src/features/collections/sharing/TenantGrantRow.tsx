/**
 * TenantGrantRow: "Everyone in this tenant", one row with a level up to editor.
 *
 * When the tenant setting is off the control is disabled and says why, instead of being hidden:
 * a person looking for a way to share with everyone should learn that an administrator turned
 * it off. A tenant-wide grant that already exists stays visible but inactive in that case.
 */

import { Users } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Select, SelectItem } from '@/shared/components/ui/primitives';
import type { GrantLevel, GrantRow } from '../types';

export interface TenantGrantRowProps {
  /** The collection's own tenant-wide grant, if any (not an inherited one). */
  grant: GrantRow | undefined;
  allowed: boolean;
  levels: GrantLevel[];
  isBusy: boolean;
  /** `null` removes the grant. */
  onChange: (level: GrantLevel | null) => void;
}

const NONE = 'none';

export function TenantGrantRow({ grant, allowed, levels, isBusy, onChange }: TenantGrantRowProps) {
  const { t } = useI18n(['collections']);
  const items = [
    { id: NONE, label: t('SHARING.TENANT_NONE') },
    ...levels.map((level) => ({ id: level, label: t(`SHARE.PERMISSION.${level.toUpperCase()}`) })),
  ];
  const disabled = !allowed || isBusy || levels.length === 0;

  return (
    <div
      className="rounded-md border border-[var(--color-border)] p-3"
      data-testid="tenant-grant-row"
    >
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div className="flex min-w-0 flex-1 items-center gap-2">
          <Users className="h-4 w-4 text-[var(--color-text-secondary)]" aria-hidden="true" />
          <div>
            <p className="text-sm font-medium text-[var(--color-text)]">
              {t('SHARING.TENANT_ROW')}
            </p>
            <p className="text-xs text-[var(--color-text-secondary)]">{t('SHARING.TENANT_HINT')}</p>
          </div>
        </div>
        <Select
          aria-label={t('SHARING.TENANT_ROW')}
          selectedKey={grant ? grant.level : NONE}
          onSelectionChange={(key) => {
            if (!key) return;
            onChange(key === NONE ? null : (key as GrantLevel));
          }}
          items={items}
          isDisabled={disabled}
          className="w-44 shrink-0"
          data-testid="tenant-grant-level"
        >
          {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
        </Select>
      </div>
      {!allowed && (
        <p
          className="mt-2 text-xs text-[var(--color-text-secondary)]"
          data-testid="tenant-disabled"
        >
          {grant ? t('SHARING.TENANT_OFF_EXISTING') : t('SHARING.TENANT_OFF')}
        </p>
      )}
    </div>
  );
}
