/**
 * OnboardingUserCard — the user's own prompts switch on the profile page.
 *
 * The switch is phrased positively ("offer me tours and tips"), so it is ON when
 * promptsDisabled is false and turning it off writes promptsDisabled: true.
 */

import { render, screen, fireEvent } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { OnboardingUserCard } from '../OnboardingUserCard';

let promptsDisabled = false;
const setPromptsDisabled = vi.fn();
const openTours = vi.fn();

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));
vi.mock('../../persistence/onboardingProgress', () => ({
  useOnboardingSettings: () => ({ onboarding: { promptsDisabled }, isLoading: false }),
  useOnboardingWriter: () => ({ setPromptsDisabled }),
}));
vi.mock('../../store/onboardingStore', () => ({
  useOnboardingActions: () => ({ openTours }),
}));

beforeEach(() => {
  promptsDisabled = false;
  vi.clearAllMocks();
});

describe('OnboardingUserCard', () => {
  it('is on when prompts are not disabled and turning it off writes promptsDisabled: true', () => {
    render(<OnboardingUserCard />);
    const sw = screen.getByRole('switch', { name: 'USER_CARD.PROMPTS_LABEL' });
    expect(sw).toBeChecked();
    fireEvent.click(sw);
    expect(setPromptsDisabled).toHaveBeenCalledWith(true);
  });

  it('is off when prompts are disabled and turning it on writes promptsDisabled: false', () => {
    promptsDisabled = true;
    render(<OnboardingUserCard />);
    const sw = screen.getByRole('switch', { name: 'USER_CARD.PROMPTS_LABEL' });
    expect(sw).not.toBeChecked();
    fireEvent.click(sw);
    expect(setPromptsDisabled).toHaveBeenCalledWith(false);
  });

  it('keeps tours reachable from the card', () => {
    render(<OnboardingUserCard />);
    fireEvent.click(screen.getByRole('button', { name: 'USER_CARD.OPEN_TOURS' }));
    expect(openTours).toHaveBeenCalledTimes(1);
  });
});
