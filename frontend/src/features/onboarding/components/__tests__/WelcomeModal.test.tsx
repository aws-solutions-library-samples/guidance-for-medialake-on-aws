/**
 * WelcomeModal — offers choices, starts nothing on its own.
 *
 * Load-bearing behaviours:
 *  - the setup choice is shown to administrators only;
 *  - "Open the guide" navigates to /help and closes (closing records the answer
 *    upstream), it does NOT start a tour or mark any setup done.
 */

import { fireEvent, render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

const navigate = vi.fn();
vi.mock('@tanstack/react-router', () => ({ useNavigate: () => navigate }));
vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));
vi.mock('../../checklists/SampleDataControl', () => ({ SampleDataControl: () => null }));

import { WelcomeModal } from '../WelcomeModal';

const handlers = () => ({ onStartTour: vi.fn(), onSetUp: vi.fn(), onClose: vi.fn() });

describe('WelcomeModal', () => {
  it('offers workspace setup to administrators only', () => {
    const { unmount } = render(<WelcomeModal isAdmin={false} {...handlers()} />);
    expect(screen.queryByText('WELCOME.SETUP_ACTION')).toBeNull();
    unmount();
    render(<WelcomeModal isAdmin {...handlers()} />);
    expect(screen.getByText('WELCOME.SETUP_ACTION')).toBeInTheDocument();
  });

  it('opens the guide and closes without starting a tour or setup', () => {
    const h = handlers();
    render(<WelcomeModal isAdmin {...h} />);
    fireEvent.click(screen.getByText('ACTIONS.OPEN_GUIDE'));
    expect(navigate).toHaveBeenCalledWith({ to: '/help' });
    expect(h.onClose).toHaveBeenCalledTimes(1);
    expect(h.onStartTour).not.toHaveBeenCalled();
    expect(h.onSetUp).not.toHaveBeenCalled();
  });

  it('routes each choice to its own handler', () => {
    const h = handlers();
    render(<WelcomeModal isAdmin {...h} />);
    fireEvent.click(screen.getByText('ACTIONS.START_TOUR'));
    fireEvent.click(screen.getByText('WELCOME.SETUP_ACTION'));
    expect(h.onStartTour).toHaveBeenCalledTimes(1);
    expect(h.onSetUp).toHaveBeenCalledTimes(1);
  });
});
