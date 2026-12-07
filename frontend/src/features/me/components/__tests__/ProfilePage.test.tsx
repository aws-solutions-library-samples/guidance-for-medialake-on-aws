/* eslint-disable @typescript-eslint/no-explicit-any */
/**
 * Tests for ProfilePage component.
 *
 * Tests rendering, loading states, error states, and data display.
 * Uses jsdom + RTL + MSW for API mocking.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

// Mock the hooks
vi.mock('../../api/meHooks', () => ({
  useProfile: vi.fn(),
  useUpdateProfile: vi.fn(() => ({ mutate: vi.fn(), isPending: false })),
  useAccount: vi.fn(),
  // The onboarding card on this page reads/writes the settings namespace.
  useSettings: vi.fn(() => ({ data: undefined, isLoading: false })),
  useUpdateSettings: vi.fn(() => ({ mutate: vi.fn(), isPending: false })),
}));

const toastError = vi.hoisted(() => vi.fn());
vi.mock('@/config/design-system', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/config/design-system')>()),
  toast: { error: toastError, success: vi.fn() },
}));

vi.mock('../../hooks/useChangePassword', () => ({
  useChangePassword: vi.fn(() => ({ mutateAsync: vi.fn(), isPending: false })),
  changePasswordFailure: vi.fn(() => 'FAILED'),
}));

vi.mock('../../hooks/useTimeZonePreference', () => ({
  useChangeTimeZone: () => vi.fn(),
}));

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string) => key,
    currentLanguage: 'en',
    changeLanguage: vi.fn(),
  }),
  supportedLanguages: [
    { code: 'en', nativeName: 'English' },
    { code: 'fr', nativeName: 'Français' },
  ],
}));

// The appearance controls are part of the profile page (not a separate tab), so
// this mock has to satisfy everything ModeToggles / ThemeGallery read. Spread the
// real module and override only the hooks, rather than enumerating its surface —
// the previous hand-listed mock silently passed only because the appearance tab
// was never mounted.
vi.mock('@/stores/themeStore', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/stores/themeStore')>();
  return {
    ...actual,
    useActiveThemeId: () => 'aurora',
    useColorMode: () => 'dark',
    useReduceEffects: () => false,
    useThemeActions: () => ({
      selectBuiltInTheme: vi.fn(),
      toggleColorMode: vi.fn(),
      setReduceEffects: vi.fn(),
    }),
    useCustomProfiles: () => [],
  };
});

vi.mock('@/utils/logger', () => ({
  logger: { info: vi.fn(), error: vi.fn(), warn: vi.fn(), debug: vi.fn() },
}));

import { ProfilePage } from '../ProfilePage';
import { useProfile, useAccount, useUpdateProfile } from '../../api/meHooks';

function createWrapper() {
  const queryClient = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  return ({ children }: { children: React.ReactNode }) => (
    <QueryClientProvider client={queryClient}>{children}</QueryClientProvider>
  );
}

const mockProfile = {
  userId: 'user-123',
  email: 'test@example.com',
  displayName: 'Test User',
  memberSince: '2025-01-01T00:00:00Z',
  mfaEnabled: false,
  groups: [{ id: 'g1', name: 'Editors' }],
};

const mockAccount = {
  status: 'active' as const,
  mfaEnabled: false,
  lastLogin: '2025-06-01T00:00:00Z',
  createdAt: '2025-01-01T00:00:00Z',
};

describe('ProfilePage', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('renders the profile title', () => {
    vi.mocked(useProfile).mockReturnValue({
      data: mockProfile,
      isLoading: false,
      error: null,
      refetch: vi.fn(),
    } as any);
    vi.mocked(useAccount).mockReturnValue({ data: mockAccount, isLoading: false } as any);

    render(<ProfilePage />, { wrapper: createWrapper() });

    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('PROFILE.TITLE');
  });

  it('renders appearance as a section of the page, not a separate tab', () => {
    // The avatar menu's "Appearance" item is gone, so the theme controls have to
    // be reachable from the profile page itself — with no tab to activate first.
    vi.mocked(useProfile).mockReturnValue({
      data: mockProfile,
      isLoading: false,
      error: null,
      refetch: vi.fn(),
    } as any);
    vi.mocked(useAccount).mockReturnValue({ data: mockAccount, isLoading: false } as any);

    render(<ProfilePage />, { wrapper: createWrapper() });

    expect(screen.queryByRole('tablist')).not.toBeInTheDocument();
    expect(screen.queryByRole('tab')).not.toBeInTheDocument();
    // Landmark + heading, so the section is navigable rather than an unlabelled
    // run-on of the profile cards.
    expect(screen.getByRole('region', { name: 'APPEARANCE.TITLE' })).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 2, name: 'APPEARANCE.TITLE' })).toBeInTheDocument();
  });

  it('shows error state when profile fails to load', () => {
    vi.mocked(useProfile).mockReturnValue({
      data: undefined,
      isLoading: false,
      error: new Error('Network error'),
      refetch: vi.fn(),
    } as any);
    vi.mocked(useAccount).mockReturnValue({ data: undefined, isLoading: false } as any);

    render(<ProfilePage />, { wrapper: createWrapper() });

    expect(screen.getByRole('heading', { level: 2 })).toHaveTextContent('PROFILE.UNABLE_TO_LOAD');
    expect(screen.getByRole('button', { name: /ACTIONS.RETRY/i })).toBeInTheDocument();
  });

  it('renders all profile sections when data loads', () => {
    vi.mocked(useProfile).mockReturnValue({
      data: mockProfile,
      isLoading: false,
      error: null,
      refetch: vi.fn(),
    } as any);
    vi.mocked(useAccount).mockReturnValue({ data: mockAccount, isLoading: false } as any);

    render(<ProfilePage />, { wrapper: createWrapper() });

    expect(screen.getByRole('region', { name: /PROFILE.PROFILE_HEADER/i })).toBeInTheDocument();
    expect(screen.getByRole('region', { name: /PROFILE.SECURITY_SECTION/i })).toBeInTheDocument();
    // The statistics card is gone: it showed placeholder zeros as real numbers.
    expect(screen.queryByRole('region', { name: /PROFILE.STATS_SECTION/i })).toBeNull();
    expect(screen.getByRole('region', { name: /PROFILE.TEAMS_SECTION/i })).toBeInTheDocument();
    expect(screen.getByRole('region', { name: /PROFILE.SETTINGS_SECTION/i })).toBeInTheDocument();
  });

  it('shows loading skeletons while data is loading', () => {
    vi.mocked(useProfile).mockReturnValue({
      data: undefined,
      isLoading: true,
      error: null,
      refetch: vi.fn(),
    } as any);
    vi.mocked(useAccount).mockReturnValue({ data: undefined, isLoading: true } as any);

    render(<ProfilePage />, { wrapper: createWrapper() });

    // Should show the page title even while loading
    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('PROFILE.TITLE');
  });

  it('tells the user why a display name was refused', async () => {
    const user = userEvent.setup();
    vi.mocked(useProfile).mockReturnValue({
      data: mockProfile,
      isLoading: false,
      error: null,
      refetch: vi.fn(),
    } as any);
    vi.mocked(useAccount).mockReturnValue({ data: mockAccount, isLoading: false } as any);
    const mutate = vi.fn((_vars, options) =>
      options.onError({ code: 'INVALID_DISPLAY_NAME', message: 'refused' })
    );
    vi.mocked(useUpdateProfile).mockReturnValue({ mutate, isPending: false } as any);

    render(<ProfilePage />, { wrapper: createWrapper() });
    await user.click(screen.getByRole('button', { name: 'PROFILE.EDIT_DISPLAY_NAME' }));
    await user.type(screen.getByRole('textbox', { name: 'PROFILE.DISPLAY_NAME' }), '{Enter}');

    expect(mutate).toHaveBeenCalled();
    expect(toastError).toHaveBeenCalledWith('PROFILE.DISPLAY_NAME_INVALID');
  });
});
