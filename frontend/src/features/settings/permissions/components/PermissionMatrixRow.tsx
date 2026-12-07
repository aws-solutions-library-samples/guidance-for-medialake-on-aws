/**
 * PermissionMatrixRow
 *
 * A single resource row in the permission matrix with Switch for full access
 * and Checkbox cells for individual actions. Memoized for performance.
 */

import React, { useMemo } from 'react';
import { Switch, Checkbox } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { COL_RESOURCE_NAME, COL_FULL_ACCESS, COL_ACTION, COL_COUNT } from './matrixColumns';
import type { ActionDef, ResourceDef } from '../types';
import clsx from 'clsx';

interface PermissionMatrixRowProps {
  resource: ResourceDef;
  actions: ActionDef[];
  permissions: Record<string, boolean>;
  onToggle: (resource: string, action: string) => void;
  onToggleRow: (resource: string, actions: string[], value: boolean) => void;
  isApplicable: (resource: string, action: string) => boolean;
  readOnly?: boolean;
}

export const PermissionMatrixRow = React.memo(function PermissionMatrixRow({
  resource,
  actions,
  permissions,
  onToggle,
  onToggleRow,
  isApplicable,
  readOnly,
}: PermissionMatrixRowProps) {
  const { t } = useI18n('permissions');

  const applicableActions = useMemo(
    () => actions.filter((a) => isApplicable(resource.resource, a.action)),
    [actions, resource.resource, isApplicable]
  );

  const enabledCount = useMemo(
    () =>
      applicableActions.filter((a) => permissions[`${resource.resource}:${a.action}`] === true)
        .length,
    [applicableActions, permissions, resource.resource]
  );

  const allEnabled = applicableActions.length > 0 && enabledCount === applicableActions.length;

  return (
    <tr className="border-b border-[var(--color-border)]/30 hover:bg-[var(--surface-bg-hover)] transition-colors">
      <td
        className={clsx(
          COL_RESOURCE_NAME,
          'py-2 px-3 text-sm',
          resource.isSubResource
            ? 'pl-8 text-[var(--color-text-secondary)]'
            : 'text-[var(--color-text)] font-medium'
        )}
      >
        {t(resource.labelKey)}
      </td>
      <td className={`${COL_FULL_ACCESS} text-center py-2 px-1`}>
        {applicableActions.length > 0 && (
          <Switch
            isSelected={allEnabled}
            onChange={() =>
              onToggleRow(
                resource.resource,
                applicableActions.map((a) => a.action),
                !allEnabled
              )
            }
            isDisabled={readOnly}
            aria-label={t('MATRIX.FULL_ACCESS_FOR', { resource: t(resource.labelKey) })}
          />
        )}
      </td>
      {actions.map((actionDef) => {
        const applicable = isApplicable(resource.resource, actionDef.action);
        const key = `${resource.resource}:${actionDef.action}`;
        const checked = permissions[key] === true;

        return (
          <td key={actionDef.action} className={`${COL_ACTION} text-center py-2 px-1`}>
            {applicable ? (
              <Checkbox
                isSelected={checked}
                onChange={() => onToggle(resource.resource, actionDef.action)}
                isDisabled={readOnly}
                aria-label={`${t(resource.labelKey)} - ${t(actionDef.labelKey)}`}
              />
            ) : (
              <span className="text-[var(--color-text-secondary)]/30">—</span>
            )}
          </td>
        );
      })}
      <td
        className={`${COL_COUNT} text-center py-2 px-1 text-xs text-[var(--color-text-secondary)]`}
      >
        {enabledCount}/{applicableActions.length}
      </td>
    </tr>
  );
});
