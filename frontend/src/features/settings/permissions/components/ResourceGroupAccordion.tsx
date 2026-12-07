/**
 * ResourceGroupAccordion
 *
 * Accordion section for a resource group containing a group-level toggle
 * and PermissionMatrixRow children inside a table.
 */

import { useMemo } from 'react';
import { Accordion, AccordionItem, Switch } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { TABLE_CLASS } from './matrixColumns';
import { PermissionMatrixHeader } from './PermissionMatrixHeader';
import { PermissionMatrixRow } from './PermissionMatrixRow';
import type { ResourceGroup, ActionDef } from '../types';

interface ResourceGroupAccordionProps {
  group: ResourceGroup;
  actions: ActionDef[];
  permissions: Record<string, boolean>;
  onToggle: (resource: string, action: string) => void;
  onToggleRow: (resource: string, actions: string[], value: boolean) => void;
  onToggleColumn: (action: string, resources: string[], value: boolean) => void;
  onToggleGroup: (groupId: string, actions: string[], value: boolean) => void;
  isApplicable: (resource: string, action: string) => boolean;
  readOnly?: boolean;
}

export function ResourceGroupAccordion({
  group,
  actions,
  permissions,
  onToggle,
  onToggleRow,
  onToggleColumn,
  onToggleGroup,
  isApplicable,
  readOnly,
}: ResourceGroupAccordionProps) {
  const { t } = useI18n('permissions');

  const resources = useMemo(() => group.resources.map((r) => r.resource), [group.resources]);

  const { enabledCount, totalCount } = useMemo(() => {
    let enabled = 0;
    let total = 0;
    for (const res of group.resources) {
      for (const action of res.applicableActions) {
        total++;
        if (permissions[`${res.resource}:${action}`] === true) {
          enabled++;
        }
      }
    }
    return { enabledCount: enabled, totalCount: total };
  }, [group.resources, permissions]);

  const allEnabled = totalCount > 0 && enabledCount === totalCount;
  const allActions = useMemo(() => actions.map((a) => a.action), [actions]);

  return (
    <Accordion defaultExpandedKeys={[group.id]}>
      <AccordionItem
        id={group.id}
        title={
          <div className="flex items-center justify-between w-full pr-2">
            <span className="text-sm font-medium text-[var(--color-text)]">
              {t(group.labelKey)}
            </span>
            <div className="flex items-center gap-3" onClick={(e) => e.stopPropagation()}>
              <span className="text-xs text-[var(--color-text-secondary)]">
                {enabledCount}/{totalCount}
              </span>
              {!readOnly && (
                <Switch
                  isSelected={allEnabled}
                  onChange={() => onToggleGroup(group.id, allActions, !allEnabled)}
                  aria-label={t('MATRIX.TOGGLE_GROUP', { group: t(group.labelKey) })}
                />
              )}
            </div>
          </div>
        }
      >
        <div className="overflow-x-auto">
          <table className={TABLE_CLASS} role="table">
            <PermissionMatrixHeader
              actions={actions}
              resources={resources}
              permissions={permissions}
              onToggleColumn={onToggleColumn}
              isApplicable={isApplicable}
              readOnly={readOnly}
            />
            <tbody>
              {group.resources.map((resource) => (
                <PermissionMatrixRow
                  key={resource.resource}
                  resource={resource}
                  actions={actions}
                  permissions={permissions}
                  onToggle={onToggle}
                  onToggleRow={onToggleRow}
                  isApplicable={isApplicable}
                  readOnly={readOnly}
                />
              ))}
            </tbody>
          </table>
        </div>
      </AccordionItem>
    </Accordion>
  );
}
