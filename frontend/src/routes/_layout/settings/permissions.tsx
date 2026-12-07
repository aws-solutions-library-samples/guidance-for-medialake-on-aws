/**
 * Permission Sets Layout Route
 *
 * Parent route for /settings/permissions/* — detects child routes via useMatches.
 * If a child route is active, renders Outlet. Otherwise renders the list/compare view.
 *
 * Route: /settings/permissions
 */

import { useState } from 'react';
import { createFileRoute, Outlet, useMatches } from '@tanstack/react-router';
import { useI18n } from '@/i18n';
import { RequirePermission } from '@/authorization';
import { Tabs, TabList, Tab, TabPanel } from '@/shared/components/ui/primitives';
import { PermissionSetList } from '@/features/settings/permissions/components/PermissionSetList';
import { ComparisonView } from '@/features/settings/permissions/components/ComparisonView';
import { usePermissionSets } from '@/features/settings/permissions/hooks/usePermissionSetHooks';
import type { PermissionSet } from '@/features/settings/permissions/types';

export const Route = createFileRoute('/_layout/settings/permissions')({
  component: PermissionsLayout,
});

// Stable empty ref to avoid re-renders
const EMPTY_PS_ARRAY: PermissionSet[] = [];

function ComparisonViewWrapper() {
  const { data } = usePermissionSets({});
  const sets = Array.isArray(data) ? data : EMPTY_PS_ARRAY;
  return <ComparisonView permissionSets={sets} />;
}

function PermissionsListPage() {
  const { t } = useI18n(['permissions', 'common']);
  const [activeTab, setActiveTab] = useState('list');

  return (
    <div className="mx-auto max-w-screen-2xl px-6 py-6 space-y-6">
      <div data-onboarding="permissions-header">
        <h1 className="text-2xl font-semibold text-[var(--color-text)]">
          {t('PERMISSION_SETS.TITLE')}
        </h1>
        <p className="text-sm text-[var(--color-text-secondary)] mt-1">
          {t('PERMISSION_SETS.SUBTITLE')}
        </p>
      </div>

      <Tabs selectedKey={activeTab} onSelectionChange={(key) => setActiveTab(String(key))}>
        <TabList aria-label={t('PERMISSION_SETS.VIEW_TABS')}>
          <Tab id="list">{t('PERMISSION_SETS.TAB_LIST')}</Tab>
          <Tab id="compare" data-onboarding="permissions-compare">
            {t('PERMISSION_SETS.TAB_COMPARE')}
          </Tab>
        </TabList>

        <TabPanel id="list">
          <div className="mt-4">
            <PermissionSetList />
          </div>
        </TabPanel>

        <TabPanel id="compare">
          <div className="mt-4">
            <ComparisonViewWrapper />
          </div>
        </TabPanel>
      </Tabs>
    </div>
  );
}

function PermissionsLayout() {
  const matches = useMatches();
  // Check if a child route (e.g., $permissionSetId) is active
  const hasChildRoute = matches.some(
    (m) =>
      m.routeId !== '/_layout/settings/permissions' &&
      m.routeId.startsWith('/_layout/settings/permissions/')
  );

  return (
    <RequirePermission action="read" subject="Permission">
      {hasChildRoute ? <Outlet /> : <PermissionsListPage />}
    </RequirePermission>
  );
}
