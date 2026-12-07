/**
 * OnboardingHost — when onboarding appears on its own.
 *
 * Load-bearing behaviours:
 *  - the welcome dialog auto-opens on the dashboard for a user who has never
 *    answered it, and NOT once `welcomeSeenAt` is set or the org switch is off;
 *  - focus safety: it does not open while a text input owns focus (it would trap
 *    focus and swallow typing), and opens on blur with
 *    the typed value intact;
 *  - answering it records `welcomeSeenAt`; "Take the tour" starts the basics tour.
 */

import { act, fireEvent, render, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const markWelcomeSeen = vi.fn();
const start = vi.fn();
let onboarding: Record<string, unknown> = { tours: {}, welcomeSeenAt: null, offered: {} };
let systemEnabled = true;
let tenantEnabled = true;
let toursForPage: unknown[] = [];
const markOffered = vi.fn();

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));

vi.mock('@tanstack/react-router', () => ({
  useLocation: ({ select }: { select: (l: { pathname: string }) => unknown }) =>
    select({ pathname: '/' }),
  useNavigate: () => vi.fn(),
}));

vi.mock('../../persistence/onboardingProgress', () => ({
  useOnboardingSettings: () => ({ onboarding, isLoading: false }),
  useOnboardingWriter: () => ({ markWelcomeSeen, markOffered, saveTour: vi.fn() }),
}));

vi.mock('../../api/onboardingHooks', () => ({
  useSystemOnboarding: () => ({
    data: { enabled: systemEnabled, status: 'pending' },
    isLoading: false,
  }),
  useTenantOnboardingPolicy: () => ({ data: { enabled: tenantEnabled }, isLoading: false }),
}));

vi.mock('../../registry/registry', () => ({
  useTourAudience: () => ({ can: () => true, isPlatformAdmin: false, isTenantAdmin: false }),
  toursForPath: () => toursForPage,
  tourNeedsDoing: () => true,
}));

vi.mock('../../engine/useTourControls', () => ({ useTourControls: () => ({ start }) }));

// The welcome's sample-data row needs permissions + queries; it is covered separately.
vi.mock('../../checklists/SampleDataControl', () => ({ SampleDataControl: () => null }));

import { renderHook } from '@testing-library/react';
import { useOnboardingActions } from '../../store/onboardingStore';
import { OnboardingHost } from '../OnboardingHost';

function resetStore() {
  // Reset transient state between tests through the public actions hook.
  const { result, unmount } = renderHook(() => useOnboardingActions());
  act(() => result.current.reset());
  unmount();
}

beforeEach(() => {
  onboarding = { tours: {}, welcomeSeenAt: null, offered: {} };
  systemEnabled = true;
  tenantEnabled = true;
  toursForPage = [];
  markWelcomeSeen.mockClear();
  markOffered.mockClear();
  start.mockClear();
  resetStore();
  vi.stubGlobal('requestAnimationFrame', (cb: (time: number) => void) => {
    cb(0);
    return 0;
  });
});

describe('first-login welcome', () => {
  it('auto-opens on the dashboard for a user who has never answered it', async () => {
    render(<OnboardingHost />);
    expect(await screen.findByRole('dialog')).toBeInTheDocument();
  });

  it('does not open once the welcome has been answered', () => {
    onboarding = { ...onboarding, welcomeSeenAt: '2026-10-01T00:00:00Z' };
    render(<OnboardingHost />);
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('does not open when the tenant turned onboarding off', () => {
    tenantEnabled = false;
    render(<OnboardingHost />);
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('does not open when the user switched prompts off', () => {
    onboarding = { ...onboarding, promptsDisabled: true };
    render(<OnboardingHost />);
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('does not open when an administrator turned onboarding off', () => {
    systemEnabled = false;
    render(<OnboardingHost />);
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('records the answer and starts the basics tour from "Take the tour"', async () => {
    render(<OnboardingHost />);
    await screen.findByRole('dialog');
    fireEvent.click(screen.getByText('ACTIONS.START_TOUR'));
    expect(markWelcomeSeen).toHaveBeenCalledTimes(1);
    expect(start).toHaveBeenCalledWith('basics');
  });

  it('records the answer when skipped', async () => {
    render(<OnboardingHost />);
    await screen.findByRole('dialog');
    fireEvent.click(screen.getByText('ACTIONS.SKIP'));
    expect(markWelcomeSeen).toHaveBeenCalledTimes(1);
    expect(start).not.toHaveBeenCalled();
  });
});

describe('focus safety', () => {
  it('defers while a text input owns focus, then opens on blur with the value intact', async () => {
    render(<input data-testid="global-search" defaultValue="/" />);
    const input = screen.getByTestId('global-search') as HTMLInputElement;
    act(() => input.focus());

    render(<OnboardingHost />);
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(input.value).toBe('/');

    act(() => input.blur());
    expect(await screen.findByRole('dialog')).toBeInTheDocument();
    expect(input.value).toBe('/');
  });

  it('does not defer for non-text focus', async () => {
    render(<button data-testid="some-button">b</button>);
    act(() => screen.getByTestId('some-button').focus());
    render(<OnboardingHost />);
    expect(await screen.findByRole('dialog')).toBeInTheDocument();
  });
});

describe('first-visit tour offer', () => {
  const tour = {
    id: 'assets',
    version: 1,
    category: 'service',
    minutes: 2,
    steps: [],
    offerOnFirstVisit: true,
  };

  function renderWithOffer() {
    onboarding = { ...onboarding, welcomeSeenAt: '2026-10-01T00:00:00Z' };
    toursForPage = [tour];
    vi.useFakeTimers();
    render(
      <>
        <button data-testid="elsewhere">page content</button>
        <OnboardingHost />
      </>
    );
    act(() => {
      vi.advanceTimersByTime(1500);
    });
    vi.useRealTimers();
  }

  it('appears after the page settles and is dismissed by a click anywhere else', () => {
    renderWithOffer();
    expect(screen.getByTestId('section-tour-offer')).toBeInTheDocument();
    fireEvent.pointerDown(screen.getByTestId('elsewhere'));
    expect(markOffered).toHaveBeenCalledWith('assets');
  });

  it('is not dismissed by a click inside the card', () => {
    renderWithOffer();
    fireEvent.pointerDown(screen.getByText('OFFER.TITLE'));
    expect(markOffered).not.toHaveBeenCalled();
  });

  it('is not offered when the user switched prompts off', () => {
    onboarding = { ...onboarding, promptsDisabled: true };
    renderWithOffer();
    expect(screen.queryByTestId('section-tour-offer')).toBeNull();
  });
});
