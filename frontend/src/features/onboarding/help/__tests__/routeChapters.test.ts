/**
 * Every chapter the help panel points at exists in the bundled guide — a typo
 * here would be a dead "About this page" link that no gate catches.
 */

import { describe, expect, it } from 'vitest';
import { GUIDE_PAGES } from '@/features/help';
import { ALL_TOURS } from '../../registry/tours';
import { ROUTE_CHAPTERS, GENERAL_CHAPTERS, chaptersForPath } from '../routeChapters';

const pages = new Set(GUIDE_PAGES.map((p) => p.path));

describe('route chapters', () => {
  it('only names chapters that exist', () => {
    for (const { chapters } of ROUTE_CHAPTERS)
      for (const c of chapters) expect(pages, c).toContain(c);
    for (const c of GENERAL_CHAPTERS) expect(pages, c).toContain(c);
  });

  it('every tour and tour step help chapter exists', () => {
    for (const tour of ALL_TOURS) {
      if (tour.helpChapter) expect(pages, `${tour.id}`).toContain(tour.helpChapter);
      for (const step of tour.steps) {
        if (step.helpChapter) expect(pages, `${tour.id}.${step.id}`).toContain(step.helpChapter);
      }
    }
  });

  it('puts the page-specific chapter first and the general ones after, without duplicates', () => {
    expect(chaptersForPath('/workflows/canvas/p-1')[0]).toBe('04-canvas');
    expect(chaptersForPath('/settings/users')[0]).toBe('21-users-teams-permissions');
    const home = chaptersForPath('/');
    expect(home[0]).toBe('11-getting-started');
    expect(new Set(home).size).toBe(home.length);
  });

  it('falls back to the general chapters for an unmapped page', () => {
    expect(chaptersForPath('/somewhere-new')).toEqual(GENERAL_CHAPTERS);
  });
});
