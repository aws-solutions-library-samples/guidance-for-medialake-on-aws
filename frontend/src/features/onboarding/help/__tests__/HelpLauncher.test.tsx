/**
 * HelpLauncher — the "?" in the shell top bar.
 *
 * Load-bearing behaviours: it toggles the help panel; `?` opens it from the
 * keyboard but never while the user is typing; it stays visible while a tour runs.
 */

import { act, fireEvent, render, renderHook, screen } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));

import { clearActiveTourRun, useTourRunActions } from '../../engine/tourStore';
import { useIsHelpOpen, useOnboardingActions } from '../../store/onboardingStore';
import { HelpLauncher } from '../HelpLauncher';

beforeEach(() => {
  const { result } = renderHook(() => useOnboardingActions());
  act(() => result.current.reset());
  act(() => clearActiveTourRun());
});

describe('HelpLauncher', () => {
  it('toggles the help panel', () => {
    render(<HelpLauncher />);
    const open = renderHook(() => useIsHelpOpen());
    fireEvent.click(screen.getByRole('button', { name: 'HELP_PANEL.LAUNCHER' }));
    expect(open.result.current).toBe(true);
  });

  it('opens on "?" but not while typing in a field', () => {
    render(
      <>
        <input aria-label="search" />
        <HelpLauncher />
      </>
    );
    const open = renderHook(() => useIsHelpOpen());
    const input = screen.getByLabelText('search');
    act(() => input.focus());
    fireEvent.keyDown(document, { key: '?' });
    expect(open.result.current).toBe(false);
    act(() => input.blur());
    fireEvent.keyDown(document, { key: '?' });
    expect(open.result.current).toBe(true);
  });

  it('stays on screen while a tour runs, because the last step of the basics tour points at it', () => {
    render(<HelpLauncher />);
    const run = renderHook(() => useTourRunActions());
    act(() => run.result.current.begin('basics', [{ id: 'a' }]));
    const button = screen.getByRole('button', { name: 'HELP_PANEL.LAUNCHER' });
    expect(button).toHaveAttribute('data-onboarding', 'help-launcher');
  });

  it('is a bar button, not a floating one', () => {
    render(<HelpLauncher />);
    const button = screen.getByRole('button', { name: 'HELP_PANEL.LAUNCHER' });
    expect(button.className).not.toMatch(/\bfixed\b/);
    expect(button).toHaveClass('h-8', 'w-8');
  });
});
