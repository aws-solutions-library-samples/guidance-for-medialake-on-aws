/**
 * Starting and stopping tours, plus the runner's timing knobs.
 *
 * Kept apart from TourRunner.tsx so that component module exports components only.
 */

import { logger } from '@/utils/logger';
import { getTour, isTourVisible, stepsFor, useTourAudience } from '../registry/registry';
import { useOnboardingSettings } from '../persistence/onboardingProgress';
import { useTourRunActions } from './tourStore';

/**
 * How long a step waits for its anchor. Long enough for a lazy page to load and a
 * lane to slide open; short enough that a missing element never feels like a hang.
 * Mutable so tests can shorten it.
 */
export const TOUR_TIMING = { locateMs: 6000, optionalLocateMs: 2500 };

/** Start tours by id, honoring audiences and (optionally) the saved resume point. */
export function useTourControls() {
  const ctx = useTourAudience();
  const { begin, clear } = useTourRunActions();
  const { onboarding } = useOnboardingSettings();

  const start = (tourId: string, opts: { resume?: boolean } = {}): boolean => {
    const tour = getTour(tourId);
    if (!tour || !isTourVisible(tour, ctx)) {
      logger.warn('[Onboarding] Tour not available', { tourId });
      return false;
    }
    const steps = stepsFor(tour, ctx);
    if (steps.length === 0) return false;
    let index = 0;
    const saved = onboarding?.tours?.[tourId];
    if (opts.resume && saved?.status === 'in_progress' && saved.stepId) {
      index = Math.max(
        steps.findIndex((s) => s.id === saved.stepId),
        0
      );
    }
    begin(tourId, steps, index);
    logger.info('[Onboarding] Tour started', { tourId, index });
    return true;
  };

  return { start, stop: clear };
}
