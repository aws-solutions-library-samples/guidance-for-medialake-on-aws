/**
 * Tour registry — the definitions are well-formed and the audience rules hold.
 *
 * Load-bearing behaviours:
 *  - every tour and step id is unique and i18n-key-safe (they are persisted and
 *    become translation keys — a dot or a duplicate silently breaks both);
 *  - every step has EN and FR copy, and every tour has a title/description;
 *  - every tour a checklist item points at exists;
 *  - audiences filter tours and steps; progress decides "needs doing" by version;
 *  - section matching picks the most specific tour for a path.
 */

import { describe, expect, it } from 'vitest';
import en from '@/i18n/locales/en/onboarding.json';
import fr from '@/i18n/locales/fr/onboarding.json';
import { toKeySegment as K } from '@/i18n/keySegment';
import type { TourAudienceContext } from '../../engine/types';
import { CHECKLISTS } from '../../checklists/checklists';
import { ALL_TOURS } from '../tours';
import {
  getTour,
  isTourVisible,
  stepsFor,
  toursForPath,
  tourIsDone,
  tourNeedsDoing,
} from '../registry';

const ID = /^[a-z0-9][a-z0-9-]{0,63}$/;

const everyone: TourAudienceContext = {
  can: () => true,
  isPlatformAdmin: true,
  isTenantAdmin: true,
};
const nobody: TourAudienceContext = {
  can: () => false,
  isPlatformAdmin: false,
  isTenantAdmin: false,
};

type TourCopy = {
  TITLE?: string;
  DESC?: string;
  STEPS?: Record<string, { TITLE?: string; BODY?: string }>;
};
const copy = (locale: { TOURS: Record<string, TourCopy> }, tourId: string) =>
  locale.TOURS[K(tourId)];

describe('tour definitions', () => {
  it('have unique, key-safe tour ids', () => {
    const ids = ALL_TOURS.map((t) => t.id);
    expect(new Set(ids).size).toBe(ids.length);
    for (const id of ids) expect(id).toMatch(ID);
  });

  it.each(ALL_TOURS.map((t) => [t.id, t] as const))(
    '%s has unique, key-safe step ids',
    (_id, tour) => {
      const ids = tour.steps.map((s) => s.id);
      expect(new Set(ids).size).toBe(ids.length);
      for (const id of ids) expect(id).toMatch(ID);
      expect(tour.steps.length).toBeGreaterThan(0);
      expect(tour.version).toBeGreaterThanOrEqual(1);
    }
  );

  it.each(ALL_TOURS.map((t) => [t.id, t] as const))(
    '%s has EN and FR copy for every step',
    (_id, tour) => {
      for (const locale of [en, fr] as { TOURS: Record<string, TourCopy> }[]) {
        const c = copy(locale, tour.id);
        expect(c?.TITLE, `${tour.id}.TITLE`).toBeTruthy();
        expect(c?.DESC, `${tour.id}.DESC`).toBeTruthy();
        for (const step of tour.steps) {
          expect(c?.STEPS?.[K(step.id)]?.TITLE, `${tour.id}.${step.id}.TITLE`).toBeTruthy();
          expect(c?.STEPS?.[K(step.id)]?.BODY, `${tour.id}.${step.id}.BODY`).toBeTruthy();
        }
      }
    }
  );

  it('has no orphaned step copy (renamed steps leave nothing behind)', () => {
    const tours = (en as { TOURS: Record<string, TourCopy> }).TOURS;
    for (const [tourKey, c] of Object.entries(tours)) {
      const tour = ALL_TOURS.find((t) => K(t.id) === tourKey);
      expect(tour, `copy for unknown tour ${tourKey}`).toBeDefined();
      for (const stepKey of Object.keys(c.STEPS ?? {})) {
        expect(
          tour?.steps.some((s) => K(s.id) === stepKey),
          `${tourKey}.${stepKey}`
        ).toBe(true);
      }
    }
  });

  it('only interactive-by-click steps without a target would be unreachable — none exist', () => {
    for (const tour of ALL_TOURS) {
      for (const step of tour.steps) {
        if (step.advanceOn?.type === 'click')
          expect(step.target, `${tour.id}.${step.id}`).toBeTruthy();
      }
    }
  });

  it('every tour a checklist item references exists', () => {
    for (const list of CHECKLISTS) {
      for (const item of list.items) {
        if (item.tourId) expect(getTour(item.tourId), `${list.id}.${item.id}`).toBeDefined();
      }
    }
  });

  it('the platform tour shows Release flags right after tenant defaults', () => {
    const steps = getTour('platform')!.steps;
    const at = steps.findIndex((s) => s.id === 'release-flags');
    expect(at).toBeGreaterThan(0);
    expect(steps[at - 1].id).toBe('tenant-config');
    expect(steps[at]).toMatchObject({
      route: '/platform/release-flags',
      target: 'platform-release-flags',
    });
  });

  it('the basics tour is offered to everyone', () => {
    const basics = getTour('basics');
    expect(basics).toBeDefined();
    expect(isTourVisible(basics!, nobody)).toBe(true);
  });
});

