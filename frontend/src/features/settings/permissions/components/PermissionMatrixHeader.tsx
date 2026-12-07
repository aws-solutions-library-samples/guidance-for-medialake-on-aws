/**
 * PermissionMatrixHeader
 *
 * Table header row for the permission matrix with column-level checkboxes.
 */

import { Checkbox } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { COL_FULL_ACCESS, COL_RESOURCE_NAME, COL_ACTION, COL_COUNT } from './matrixColumns';
import type { ActionDef } from '../types';

interface PermissionMatrixHeaderProps {
  actions: ActionDef[];
  resources: string[];
  permissions: Record<string, boolean>;
  onToggleColumn: (action: string, resources: string[], value: boolean) => void;
  isApplicable: (resource: string, action: string) => boolean;
  readOnly?: boolean;
}

export function PermissionMatrixHeader({
  actions,
  resources,
  permissions,
  onToggleColumn,
  isApplicable,
  readOnly,
}: PermissionMatrixHeaderProps) {
  const { t } = useI18n('permissions');

  return (
    <thead>
      <tr className="border-b border-[var(--color-border)]">
        <th
          className={`${COL_RESOURCE_NAME} text-left py-2 px-3 text-xs font-medium text-[var(--color-text-secondary)]`}
        >
          {t('MATRIX.RESOURCE')}
        </th>
        <th
          className={`${COL_FULL_ACCESS} text-center py-2 px-1 text-xs font-medium text-[var(--color-text-secondary)]`}
        >
          {t('MATRIX.FULL_ACCESS')}
        </th>
        {actions.map((actionDef) => {
          const applicableResources = resources.filter((r) => isApplicable(r, actionDef.action));
          const allChecked =
            applicableResources.length > 0 &&
            applicableResources.every((r) => permissions[`${r}:${actionDef.action}`] === true);
          const someChecked =
            !allChecked &&
            applicableResources.some((r) => permissions[`${r}:${actionDef.action}`] === true);

          return (
            <th
              key={actionDef.action}
              className={`${COL_ACTION} text-center py-2 px-1 text-xs font-medium text-[var(--color-text-secondary)]`}
            >
              <div className="flex flex-col items-center gap-1">
                <span className="truncate max-w-full" title={t(actionDef.labelKey)}>
                  {t(actionDef.labelKey)}
                </span>
                {!readOnly && applicableResources.length > 0 && (
                  <Checkbox
                    isSelected={allChecked}
                    isIndeterminate={someChecked}
                    onChange={() =>
                      onToggleColumn(actionDef.action, applicableResources, !allChecked)
                    }
                    aria-label={t(actionDef.labelKey)}
                  />
                )}
              </div>
            </th>
          );
        })}
        <th
          className={`${COL_COUNT} text-center py-2 px-1 text-xs font-medium text-[var(--color-text-secondary)]`}
        >
          {t('MATRIX.COUNT')}
        </th>
      </tr>
    </thead>
  );
}
