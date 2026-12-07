/**
 * ToursModal — lists every visible tour with progress; starting one closes the
 * dialog first.
 */

import { act, fireEvent, render, renderHook, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const start = vi.fn();
vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));
vi.mock('../../engine/useTourControls', () => ({ useTourControls: () => ({ start }) }));
vi.mock('../../persistence/onboardingProgress', () => ({
  useOnboardingSettings: () => ({
    onboarding: { tours: { assets: { status: 'completed', version: 1 } } },
    isLoading: false,
  }),
}));
vi.mock('../../registry/registry', () => ({
  useTourAudience: () => ({ can: () => true, isPlatformAdmin: false, isTenantAdmin: false }),
  listTours: () => [
    { id: 'basics', version: 1, category: 'basics', minutes: 3, steps: [] },
    { id: 'assets', version: 1, category: 'service', minutes: 2, steps: [] },
    { id: 'platform', version: 1, category: 'setup', minutes: 4, steps: [] },
  ],
  isTourVisible: (t: { id: string }) => t.id !== 'platform',
  tourIsDone: (_t: { id: string }, p?: { status: string }) => !!p && p.status === 'completed',
}));

import { useOnboardingActions } from '../../store/onboardingStore';
import { ToursModal } from '../ToursModal';

beforeEach(() => {
  start.mockClear();
  vi.stubGlobal('requestAnimationFrame', (cb: (t: number) => void) => {
    cb(0);
    return 0;
  });
});

function openModal() {
  const { result } = renderHook(() => useOnboardingActions());
  act(() => result.current.openTours());
}

describe('ToursModal', () => {
  it('renders nothing until opened, then lists only the tours the viewer may take', () => {
    render(<ToursModal />);
    expect(screen.queryByRole('dialog')).toBeNull();
    openModal();
    expect(screen.getByRole('dialog')).toBeInTheDocument();
    expect(screen.getByText('TOURS.BASICS.TITLE')).toBeInTheDocument();
    expect(screen.getByText('TOURS.ASSETS.TITLE')).toBeInTheDocument();
    expect(screen.queryByText('TOURS.PLATFORM.TITLE')).toBeNull();
  });

  it('shows progress and offers replay for a finished tour', () => {
    render(<ToursModal />);
    openModal();
    expect(screen.getByText('HUB.DONE')).toBeInTheDocument();
    expect(screen.getByText('HUB.REPLAY')).toBeInTheDocument();
  });

  it('closes, then starts the chosen tour', async () => {
    render(<ToursModal />);
    openModal();
    fireEvent.click(screen.getByText('HUB.START'));
    await waitFor(() => expect(screen.queryByRole('dialog')).toBeNull());
    expect(start).toHaveBeenCalledWith('basics', { resume: false });
  });
});
