/**
 * Tours over modal dialogs — with the REAL Dialog primitive (react-aria modal).
 *
 * Load-bearing behaviours (each failed before the tour layer was marked as a
 * react-aria top layer):
 *  - clicking the coach mark does NOT close the dialog underneath (react-aria
 *    counted it as an outside interaction and dismissed the dialog, losing input);
 *  - the coach mark is not aria-hidden by the modal, so screen readers reach it;
 *  - focus moved to the coach mark stays there instead of being pulled back in;
 *  - Esc inside the dialog closes the dialog, not the tour.
 */

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { useState } from 'react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { TourDefinition } from '../types';

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));
vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => vi.fn(async () => undefined),
  useLocation: ({ select }: { select: (l: { pathname: string }) => unknown }) =>
    select({ pathname: '/settings/users' }),
}));
vi.mock('@/features/help', () => ({ LearnMoreLink: () => null }));
const saveTour = vi.fn();
vi.mock('../../persistence/onboardingProgress', () => ({
  useOnboardingSettings: () => ({ onboarding: { tours: {} }, isLoading: false }),
  useOnboardingWriter: () => ({ saveTour }),
}));

const tour: TourDefinition = {
  id: 'modal-tour',
  version: 1,
  category: 'basics',
  minutes: 1,
  steps: [{ id: 'in-dialog', target: 'dialog-field' }, { id: 'end' }],
};
vi.mock('../../registry/registry', () => ({
  useTourAudience: () => ({ can: () => true, isPlatformAdmin: false, isTenantAdmin: false }),
  getTour: () => tour,
  isTourVisible: () => true,
  stepsFor: (t: TourDefinition) => t.steps,
}));

import { Dialog } from '@/shared/components/ui/primitives';
import { TourRunner } from '../TourRunner';
import { TOUR_TIMING, useTourControls } from '../useTourControls';
import { clearActiveTourRun } from '../tourStore';

let closed = 0;
function Harness() {
  const { start } = useTourControls();
  const [open, setOpen] = useState(true);
  return (
    <>
      <Dialog
        isOpen={open}
        onClose={() => {
          closed += 1;
          setOpen(false);
        }}
        aria-label="Invite user"
      >
        <input aria-label="Email" data-onboarding="dialog-field" defaultValue="half-typed@" />
        <button type="button" onClick={() => start('modal-tour')}>
          start tour
        </button>
      </Dialog>
      <TourRunner />
    </>
  );
}

const realRect = HTMLElement.prototype.getBoundingClientRect;
beforeEach(() => {
  closed = 0;
  HTMLElement.prototype.getBoundingClientRect = function () {
    return {
      top: 10,
      left: 10,
      width: 100,
      height: 30,
      right: 110,
      bottom: 40,
      x: 10,
      y: 10,
      toJSON: () => ({}),
    } as DOMRect;
  };
  HTMLElement.prototype.scrollIntoView = vi.fn();
  TOUR_TIMING.locateMs = 50;
  TOUR_TIMING.optionalLocateMs = 50;
});
afterEach(() => {
  HTMLElement.prototype.getBoundingClientRect = realRect;
  act(() => clearActiveTourRun());
});

async function startInDialog() {
  render(<Harness />);
  fireEvent.click(screen.getByText('start tour'));
  await waitFor(() => expect(screen.getByTestId('tour-coach-mark')).toBeInTheDocument());
}

/** A pointer press + click, the sequence react-aria's outside-interaction hook reads. */
function pressOn(el: Element) {
  fireEvent.pointerDown(el, { pointerId: 1, pointerType: 'mouse', button: 0 });
  fireEvent.mouseDown(el, { button: 0 });
  fireEvent.pointerUp(el, { pointerId: 1, pointerType: 'mouse', button: 0 });
  fireEvent.mouseUp(el, { button: 0 });
  fireEvent.click(el, { button: 0 });
}

describe('tour over a modal dialog', () => {
  it('clicking the coach mark leaves the dialog — and what was typed — alone', async () => {
    await startInDialog();
    pressOn(screen.getByTestId('tour-coach-mark'));
    pressOn(screen.getByText('ACTIONS.NEXT'));
    await waitFor(() =>
      expect(screen.getByTestId('tour-coach-mark').querySelector('h2')?.textContent).toBe(
        'TOURS.MODAL_TOUR.STEPS.END.TITLE'
      )
    );
    expect(closed).toBe(0);
    expect((screen.getByLabelText('Email') as HTMLInputElement).value).toBe('half-typed@');
  });

  it('keeps the coach mark visible to assistive tech and focusable', async () => {
    await startInDialog();
    const layer = screen.getByTestId('tour-layer');
    expect(layer).toHaveAttribute('data-react-aria-top-layer');
    expect(layer.closest('[aria-hidden="true"]')).toBeNull();
    expect(layer.closest('[inert]')).toBeNull();
    // Focus moved to the card (the step announcement) stays on the card.
    await waitFor(() => expect(document.activeElement).toBe(screen.getByTestId('tour-coach-mark')));
  });

  it('Esc inside the dialog closes the dialog, not the tour', async () => {
    await startInDialog();
    const field = screen.getByLabelText('Email');
    act(() => field.focus());
    fireEvent.keyDown(field, { key: 'Escape' });
    await waitFor(() => expect(closed).toBe(1));
    expect(saveTour).not.toHaveBeenCalledWith(
      'modal-tour',
      expect.objectContaining({ status: 'dismissed' })
    );
  });

  it('an Esc that reaches the document while focus is in a dialog does not end the tour', async () => {
    // react-aria normally swallows the dialog's Esc before the document sees it;
    // this pins the runner's own guard for the case it does not.
    await startInDialog();
    act(() => screen.getByLabelText('Email').focus());
    fireEvent.keyDown(document, { key: 'Escape' });
    expect(screen.getByTestId('tour-coach-mark')).toBeInTheDocument();
    // From the tour itself, Esc still ends it.
    act(() => screen.getByTestId('tour-coach-mark').focus());
    fireEvent.keyDown(document, { key: 'Escape' });
    await waitFor(() => expect(screen.queryByTestId('tour-coach-mark')).toBeNull());
  });
});
