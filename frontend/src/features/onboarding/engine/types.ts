/**
 * Tour engine types.
 *
 * A tour is data: an ordered list of steps, each optionally pointing at a DOM
 * anchor (`data-onboarding="<id>"`) on a route. The runner (TourRunner) walks the
 * steps, navigating between routes, waiting for anchors to render, and — for
 * interactive steps — letting the user click the real UI and advancing when the
 * expected thing happens. Everything user-facing is an i18n key derived from the
 * tour and step ids (see `tourKey`/`stepKey`), so a definition carries no copy.
 */

import type { Action, Subject } from '@/authorization';
import { toKeySegment } from '@/i18n/keySegment';

/** Where a tour sits in the help hub. */
export type TourCategory = 'setup' | 'basics' | 'service';

/** Coach-mark placement relative to the target. */
export type TourPlacement = 'top' | 'bottom' | 'left' | 'right' | 'auto';

/** What the viewer is allowed to see — evaluated when a tour is listed or started. */
export interface TourAudienceContext {
  can: (action: Action, subject: Subject) => boolean;
  /** `manage Platform` — deployment-wide administration. */
  isPlatformAdmin: boolean;
  /** `manage Setting` — administration of the current tenant. */
  isTenantAdmin: boolean;
}

/** When an interactive step moves on by itself. */
export type TourAdvance =
  /** The user clicked the step's target (or something inside it). */
  | { type: 'click' }
  /** The current pathname matches. */
  | { type: 'route'; pattern: RegExp }
  /** Another anchor rendered (a panel opened, a result arrived, …). */
  | { type: 'element'; anchor: string };

export interface TourStep {
  /** Stable id — persisted as progress and used to derive i18n keys. Never reuse. */
  id: string;
  /** Anchor id of the element to spotlight. Omit for a centered card. */
  target?: string;
  /**
   * Route to be on for this step. The runner navigates here when the user is
   * elsewhere (going forward or back). Omit to stay wherever the user is.
   */
  route?: string;
  /** Pathnames that count as "already on the route" (defaults to an exact match). */
  routeMatch?: RegExp;
  placement?: TourPlacement;
  /** Let the user click the spotlighted element (otherwise it is covered). */
  interactive?: boolean;
  /** Advance automatically when this happens (implies `interactive` for clicks). */
  advanceOn?: TourAdvance;
  /**
   * Skip the step silently when its target never renders (permission-gated or
   * feature-flagged UI). Non-optional steps fall back to a centered card that says
   * the element is not on screen, so a tour never stalls.
   */
  optional?: boolean;
  /** Only include this step for viewers who pass. */
  audience?: (ctx: TourAudienceContext) => boolean;
  /** Guide chapter (path under /help) to offer as "Learn more". */
  helpChapter?: string;
  /** Extra i18n interpolation values for this step's copy. */
  values?: Record<string, string | number>;
}

export interface TourDefinition {
  /** Stable, i18n-key-safe id (kebab-case, no dots). */
  id: string;
  /** Content version. Bump when steps change meaningfully to re-offer the tour. */
  version: number;
  category: TourCategory;
  /** Rough length shown in the hub. */
  minutes: number;
  /** Who can take it. Omit for everyone. */
  audience?: (ctx: TourAudienceContext) => boolean;
  /**
   * Pathname prefix this tour explains. Drives the contextual help panel ("tours
   * for this page") and the first-visit prompt.
   */
  section?: RegExp;
  /** Offer this tour (non-blocking prompt) the first time the user visits `section`. */
  offerOnFirstVisit?: boolean;
  /** Guide chapter for the tour as a whole. */
  helpChapter?: string;
  steps: TourStep[];
}

/** Runner lifecycle. */
export type TourRunStatus =
  /** Moving to the step's route. */
  | 'navigating'
  /** Waiting for the step's anchor to render. */
  | 'locating'
  /** Step is on screen. */
  | 'showing'
  /** The anchor never rendered — the card is shown centered with a note. */
  | 'missing';

/** Why a run ended. */
export type TourEndReason = 'completed' | 'dismissed' | 'interrupted';

// i18n key helpers — the single place the key layout lives. Ids are kebab-case
// (they are persisted); keys are SCREAMING_SNAKE_CASE (the repo convention).

export const tourKey = (tourId: string, field: 'TITLE' | 'DESC') =>
  `TOURS.${toKeySegment(tourId)}.${field}`;

export const stepKey = (tourId: string, stepId: string, field: 'TITLE' | 'BODY') =>
  `TOURS.${toKeySegment(tourId)}.STEPS.${toKeySegment(stepId)}.${field}`;
