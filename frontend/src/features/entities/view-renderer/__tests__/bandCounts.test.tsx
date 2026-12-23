/**
 * A card's count line is dropped only when it would repeat its band's number.
 *
 * Why the band and a card can still disagree is documented in `bandCounts.ts`: a relationship
 * card and its band read one number (`capLinkCount`), an asset card under a chip shows the
 * chip's count. Rows here: which band members echo, and that a diverged number is kept.
 */

import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key}:${Object.values(vars).join(',')}` : key,
  }),
}));

import type { ContextSummary } from '../../api';
import { BandCountContext } from '../bandCounts';
import { bandEchoedCounts } from '../groupCounts';
import type { SectionBand } from '../layout';
import { RelationshipCount } from '../relationships/RelationshipChrome';
import type { ViewSectionDefinition } from '../types';

const summary = {
  entityId: 'e',
  entityType: 'person',
  view: { entityType: 'person', scope: 'tenant', version: 1, rung: 'tenant' },
  counts: {
    relationships: [
      { relationshipType: 'appearsIn', direction: 'outgoing', count: 5 },
      { relationshipType: 'knows', direction: 'outgoing', count: 2 },
    ],
    assets: { total: 0, byType: [] },
  },
  ancestry: [],
  actions: {},
} as unknown as ContextSummary;

const list = (id: string, relationshipType: string): ViewSectionDefinition =>
  ({
    id,
    component: 'relationship-list',
    relationshipProfile: { relationshipType },
  }) as unknown as ViewSectionDefinition;
const help = (id: string) => ({ id, component: 'help-block' }) as unknown as ViewSectionDefinition;
const band = (id: string, sections: ViewSectionDefinition[]): SectionBand => ({
  group: { id, label: id } as SectionBand['group'],
  sections,
});
const never = () => false;

describe('bandEchoedCounts', () => {
  it('echoes the band number for the only counted member of a drawn band', () => {
    const echoed = bandEchoedCounts(
      [band('g', [list('appears', 'appearsIn'), help('h')])],
      summary,
      undefined,
      never
    );
    expect(echoed.get('appears')).toBe(5);
  });

  it('echoes nothing when two cards sum into the band', () => {
    const echoed = bandEchoedCounts(
      [band('g', [list('a', 'appearsIn'), list('b', 'knows')])],
      summary,
      undefined,
      never
    );
    expect(echoed.size).toBe(0);
  });

  it('echoes nothing for a single-section group (no band is drawn)', () => {
    expect(
      bandEchoedCounts([band('g', [list('a', 'appearsIn')])], summary, undefined, never).size
    ).toBe(0);
  });

  it('echoes nothing when the band collapses to one visible member', () => {
    const echoed = bandEchoedCounts(
      [band('g', [list('a', 'appearsIn'), help('h')])],
      summary,
      undefined,
      (id) => id === 'h'
    );
    expect(echoed.size).toBe(0);
  });

  it('echoes the jump bar chip when the band collapsed to one visible member', () => {
    // The tab row still reads "g 5", so "5 items" under the lone card says it twice.
    const echoed = bandEchoedCounts(
      [band('g', [list('a', 'appearsIn'), help('h')])],
      summary,
      undefined,
      (id) => id === 'h',
      true
    );
    expect(echoed.get('a')).toBe(5);
  });

  it('echoes the jump bar chip for a single-section group', () => {
    const echoed = bandEchoedCounts(
      [band('g', [list('a', 'appearsIn')])],
      summary,
      undefined,
      never,
      true
    );
    expect(echoed.get('a')).toBe(5);
  });

  it('lets a sibling that counts zero stand aside for the one that carries the number', () => {
    // `none` has no row in the summary, so it counts zero and adds nothing to the band.
    const echoed = bandEchoedCounts(
      [band('g', [list('a', 'appearsIn'), list('z', 'none')])],
      summary,
      undefined,
      never
    );
    expect(echoed.get('a')).toBe(5);
    expect(echoed.has('z')).toBe(false);
  });

  it('echoes nothing for a band with no visible member, bar or not', () => {
    const echoed = bandEchoedCounts(
      [band('g', [list('a', 'appearsIn')])],
      summary,
      undefined,
      () => true,
      true
    );
    expect(echoed.size).toBe(0);
  });
});

describe('RelationshipCount', () => {
  const draw = (echoed: Map<string, number>, count: number | null) =>
    render(
      <BandCountContext.Provider value={echoed}>
        <RelationshipCount sectionId="appears" count={count} />
      </BandCountContext.Provider>
    );

  it('is drawn outside a band', () => {
    render(<RelationshipCount sectionId="appears" count={5} />);
    expect(screen.getByTestId('relationship-count-appears')).toHaveTextContent(
      'VIEW_RENDERER.RELATIONSHIP_COUNT:5'
    );
  });

  it('is left out when it repeats the band number', () => {
    draw(new Map([['appears', 5]]), 5);
    expect(screen.queryByTestId('relationship-count-appears')).not.toBeInTheDocument();
  });

  it('is kept when the card number has moved from the band number', () => {
    draw(new Map([['appears', 5]]), 4);
    expect(screen.getByTestId('relationship-count-appears')).toBeInTheDocument();
  });

  it('keeps a real zero outside a repeat', () => {
    draw(new Map(), 0);
    expect(screen.getByTestId('relationship-count-appears')).toBeInTheDocument();
  });
});
