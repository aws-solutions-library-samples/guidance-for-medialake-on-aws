/**
 * TourRunner — walks a tour against real DOM anchors.
 *
 * Load-bearing behaviours:
 *  - the spotlighted element stays clickable on an interactive step (the reason
 *    the engine exists: react-tourlight made the whole app inert);
 *  - a non-interactive step covers its target so a stray click cannot wander off;
 *  - an interactive click step advances when the user clicks the real element;
 *  - an optional step whose anchor never renders is skipped; a required one is
 *    shown with a "not on screen" note instead of stalling;
 *  - finishing / ending / leaving the step's route persist completed / dismissed
 *    / in_progress (with the resume step).
 */

import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import type { TourDefinition } from '../types';

const saveTour = vi.fn();
const navigate = vi.fn(async () => undefined);
let pathname = '/';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

vi.mock('@tanstack/react-router', () => ({
  useNavigate: () => navigate,
  useLocation: ({ select }: { select: (l: { pathname: string }) => unknown }) =>
    select({ pathname }),
}));

vi.mock('@/shared/components/ui/primitives', () => ({
  Button: ({ children, onPress, ...rest }: { children: React.ReactNode; onPress?: () => void }) => (
    <button type="button" onClick={onPress} {...rest}>
      {children}
    </button>
  ),
  toast: { info: vi.fn() },
}));

vi.mock('@/features/help', () => ({ LearnMoreLink: () => null }));

vi.mock('../../persistence/onboardingProgress', () => ({
  useOnboardingSettings: () => ({ onboarding: { tours: {} }, isLoading: false }),
  useOnboardingWriter: () => ({ saveTour }),
}));

const testTour: TourDefinition = {
  id: 'test-tour',
  version: 3,
  category: 'basics',
  minutes: 1,
  steps: [
    { id: 'intro' },
    { id: 'click-me', target: 'clickable', interactive: true, advanceOn: { type: 'click' } },
    { id: 'look', target: 'clickable' },
    { id: 'ghost', target: 'never-renders', optional: true },
    { id: 'end' },
  ],
};

vi.mock('../../registry/registry', () => ({
  useTourAudience: () => ({ can: () => true, isPlatformAdmin: false, isTenantAdmin: false }),
  getTour: (id: string) => (id === 'test-tour' ? testTour : undefined),
  isTourVisible: () => true,
  stepsFor: (t: TourDefinition) => t.steps,
}));

import { TourRunner } from '../TourRunner';
import { TOUR_TIMING, useTourControls } from '../useTourControls';
import { clearActiveTourRun } from '../tourStore';

function Harness() {
  const { start } = useTourControls();
  return (
    <>
      <button type="button" data-onboarding="clickable" onClick={() => undefined}>
        real button
      </button>
      <button type="button" onClick={() => start('test-tour')}>
        start
      </button>
      <TourRunner />
    </>
  );
}

// jsdom has no layout: give anchors a size so they count as visible.
const realRect = HTMLElement.prototype.getBoundingClientRect;
beforeEach(() => {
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
  pathname = '/';
  saveTour.mockClear();
});
afterEach(() => {
  HTMLElement.prototype.getBoundingClientRect = realRect;
  act(() => clearActiveTourRun());
});

const card = () => screen.getByTestId('tour-coach-mark');
const title = () => card().querySelector('h2')?.textContent;

async function startTour() {
  render(<Harness />);
  fireEvent.click(screen.getByText('start'));
  await waitFor(() => expect(title()).toBe('TOURS.TEST_TOUR.STEPS.INTRO.TITLE'));
}

