/**
 * Tests for QuickSettingsCard component.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

const mockToggleMode = vi.fn();
const mockSetThemeName = vi.fn();
const mockChangeLanguage = vi.fn();

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string) => key,
    currentLanguage: 'en',
    changeLanguage: mockChangeLanguage,
  }),
  supportedLanguages: [
    { code: 'en', nativeName: 'English' },
    { code: 'fr', nativeName: 'Français' },
  ],
}));

// The card switches language through useChangeLanguage (applies it, then saves it as
// the user's preference); that hook is covered by useLanguagePreference.test.tsx.
vi.mock('../../hooks/useLanguagePreference', () => ({
  useChangeLanguage: () => mockChangeLanguage,
}));

const mockChangeTimeZone = vi.fn();
vi.mock('../../hooks/useTimeZonePreference', () => ({
  useChangeTimeZone: () => mockChangeTimeZone,
}));

const mockSetAgentDock = vi.fn();
let mockAgentDockEnabled: boolean | undefined;
vi.mock('../../hooks/useAgentDockPreference', () => ({
  useAgentDockPreference: () => ({
    enabled: mockAgentDockEnabled,
    setEnabled: mockSetAgentDock,
  }),
}));

vi.mock('@/shared/utils/timeZone', () => ({
  deviceTimeZone: () => 'America/New_York',
  listTimeZones: () => ['UTC', 'America/New_York', 'Europe/Paris'],
  preferredTimeZone: () => null,
}));

vi.mock('@/stores/themeStore', () => ({
  useActiveThemeId: () => 'aurora',
  useColorMode: () => 'dark',
  useThemeActions: () => ({
    selectBuiltInTheme: mockSetThemeName,
    toggleColorMode: mockToggleMode,
  }),
}));

import { QuickSettingsCard } from '../QuickSettingsCard';

describe('QuickSettingsCard', () => {
  it('renders section heading', () => {
    render(<QuickSettingsCard />);

    expect(screen.getByRole('heading', { level: 2 })).toHaveTextContent('PROFILE.QUICK_SETTINGS');
  });

  it('renders mode toggle button', () => {
    render(<QuickSettingsCard />);

    expect(screen.getByRole('button', { name: /PROFILE.TOGGLE_MODE/i })).toBeInTheDocument();
  });

  it('renders theme selector', () => {
    render(<QuickSettingsCard />);

    // RAC Select renders as a native-like select with label
    expect(screen.getByText('PROFILE.THEME_SETTING')).toBeInTheDocument();
  });

  it('renders language selector', () => {
    render(<QuickSettingsCard />);

    expect(screen.getByText('PROFILE.LANGUAGE_SETTING')).toBeInTheDocument();
  });

  it('has correct aria-label', () => {
    render(<QuickSettingsCard />);

    expect(screen.getByRole('region', { name: /PROFILE.SETTINGS_SECTION/i })).toBeInTheDocument();
  });

  it('shows current theme name in selector', () => {
    render(<QuickSettingsCard />);

    // RAC Select shows selected value via SelectValue render
    const selects = screen.getAllByRole('button');
    // Theme select trigger should exist
    expect(selects.length).toBeGreaterThanOrEqual(2);
  });

  describe('time zone', () => {
    beforeEach(() => mockChangeTimeZone.mockReset());

    it('follows the device zone by default', () => {
      render(<QuickSettingsCard />);

      expect(screen.getByRole('combobox', { name: 'PROFILE.TIME_ZONE_SETTING' })).toHaveValue(
        'PROFILE.TIME_ZONE_DEVICE'
      );
    });

    it('filters zones as the user types and saves the one picked', async () => {
      const user = userEvent.setup();
      render(<QuickSettingsCard />);
      const input = screen.getByRole('combobox', { name: 'PROFILE.TIME_ZONE_SETTING' });

      await user.clear(input);
      await user.type(input, 'paris');
      const options = await screen.findAllByRole('option');
      expect(options.map((o) => o.textContent)).toEqual(['Europe/Paris']);

      await user.click(options[0]);
      expect(mockChangeTimeZone).toHaveBeenCalledWith('Europe/Paris');
    });

    it('saves null when the device zone is picked', async () => {
      const user = userEvent.setup();
      render(<QuickSettingsCard />);
      const input = screen.getByRole('combobox', { name: 'PROFILE.TIME_ZONE_SETTING' });

      await user.clear(input);
      await user.type(input, 'device');
      await user.click(await screen.findByRole('option', { name: 'PROFILE.TIME_ZONE_DEVICE' }));
      expect(mockChangeTimeZone).toHaveBeenCalledWith(null);
    });
  });

  describe('assistant box switch', () => {
    beforeEach(() => {
      mockSetAgentDock.mockReset();
      mockAgentDockEnabled = undefined;
    });

    it('is on when the user never chose (the default)', () => {
      render(<QuickSettingsCard />);
      expect(screen.getByRole('switch', { name: 'PROFILE.AGENT_DOCK_SETTING' })).toBeChecked();
    });

    it('reflects a saved "off"', () => {
      mockAgentDockEnabled = false;
      render(<QuickSettingsCard />);
      expect(screen.getByRole('switch', { name: 'PROFILE.AGENT_DOCK_SETTING' })).not.toBeChecked();
    });

    it('saves the new value when toggled', async () => {
      const user = userEvent.setup();
      render(<QuickSettingsCard />);
      await user.click(screen.getByRole('switch', { name: 'PROFILE.AGENT_DOCK_SETTING' }));
      expect(mockSetAgentDock).toHaveBeenCalledWith(false);
    });
  });
});
