/**
 * TourRunner — walks the active tour.
 *
 * Mounted once in the authenticated shell. For each step it:
 *   1. navigates to the step's route if the user is somewhere else,
 *   2. waits (bounded) for the step's anchor to render, scrolling it into view,
 *   3. spotlights it and shows the coach mark, tracking the target as it moves,
 *   4. for interactive steps, advances when the user does the thing
 *      (clicks the target, reaches a route, or makes another anchor appear).
 *
 * A step whose anchor never renders is skipped when `optional`, otherwise shown
 * centered with a "not on screen" note — the tour never stalls. Leaving the
 * step's route by other means pauses the tour and records where, so it can be
 * resumed from Help.
 */

import { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { useLocation, useNavigate } from '@tanstack/react-router';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { toast } from '@/shared/components/ui/primitives';
import { getTour } from '../registry/registry';
import { useOnboardingWriter } from '../persistence/onboardingProgress';
import { TOUR_TIMING } from './useTourControls';
import { findAnchor, isInViewport, prefersReducedMotion, waitForAnchor } from './dom';
import { TourCoachMark } from './TourCoachMark';
import { TourSpotlight, type SpotlightRect } from './TourSpotlight';
import { getActiveTourRun, useActiveTourRun, useTourRunActions } from './tourStore';
import { stepKey, type TourEndReason, type TourStep } from './types';

function onStepRoute(pathname: string, step: TourStep): boolean {
  if (!step.route) return true;
  return step.routeMatch ? step.routeMatch.test(pathname) : pathname === step.route;
}

function sameRect(a: SpotlightRect | null, b: SpotlightRect | null): boolean {
  if (a === b) return true;
  if (!a || !b) return false;
  return a.top === b.top && a.left === b.left && a.width === b.width && a.height === b.height;
}

export function TourRunner() {
  const run = useActiveTourRun();
  if (!run) return null;
  // Keyed by tour so switching tours resets all per-run refs.
  return <ActiveTour key={run.tourId} />;
}

function ActiveTour() {
  const { t } = useI18n('onboarding');
  const navigate = useNavigate();
  const pathname = useLocation({ select: (l) => l.pathname });
  const run = useActiveTourRun();
  const { goTo, setStatus, clear } = useTourRunActions();
  const { saveTour } = useOnboardingWriter();

  const [target, setTarget] = useState<HTMLElement | null>(null);
  const [rect, setRect] = useState<SpotlightRect | null>(null);

  // Refs read inside async step resolution without re-triggering it.
  const pathnameRef = useRef(pathname);
  useEffect(() => {
    pathnameRef.current = pathname;
  });
  const directionRef = useRef<1 | -1>(1);
  const returnFocusRef = useRef<Element | null>(
    typeof document !== 'undefined' ? document.activeElement : null
  );

  const index = run?.index ?? 0;
  const step = run?.steps[index];
  const total = run?.steps.length ?? 0;
  const tourId = run?.tourId ?? '';
  const status = run?.status;

  // ---- ending ------------------------------------------------------------
  const end = (reason: TourEndReason) => {
    const current = getActiveTourRun();
    if (!current) return;
    const tour = getTour(current.tourId);
    const currentStep = current.steps[current.index];
    saveTour(current.tourId, {
      status:
        reason === 'completed' ? 'completed' : reason === 'dismissed' ? 'dismissed' : 'in_progress',
      version: tour?.version ?? 1,
      stepId: reason === 'interrupted' ? (currentStep?.id ?? null) : null,
    });
    logger.info('[Onboarding] Tour ended', {
      tourId: current.tourId,
      reason,
      step: currentStep?.id,
      index: current.index,
      total: current.steps.length,
    });
    clear();
    const back = returnFocusRef.current;
    if (back instanceof HTMLElement && back.isConnected) back.focus({ preventScroll: true });
    if (reason === 'interrupted') toast.info(t('ENGINE.PAUSED'));
  };

  const next = () => {
    const current = getActiveTourRun();
    if (!current) return;
    directionRef.current = 1;
    if (current.index >= current.steps.length - 1) end('completed');
    else goTo(current.index + 1);
  };

  const back = () => {
    const current = getActiveTourRun();
    if (!current || current.index === 0) return;
    directionRef.current = -1;
    goTo(current.index - 1);
  };

  /** Move past a step that cannot be shown, in the direction of travel. */
  const skipUnavailable = () => {
    const current = getActiveTourRun();
    if (!current) return;
    const nextIndex = current.index + directionRef.current;
    if (nextIndex < 0) goTo(0);
    else if (nextIndex >= current.steps.length) end('completed');
    else goTo(nextIndex);
  };

  // ---- 1+2: route + locate, once per step ---------------------------------
  useEffect(() => {
    if (!step) return;
    const ac = new AbortController();

    void (async () => {
      // An "ask the user to do X" step whose X is already done (they are on the
      // page it asks them to reach, or the panel it asks them to open is open)
      // would wait for an event that never comes. Pass over it in the direction
      // of travel, so Back still steps past it instead of bouncing forward.
      const advance = step.advanceOn;
      if (
        (advance?.type === 'route' && advance.pattern.test(pathnameRef.current)) ||
        (advance?.type === 'element' && findAnchor(advance.anchor))
      ) {
        skipUnavailable();
        return;
      }
      if (!onStepRoute(pathnameRef.current, step) && step.route) {
        setStatus('navigating');
        try {
          await navigate({ to: step.route as '/' });
        } catch (error) {
          logger.warn('[Onboarding] Tour navigation failed', { route: step.route, error });
        }
        if (ac.signal.aborted) return;
      }
      if (!step.target) {
        setStatus('showing');
        return;
      }
      setStatus('locating');
      const el = await waitForAnchor(step.target, {
        signal: ac.signal,
        timeoutMs: step.optional ? TOUR_TIMING.optionalLocateMs : TOUR_TIMING.locateMs,
      });
      if (ac.signal.aborted) return;
      if (!el) {
        logger.info('[Onboarding] Tour anchor not found', {
          tourId,
          step: step.id,
          optional: !!step.optional,
        });
        if (step.optional) skipUnavailable();
        else setStatus('missing');
        return;
      }
      if (!isInViewport(el)) {
        el.scrollIntoView({
          block: 'center',
          behavior: prefersReducedMotion() ? 'auto' : 'smooth',
        });
      }
      setTarget(el);
      setStatus('showing');
    })();

    return () => {
      ac.abort();
      // The next step starts with nothing highlighted.
      setTarget(null);
      setRect(null);
    };
    // Re-run only when the step changes; route/pathname are read through refs.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tourId, index]);

  // ---- 3: track the target's box (it can move: lanes slide, lists load) ----
  useEffect(() => {
    if (!target || !step?.target) return;
    let frame = 0;
    let el: HTMLElement = target;
    const anchorId = step.target;
    const tick = () => {
      if (!el.isConnected) {
        // Re-rendered under us: pick up the replacement if there is one.
        const replacement = findAnchor(anchorId);
        if (!replacement) {
          setRect(null);
          setTarget(null);
          setStatus('missing');
          return;
        }
        el = replacement;
      }
      const r = el.getBoundingClientRect();
      const nextRect = { top: r.top, left: r.left, width: r.width, height: r.height };
      setRect((prev) => (sameRect(prev, nextRect) ? prev : nextRect));
      frame = requestAnimationFrame(tick);
    };
    tick();
    return () => cancelAnimationFrame(frame);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [target]);

  // ---- 4a: advance on click inside the target ----------------------------
  useEffect(() => {
    if (!target || step?.advanceOn?.type !== 'click') return;
    const onClick = (e: MouseEvent) => {
      if (e.target instanceof Node && target.contains(e.target)) {
        // Let the click do its work (open a panel, navigate) before moving on.
        window.setTimeout(next, 0);
      }
    };
    document.addEventListener('click', onClick, true);
    return () => document.removeEventListener('click', onClick, true);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [target, step]);

  // ---- 4b: advance on route; otherwise pause if the user wandered off -----
  useEffect(() => {
    if (!step || status === 'navigating') return;
    if (step.advanceOn?.type === 'route') {
      if (step.advanceOn.pattern.test(pathname)) next();
      return;
    }
    if (step.route && !onStepRoute(pathname, step)) end('interrupted');
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [pathname]);

  // ---- 4c: advance when another anchor appears ---------------------------
  useEffect(() => {
    if (step?.advanceOn?.type !== 'element') return;
    // Already present at step entry: the locate effect passes over the step.
    if (findAnchor(step.advanceOn.anchor)) return;
    const ac = new AbortController();
    void waitForAnchor(step.advanceOn.anchor, {
      signal: ac.signal,
      timeoutMs: 10 * 60 * 1000,
    }).then((el) => {
      if (el && !ac.signal.aborted) next();
    });
    return () => ac.abort();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [tourId, index]);

  // ---- Esc ends the tour --------------------------------------------------
  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key !== 'Escape' || e.defaultPrevented) return;
      // With a dialog open, Esc belongs to the dialog (one Esc must not both close
      // it and end the tour). It ends the tour only from the tour itself or from
      // outside any modal.
      const focused = document.activeElement;
      const inTour = focused instanceof Element && !!focused.closest('[data-testid="tour-layer"]');
      // react-aria dialogs carry role=dialog (no aria-modal); the tour's own card is
      // also role=dialog but sits in the tour layer, which inTour already covers.
      const inModal =
        focused instanceof Element && !!focused.closest('[role="dialog"], [role="alertdialog"]');
      if (inTour || !inModal) end('dismissed');
    };
    document.addEventListener('keydown', onKey);
    return () => document.removeEventListener('keydown', onKey);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  if (!run || !step) return null;
  // Hold the overlay back until the step is resolved, so a navigation does not
  // flash a dim page with a card pointing at the previous screen.
  if (status === 'navigating' || status === 'locating') return null;

  const waitingForUser = !!step.advanceOn;
  const interactive = !!step.interactive || step.advanceOn?.type === 'click';
  const values = { ...step.values, current: index + 1, total };

  return createPortal(
    // `data-react-aria-top-layer` is react-aria's own escape hatch for layers that
    // must stay usable ABOVE an open modal (it is what toasts use). Without it, a
    // tour step pointing into a dialog (the invite form, the connector wizard,
    // search filters) breaks three ways: a click on the card counts as "outside"
    // and CLOSES the dialog — losing what was typed — focus moved to the card is
    // pulled back into the dialog, and the card is aria-hidden from screen readers.
    <div data-react-aria-top-layer="" data-testid="tour-layer">
      <TourSpotlight rect={status === 'missing' ? null : rect} interactive={interactive} />
      <TourCoachMark
        reference={status === 'missing' ? null : target}
        placement={step.placement}
        title={t(stepKey(tourId, step.id, 'TITLE'), values)}
        body={t(stepKey(tourId, step.id, 'BODY'), values)}
        index={index}
        total={total}
        missing={status === 'missing'}
        waitingForUser={waitingForUser}
        helpChapter={step.helpChapter}
        onNext={next}
        onBack={back}
        onClose={() => end('dismissed')}
      />
    </div>,
    document.body
  );
}