describe('TourRunner', () => {
  it('shows a centered first step, then spotlights an interactive target that stays clickable', async () => {
    await startTour();
    expect(screen.getByTestId('tour-dim')).toBeInTheDocument();

    fireEvent.click(screen.getByText('ACTIONS.NEXT'));
    await waitFor(() => expect(title()).toBe('TOURS.TEST_TOUR.STEPS.CLICK_ME.TITLE'));
    expect(screen.getByTestId('tour-spotlight')).toBeInTheDocument();
    // Interactive: no blocker over the hole, so the real element receives the click.
    expect(screen.queryByTestId('tour-hole-blocker')).toBeNull();
    expect(screen.getByText('ENGINE.YOUR_TURN')).toBeInTheDocument();
  });

  it('advances when the user clicks the real element', async () => {
    await startTour();
    fireEvent.click(screen.getByText('ACTIONS.NEXT'));
    await waitFor(() => expect(title()).toBe('TOURS.TEST_TOUR.STEPS.CLICK_ME.TITLE'));

    fireEvent.click(screen.getByText('real button'));
    await waitFor(() => expect(title()).toBe('TOURS.TEST_TOUR.STEPS.LOOK.TITLE'));
    // A non-interactive step covers its target.
    expect(screen.getByTestId('tour-hole-blocker')).toBeInTheDocument();
  });

  it('skips an optional step whose anchor never renders and finishes as completed', async () => {
    await startTour();
    fireEvent.click(screen.getByText('ACTIONS.NEXT')); // -> click-me
    await waitFor(() => expect(title()).toBe('TOURS.TEST_TOUR.STEPS.CLICK_ME.TITLE'));
    fireEvent.click(screen.getByText('ENGINE.SKIP_STEP')); // -> look
    await waitFor(() => expect(title()).toBe('TOURS.TEST_TOUR.STEPS.LOOK.TITLE'));
    fireEvent.click(screen.getByText('ACTIONS.NEXT')); // -> ghost (skipped) -> end
    await waitFor(() => expect(title()).toBe('TOURS.TEST_TOUR.STEPS.END.TITLE'));

    fireEvent.click(screen.getByText('ACTIONS.DONE'));
    await waitFor(() => expect(screen.queryByTestId('tour-coach-mark')).toBeNull());
    expect(saveTour).toHaveBeenCalledWith('test-tour', {
      status: 'completed',
      version: 3,
      stepId: null,
    });
  });

  it('shows a required step with a missing anchor as a centered card with a note', async () => {
    const original = testTour.steps[2];
    testTour.steps[2] = { id: 'look', target: 'not-here' };
    try {
      await startTour();
      fireEvent.click(screen.getByText('ACTIONS.NEXT'));
      await waitFor(() => expect(title()).toBe('TOURS.TEST_TOUR.STEPS.CLICK_ME.TITLE'));
      fireEvent.click(screen.getByText('ENGINE.SKIP_STEP'));
      await waitFor(() => expect(screen.getByText('ENGINE.NOT_ON_SCREEN')).toBeInTheDocument());
      expect(title()).toBe('TOURS.TEST_TOUR.STEPS.LOOK.TITLE');
    } finally {
      testTour.steps[2] = original;
    }
  });

  it('records a dismissal when the user ends the tour', async () => {
    await startTour();
    fireEvent.click(screen.getByLabelText('ENGINE.END_TOUR'));
    await waitFor(() => expect(screen.queryByTestId('tour-coach-mark')).toBeNull());
    expect(saveTour).toHaveBeenCalledWith('test-tour', {
      status: 'dismissed',
      version: 3,
      stepId: null,
    });
  });

  it('Esc ends the tour', async () => {
    await startTour();
    fireEvent.keyDown(document, { key: 'Escape' });
    await waitFor(() => expect(screen.queryByTestId('tour-coach-mark')).toBeNull());
    expect(saveTour).toHaveBeenCalledWith(
      'test-tour',
      expect.objectContaining({ status: 'dismissed' })
    );
  });

  it("navigates to a step's route, then pauses with a resume point if the user leaves it", async () => {
    const original = testTour.steps[2];
    testTour.steps[2] = { id: 'look', route: '/assets', target: 'clickable' };
    try {
      const view = render(<Harness />);
      fireEvent.click(screen.getByText('start'));
      await waitFor(() => expect(title()).toBe('TOURS.TEST_TOUR.STEPS.INTRO.TITLE'));
      fireEvent.click(screen.getByText('ACTIONS.NEXT'));
      await waitFor(() => expect(title()).toBe('TOURS.TEST_TOUR.STEPS.CLICK_ME.TITLE'));
      fireEvent.click(screen.getByText('ENGINE.SKIP_STEP'));

      // The runner asked the router to go to the step's page…
      await waitFor(() => expect(navigate).toHaveBeenCalledWith({ to: '/assets' }));
      pathname = '/assets';
      view.rerender(<Harness />);
      await waitFor(() => expect(title()).toBe('TOURS.TEST_TOUR.STEPS.LOOK.TITLE'));

      // …and the user then wanders off somewhere else.
      pathname = '/collections/all';
      view.rerender(<Harness />);
      await waitFor(() => expect(screen.queryByTestId('tour-coach-mark')).toBeNull());
      expect(saveTour).toHaveBeenCalledWith('test-tour', {
        status: 'in_progress',
        version: 3,
        stepId: 'look',
      });
    } finally {
      testTour.steps[2] = original;
    }
  });

  it("passes over a 'go to X' step when the user is already on X, in both directions", async () => {
    const original = testTour.steps[1];
    pathname = '/assets';
    testTour.steps[1] = {
      id: 'click-me',
      target: 'clickable',
      interactive: true,
      advanceOn: { type: 'route', pattern: /^\/assets/ },
    };
    try {
      await startTour();
      fireEvent.click(screen.getByText('ACTIONS.NEXT'));
      // Already on /assets: straight to the step after it.
      await waitFor(() => expect(title()).toBe('TOURS.TEST_TOUR.STEPS.LOOK.TITLE'));
      // Back steps past it too, instead of bouncing forward again.
      fireEvent.click(screen.getByText('ACTIONS.BACK'));
      await waitFor(() => expect(title()).toBe('TOURS.TEST_TOUR.STEPS.INTRO.TITLE'));
    } finally {
      testTour.steps[1] = original;
    }
  });

  it("passes over an 'open X' step when X is already open, without skipping two", async () => {
    const original = testTour.steps[1];
    testTour.steps[1] = {
      id: 'click-me',
      target: 'clickable',
      interactive: true,
      advanceOn: { type: 'element', anchor: 'clickable' },
    };
    try {
      await startTour();
      fireEvent.click(screen.getByText('ACTIONS.NEXT'));
      await waitFor(() => expect(title()).toBe('TOURS.TEST_TOUR.STEPS.LOOK.TITLE'));
      // Lands on "look" and stays there (no double advance to "end").
      await new Promise((r) => setTimeout(r, 30));
      expect(title()).toBe('TOURS.TEST_TOUR.STEPS.LOOK.TITLE');
    } finally {
      testTour.steps[1] = original;
    }
  });
});
