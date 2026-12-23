import { createFileRoute } from '@tanstack/react-router';
import { useState } from 'react';
import { motion } from 'framer-motion';
import { useI18n } from '@/i18n';
import { usePermission } from '@/authorization';
import { Tabs, TabList, Tab, TabPanel } from '@/shared/components/ui/primitives';
import { OrgThemeSettings, ThemeGallery, ModeToggles } from '@/features/theme-management';

type AppearanceTab = 'themes' | 'branding';

export const Route = createFileRoute('/_layout/settings/appearance')({
  validateSearch: (search: Record<string, unknown>): { tab?: AppearanceTab } => ({
    tab: search.tab === 'branding' || search.tab === 'themes' ? search.tab : undefined,
  }),
  component: AppearanceSettingsPage,
});

function AppearanceSettingsPage() {
  const { t } = useI18n('settings');
  const { can } = usePermission();
  const isAdmin = can('manage', 'Setting');
  const { tab: initialTab } = Route.useSearch();
  const [tab, setTab] = useState<string>(initialTab ?? 'themes');

  return (
    <motion.div
      initial={{ opacity: 0, y: 20 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.3 }}
      className="space-y-6"
    >
      <div data-onboarding="settings-appearance">
        <h1 className="text-2xl font-bold text-text">{t('APPEARANCE.TITLE')}</h1>
        <p className="text-text-secondary mt-1">
          {isAdmin ? t('ORG_THEME_SETTINGS.DESC') : t('APPEARANCE.USER_DESC')}
        </p>
      </div>

      {isAdmin ? (
        // Admin: themes and branding are two distinct tasks — tab them rather
        // than stack them in one long scroll (Branding was previously buried
        // at the bottom of the org theme page).
        <Tabs selectedKey={tab} onSelectionChange={(key) => setTab(String(key))}>
          <TabList aria-label={t('APPEARANCE.TITLE')}>
            <Tab id="themes">{t('APPEARANCE.TAB_THEMES')}</Tab>
            <Tab id="branding">{t('APPEARANCE.TAB_BRANDING')}</Tab>
          </TabList>
          <TabPanel id="themes">
            <OrgThemeSettings section="themes" />
          </TabPanel>
          <TabPanel id="branding">
            <OrgThemeSettings section="branding" />
          </TabPanel>
        </Tabs>
      ) : (
        <>
          <ThemeGallery />
          <ModeToggles />
        </>
      )}
    </motion.div>
  );
}
