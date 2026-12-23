/**
 * Tour registry — every guided tour, and the rules for who sees which.
 *
 * Tours are plain data (see engine/types). This module answers the questions the
 * UI asks: which tours may this viewer take, which ones explain the page they are
 * on, and whether a tour still needs doing given their saved progress.
 */

import { useCanWithTenantSettings } from '@/features/tenants/hooks/useApiKeysEnabled';
import type { OnboardingTourProgress } from '@/features/me/types/me.types';
import type { TourAudienceContext, TourDefinition, TourStep } from '../engine/types';
import { ALL_TOURS } from './tours';

/** Viewer capabilities used for tour/step audiences. */
export function useTourAudience(): TourAudienceContext {
  // Also drops the API keys step while the member's tenant has API keys off.
  const can = useCanWithTenantSettings();
  return {
    can,
    isPlatformAdmin: can('manage', 'Platform'),
    isTenantAdmin: can('manage', 'Setting'),
  };
}

export function getTour(id: string): TourDefinition | undefined {
  return ALL_TOURS.find((t) => t.id === id);
}

export function listTours(): TourDefinition[] {
  return ALL_TOURS;
}

export function isTourVisible(tour: TourDefinition, ctx: TourAudienceContext): boolean {
  return tour.audience ? tour.audience(ctx) : true;
}

/** The tour's steps this viewer should see, in order. */
export function stepsFor(tour: TourDefinition, ctx: TourAudienceContext): TourStep[] {
  return tour.steps.filter((s) => (s.audience ? s.audience(ctx) : true));
}

/** Visible tours whose section covers `pathname`, most specific section first. */
export function toursForPath(pathname: string, ctx: TourAudienceContext): TourDefinition[] {
  return ALL_TOURS.filter((t) => t.section?.test(pathname) && isTourVisible(t, ctx)).sort(
    (a, b) => (b.section?.source.length ?? 0) - (a.section?.source.length ?? 0)
  );
}

/** Whether a tour is still worth offering: never finished, or finished an older version. */
export function tourNeedsDoing(
  tour: TourDefinition,
  progress: OnboardingTourProgress | undefined
): boolean {
  if (!progress) return true;
  if (progress.version < tour.version) return true;
  return progress.status === 'in_progress';
}

/** Completed the current version. */
export function tourIsDone(
  tour: TourDefinition,
  progress: OnboardingTourProgress | undefined
): boolean {
  return progress?.status === 'completed' && progress.version >= tour.version;
}
