import { useCallback, useMemo, useState } from 'react';
import { motion } from 'framer-motion';
import clsx from 'clsx';
import { Settings, Sun, Moon } from 'lucide-react';
import { useI18n, supportedLanguages, type SupportedLanguage } from '@/i18n';
import { useActiveThemeId, useColorMode, useThemeActions } from '@/stores/themeStore';
import { Button, Select, SelectItem, ignoreCleared } from '@/config/design-system';
import { ComboBox, ComboBoxItem, Switch } from '@/shared/components/ui/primitives';
import { surfaceClasses } from '@/config/surface';
import { themes, type ThemeName } from '@/config/themes';
import { useChangeLanguage } from '../hooks/useLanguagePreference';
import { useChangeTimeZone } from '../hooks/useTimeZonePreference';
import { useAgentDockPreference } from '../hooks/useAgentDockPreference';
import { modShortcutLabel } from '@/shared/utils/platform';
import { deviceTimeZone, listTimeZones, preferredTimeZone } from '@/shared/utils/timeZone';

/** Picker key for "follow the device's zone" (saved as `timezone: null`). */
const DEVICE_ZONE = 'device';

const themeItems = (Object.keys(themes) as ThemeName[]).map((theme) => ({
  id: theme,
  // Authored display name ('Tokyo Night'), not a mechanical capitalization
  label: themes[theme].displayName,
}));

export function QuickSettingsCard() {
  const { t, currentLanguage } = useI18n('settings');
  const changeLanguage = useChangeLanguage();
  const themeName = useActiveThemeId();
  const mode = useColorMode();
  const { selectBuiltInTheme: setThemeName, toggleColorMode: toggleMode } = useThemeActions();

  const handleThemeChange = useCallback(
    (key: string) => {
      if (key) setThemeName(key as ThemeName);
    },
    [setThemeName]
  );

  const agentDock = useAgentDockPreference();

  const changeTimeZone = useChangeTimeZone();
  // Re-rendered on a zone change: useI18n is bound to the timeZoneChanged event.
  const selectedZone = preferredTimeZone() ?? DEVICE_ZONE;
  const zoneItems = useMemo(
    () => [
      {
        id: DEVICE_ZONE,
        label: t('PROFILE.TIME_ZONE_DEVICE', { zone: deviceTimeZone() || 'UTC' }),
      },
      ...listTimeZones().map((zone) => ({ id: zone, label: zone.replace(/_/g, ' ') })),
    ],
    [t]
  );
  const selectedZoneLabel = zoneItems.find((item) => item.id === selectedZone)?.label ?? '';
  // What the user is typing; null while the field shows the selected zone.
  const [zoneQuery, setZoneQuery] = useState<string | null>(null);
  const filteredZones = useMemo(() => {
    const query = zoneQuery?.trim().toLowerCase();
    if (!query || zoneQuery === selectedZoneLabel) return zoneItems;
    return zoneItems.filter(
      (item) => item.label.toLowerCase().includes(query) || item.id.toLowerCase().includes(query)
    );
  }, [zoneItems, zoneQuery, selectedZoneLabel]);

  const handleTimeZoneChange = useCallback(
    (key: string | null) => {
      if (!key) return;
      changeTimeZone(key === DEVICE_ZONE ? null : key);
      setZoneQuery(null);
    },
    [changeTimeZone]
  );

  const handleLanguageChange = useCallback(
    (key: string) => {
      if (key) void changeLanguage(key as SupportedLanguage);
    },
    [changeLanguage]
  );

  return (
    <motion.div
      initial={{ opacity: 0, y: 20 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.3, delay: 0.4 }}
      className={clsx(surfaceClasses('card'), 'p-6')}
      role="region"
      aria-label={t('PROFILE.SETTINGS_SECTION')}
    >
      <div className="flex items-center gap-2 mb-4">
        <Settings className="w-5 h-5 text-primary" />
        <h2 className="text-lg font-semibold text-text">{t('PROFILE.QUICK_SETTINGS')}</h2>
      </div>

      <div className="space-y-5">
        {/* Theme Setting */}
        <div>
          <h3 className="text-sm font-medium text-text mb-2">{t('PROFILE.THEME_SETTING')}</h3>
          <Select
            items={themeItems}
            selectedKey={themeName}
            onSelectionChange={ignoreCleared(handleThemeChange)}
            aria-label={t('PROFILE.SELECT_THEME')}
          >
            {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
          </Select>
        </div>

        {/* Dark/Light Mode Toggle */}
        <div className="flex items-center justify-between">
          <span className="text-sm text-text">{t('PROFILE.MODE')}</span>
          <Button
            variant="secondary"
            size="sm"
            onPress={toggleMode}
            aria-label={t('PROFILE.TOGGLE_MODE')}
          >
            {mode === 'dark' ? <Moon className="w-4 h-4 mr-2" /> : <Sun className="w-4 h-4 mr-2" />}
            {mode === 'dark' ? t('APPEARANCE.DARK_MODE') : t('APPEARANCE.LIGHT_MODE')}
          </Button>
        </div>

        {/* Language Setting */}
        <div>
          <h3 className="text-sm font-medium text-text mb-2">{t('PROFILE.LANGUAGE_SETTING')}</h3>
          <Select
            items={supportedLanguages.map((lang) => ({ id: lang.code, label: lang.nativeName }))}
            selectedKey={currentLanguage}
            onSelectionChange={ignoreCleared(handleLanguageChange)}
            aria-label={t('PROFILE.SELECT_LANGUAGE')}
          >
            {(item) => <SelectItem id={item.id}>{item.label}</SelectItem>}
          </Select>
        </div>

        {/* Time zone: dates follow the language; times are shown in this zone */}
        <ComboBox
          label={t('PROFILE.TIME_ZONE_SETTING')}
          items={filteredZones}
          inputValue={zoneQuery ?? selectedZoneLabel}
          onInputChange={setZoneQuery}
          selectedKey={selectedZone}
          onSelectionChange={handleTimeZoneChange}
          placeholder={t('PROFILE.SELECT_TIME_ZONE')}
        >
          {(item) => <ComboBoxItem id={item.id}>{item.label}</ComboBoxItem>}
        </ComboBox>

        {/* The "Ask the assistant" box at the bottom of pages */}
        <div>
          <Switch
            isSelected={agentDock.enabled !== false}
            onChange={(selected) => agentDock.setEnabled(selected)}
            data-testid="quick-settings-agent-dock"
          >
            {t('PROFILE.AGENT_DOCK_SETTING')}
          </Switch>
          <p className="mt-1 text-xs text-text-secondary">
            {t('PROFILE.AGENT_DOCK_HINT', { shortcut: modShortcutLabel('i') })}
          </p>
        </div>
      </div>
    </motion.div>
  );
}
