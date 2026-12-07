/**
 * PermissionMatrix
 *
 * Tabbed permission matrix with action categories as tabs
 * and resource groups as accordion sections.
 */

import { useState } from 'react';
import { Tabs, TabList, Tab, TabPanel } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { ACTION_CATEGORIES, RESOURCE_GROUPS } from '../constants';
import { ResourceGroupAccordion } from './ResourceGroupAccordion';

interface PermissionMatrixProps {
  permissions: Record<string, boolean>;
  onToggle: (resource: string, action: string) => void;
  onToggleRow: (resource: string, actions: string[], value: boolean) => void;
  onToggleColumn: (action: string, resources: string[], value: boolean) => void;
  onToggleGroup: (groupId: string, actions: string[], value: boolean) => void;
  isApplicable: (resource: string, action: string) => boolean;
  readOnly?: boolean;
}

export function PermissionMatrix({
  permissions,
  onToggle,
  onToggleRow,
  onToggleColumn,
  onToggleGroup,
  isApplicable,
  readOnly,
}: PermissionMatrixProps) {
  const { t } = useI18n('permissions');
  const [selectedTab, setSelectedTab] = useState(ACTION_CATEGORIES[0].id);

  return (
    <div className="space-y-4">
      <Tabs selectedKey={selectedTab} onSelectionChange={(key) => setSelectedTab(String(key))}>
        <TabList aria-label={t('MATRIX.ACTION_CATEGORIES')}>
          {ACTION_CATEGORIES.map((cat) => (
            <Tab key={cat.id} id={cat.id}>
              {t(cat.labelKey)}
            </Tab>
          ))}
        </TabList>

        {ACTION_CATEGORIES.map((cat) => (
          <TabPanel key={cat.id} id={cat.id}>
            <div className="space-y-2 mt-4">
              {RESOURCE_GROUPS.map((group) => (
                <ResourceGroupAccordion
                  key={group.id}
                  group={group}
                  actions={cat.actions}
                  permissions={permissions}
                  onToggle={onToggle}
                  onToggleRow={onToggleRow}
                  onToggleColumn={onToggleColumn}
                  onToggleGroup={onToggleGroup}
                  isApplicable={isApplicable}
                  readOnly={readOnly}
                />
              ))}
            </div>
          </TabPanel>
        ))}
      </Tabs>
    </div>
  );
}
