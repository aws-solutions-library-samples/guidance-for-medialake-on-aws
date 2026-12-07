/**
 * AiModelsPage — tabbed layout for the Models Service.
 *
 * Tabs: Aliases, Models, Self-hosted, Locations, Providers, Policy, Usage.
 */

import { useEffect, useRef } from 'react';
import type { Key } from 'react-aria-components';
import { useNavigate, useSearch } from '@tanstack/react-router';
import { usePermission } from '@/authorization';
import { motion } from 'framer-motion';
import { Tabs, TabList, Tab, TabPanel } from '@/shared/components/ui/primitives';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { PageHeader } from '@/shared/components/layout';
import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { useI18n } from '@/i18n';
import { AliasList } from './AliasList';
import { ProviderList } from './ProviderList';
import { ModelCatalogList } from './ModelCatalogList';
import { ModelPolicyEditor } from './ModelPolicyEditor';
import { InvocationLog } from './InvocationLog';
import { SelfHostedModels } from './SelfHostedModels';
import { RuntimeLocations } from './RuntimeLocations';
import { RuntimeMatrix } from './RuntimeMatrix';

export function AiModelsPage() {
  const { t } = useI18n('workflows');
  // Self-hosted models and locations are deployment-wide (`platform.models`): a tenant admin
  // sees neither tab rather than two panels of "Failed to load data".
  const { can } = usePermission();
  const platformModels = can('read', 'PlatformModel');
  // Aliases need `models.aliases:list`; an Editor holds `models:read` alone.
  const aliases = can('list', 'Alias');
  const tabs = [
    ...(aliases ? ['aliases'] : []),
    'models',
    ...(platformModels ? ['self-hosted', 'locations'] : []),
    'providers',
    'policy',
    'usage',
  ];
  // The tab lives in the URL (`?tab=`), so it can be linked to and survives a reload.
  const search = useSearch({ strict: false }) as { tab?: string };
  const navigate = useNavigate();
  const selectedTab: Key = search.tab && tabs.includes(search.tab) ? search.tab : tabs[0]!;
  const setSelectedTab = (key: Key) =>
    void navigate({
      to: '.',
      search: (prev: Record<string, unknown>) => ({ ...prev, tab: String(key) }),
      replace: true,
    });
  const tabsRef = useRef<HTMLDivElement>(null);

  // On a narrow screen the tab list scrolls, and switching panels re-lays the
  // page out, which snapped the list back to its start and hid the tab just
  // selected (Policy, at 390px). Keep the selected tab in view after every
  // switch. Horizontal only: scrollIntoView would also scroll the page.
  useEffect(() => {
    const frame = requestAnimationFrame(() => {
      const list = tabsRef.current?.querySelector<HTMLElement>('[role="tablist"]');
      const tab = list?.querySelector<HTMLElement>('[role="tab"][aria-selected="true"]');
      if (!list || !tab) return;
      const left = tab.offsetLeft - list.offsetLeft;
      const right = left + tab.offsetWidth;
      if (left < list.scrollLeft) list.scrollLeft = left;
      else if (right > list.scrollLeft + list.clientWidth)
        list.scrollLeft = right - list.clientWidth;
    });
    return () => cancelAnimationFrame(frame);
  }, [selectedTab]);

  return (
    <motion.div
      initial={{ opacity: 0, y: 20 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.3 }}
      className="space-y-6 p-6"
    >
      <PageHeader title={t('AI_MODELS.TITLE')} description={t('AI_MODELS.SUBTITLE')} />

      <QueryErrorResetBoundary>
        {({ reset }) => (
          <FeatureErrorBoundary feature="AiModels" onReset={reset}>
            <div ref={tabsRef}>
              <Tabs
                aria-label={t('AI_MODELS.TABS_LABEL')}
                selectedKey={selectedTab}
                onSelectionChange={setSelectedTab}
              >
                {/*
                Six tabs are wider than a phone. The list scrolls horizontally
                instead of overflowing: with the default `overflow: visible` the
                Policy and Usage tabs sat past the viewport edge at 390px, where
                they could be neither seen nor reached.
              */}
                <TabList className="min-w-0 overflow-x-auto overflow-y-hidden [scrollbar-width:thin]">
                  {aliases && (
                    <Tab id="aliases" className="shrink-0 whitespace-nowrap">
                      {t('AI_MODELS.TABS.ALIASES')}
                    </Tab>
                  )}
                  <Tab id="models" className="shrink-0 whitespace-nowrap">
                    {t('AI_MODELS.TABS.MODELS')}
                  </Tab>
                  {platformModels && (
                    <Tab id="self-hosted" className="shrink-0 whitespace-nowrap">
                      {t('AI_MODELS.TABS.SELF_HOSTED')}
                    </Tab>
                  )}
                  {platformModels && (
                    <Tab id="locations" className="shrink-0 whitespace-nowrap">
                      {t('AI_MODELS.TABS.LOCATIONS')}
                    </Tab>
                  )}
                  <Tab id="providers" className="shrink-0 whitespace-nowrap">
                    {t('AI_MODELS.TABS.PROVIDERS')}
                  </Tab>
                  <Tab id="policy" className="shrink-0 whitespace-nowrap">
                    {t('AI_MODELS.TABS.POLICY')}
                  </Tab>
                  <Tab id="usage" className="shrink-0 whitespace-nowrap">
                    {t('AI_MODELS.TABS.USAGE')}
                  </Tab>
                </TabList>
                {aliases && (
                  <TabPanel id="aliases">
                    <AliasList />
                  </TabPanel>
                )}
                <TabPanel id="models">
                  <ModelCatalogList />
                </TabPanel>
                {platformModels && (
                  <TabPanel id="self-hosted">
                    <SelfHostedModels />
                  </TabPanel>
                )}
                {platformModels && (
                  <TabPanel id="locations">
                    <div className="space-y-6">
                      <RuntimeLocations />
                      <RuntimeMatrix />
                    </div>
                  </TabPanel>
                )}
                <TabPanel id="providers">
                  <ProviderList />
                </TabPanel>
                <TabPanel id="policy">
                  <ModelPolicyEditor />
                </TabPanel>
                <TabPanel id="usage">
                  <InvocationLog />
                </TabPanel>
              </Tabs>
            </div>
          </FeatureErrorBoundary>
        )}
      </QueryErrorResetBoundary>
    </motion.div>
  );
}