describe('audiences', () => {
  it('hides admin-only tours from viewers without the permission', () => {
    const platform = getTour('platform')!;
    expect(isTourVisible(platform, everyone)).toBe(true);
    expect(isTourVisible(platform, nobody)).toBe(false);
  });

  it('drops steps the viewer cannot use, keeping the rest in order', () => {
    const basics = getTour('basics')!;
    const all = stepsFor(basics, everyone).map((s) => s.id);
    const limited = stepsFor(basics, nobody).map((s) => s.id);
    expect(limited).not.toContain('upload');
    expect(limited).not.toContain('go-assets');
    expect(limited[0]).toBe('welcome');
    expect(limited[limited.length - 1]).toBe('done');
    // Order is preserved: `limited` is a subsequence of `all`.
    let i = 0;
    for (const id of all) if (id === limited[i]) i += 1;
    expect(i).toBe(limited.length);
  });
});

describe('progress', () => {
  const basics = {
    id: 'x',
    version: 2,
    category: 'basics' as const,
    minutes: 1,
    steps: [{ id: 'a' }],
  };

  it('needs doing when never started, interrupted, or finished on an older version', () => {
    expect(tourNeedsDoing(basics, undefined)).toBe(true);
    expect(tourNeedsDoing(basics, { status: 'in_progress', version: 2, stepId: 'a' })).toBe(true);
    expect(tourNeedsDoing(basics, { status: 'completed', version: 1 })).toBe(true);
  });

  it('does not need doing when completed or dismissed on the current version', () => {
    expect(tourNeedsDoing(basics, { status: 'completed', version: 2 })).toBe(false);
    expect(tourNeedsDoing(basics, { status: 'dismissed', version: 2 })).toBe(false);
  });

  it('is done only when completed on the current version', () => {
    expect(tourIsDone(basics, { status: 'completed', version: 2 })).toBe(true);
    expect(tourIsDone(basics, { status: 'dismissed', version: 2 })).toBe(false);
    expect(tourIsDone(basics, { status: 'completed', version: 1 })).toBe(false);
  });
});

describe('toursForPath', () => {
  it('finds the area tour for a page and nothing for an unrelated one', () => {
    expect(toursForPath('/assets', everyone).map((t) => t.id)).toContain('assets');
    expect(toursForPath('/login', everyone)).toEqual([]);
  });

  it('puts the most specific section first', () => {
    const canvas = toursForPath('/workflows/canvas/p-1', everyone).map((t) => t.id);
    expect(canvas[0]).toBe('canvas');
  });

  it('does not offer tours the viewer cannot take', () => {
    expect(toursForPath('/platform/tenants', nobody)).toEqual([]);
  });
});
