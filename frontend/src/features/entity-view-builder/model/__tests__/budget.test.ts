/**
 * The budget readout's arithmetic.
 *
 * Two numbers with three thresholds between them, and the rows here exist because the
 * two are easy to conflate: 20 is a RECOMMENDATION and 30 is a CEILING the server's
 * publish gate enforces as well. An editor that presents 20 as a refusal, or 30 as a
 * suggestion, is wrong in a way an author only discovers at publish.
 */

import { describe, expect, it } from 'vitest';
import type { ViewSectionDefinition } from '@/features/entities/view-renderer';
import { PAYLOAD_WARNING_BYTES } from '@/features/entities/view-renderer';
import {
  MAX_SECTIONS,
  RECOMMENDED_SECTIONS,
  budgetState,
  budgetTier,
  formatPayload,
  visibleSectionCount,
} from '../budget';

/** `count` cheap static sections, all visible. */
function sections(count: number, overrides: Partial<ViewSectionDefinition> = {}) {
  return Array.from({ length: count }, (_, index) => ({
    id: `s${index}`,
    component: 'help-block',
    ...overrides,
  }));
}

describe('the thresholds', () => {
  it('recommends 20 and blocks at 30', () => {
    expect(RECOMMENDED_SECTIONS).toBe(20);
    expect(MAX_SECTIONS).toBe(30);
  });

  it('agrees with the server gate', () => {
    // `MAX_VISIBLE_SECTIONS` in `backend/src/entities/domain/view_semantics.py`. The
    // editor refuses the ADD at 30; the server refuses a PUBLISH above 30. If these
    // two ever disagree, an author composes a page they cannot publish.
    expect(MAX_SECTIONS).toBe(30);
  });
});

describe('budgetTier', () => {
  it('is ok below the recommendation', () => {
    expect(budgetTier(0)).toBe('ok');
    expect(budgetTier(19)).toBe('ok');
  });

  it('is `at` exactly at the recommendation', () => {
    expect(budgetTier(20)).toBe('at');
  });

  it('is `over` above it — a warning, not a refusal', () => {
    expect(budgetTier(21)).toBe('over');
    expect(budgetTier(29)).toBe('over');
  });

  it('is `blocked` at the ceiling, where the next ADD is refused', () => {
    // ">= 30", not "> 30": at 30 the composition is publishable but full.
    expect(budgetTier(30)).toBe('blocked');
    expect(budgetTier(31)).toBe('blocked');
  });
});

describe('visible-only counting', () => {
  it('counts sections with no visible flag', () => {
    expect(visibleSectionCount(sections(3))).toBe(3);
  });

  it('does NOT count hidden sections', () => {
    // Hidden sections persist in the definition and cost the reader nothing.
    expect(visibleSectionCount([...sections(3), ...sections(2, { visible: false })])).toBe(3);
  });

  it('DOES count rail sections', () => {
    expect(visibleSectionCount(sections(2, { placement: { rail: true } }))).toBe(2);
  });

  it('cannot count the header, which is not a member of sections at all', () => {
    // The mock's own readout said `6 / 20` for a five-section canvas by counting the
    // header. DESIGN calls that a mock artifact; this row is why the code cannot
    // reproduce it — there is no header in the list to count.
    const body = { header: { titleBinding: 'name' }, sections: sections(5) };
    expect(visibleSectionCount(body.sections)).toBe(5);
  });
});

describe('budgetState', () => {
  it('reports the count, the tier and whether another section may be added', () => {
    const state = budgetState(sections(5));
    expect(state.visibleCount).toBe(5);
    expect(state.tier).toBe('ok');
    expect(state.canAdd).toBe(true);
  });

  it('refuses the add at the ceiling', () => {
    expect(budgetState(sections(29)).canAdd).toBe(true);
    expect(budgetState(sections(30)).canAdd).toBe(false);
  });

  it('a hidden section does not consume the ceiling', () => {
    // 30 sections, 5 hidden: 25 visible, so an add is still legal. Hiding is the
    // documented way back under the ceiling, so it has to actually work.
    const mixed = [...sections(25), ...sections(5, { visible: false })];
    expect(budgetState(mixed).canAdd).toBe(true);
    expect(budgetState(mixed).tier).toBe('over');
  });

  it('carries the payload estimate and its own advisory flag', () => {
    const light = budgetState(sections(3));
    expect(light.payloadBytes).toBeGreaterThan(0);
    expect(light.payloadWarning).toBe(false);

    const heavy = budgetState([
      { id: 'm1', component: 'map' },
      { id: 'm2', component: 'map' },
      { id: 'm3', component: 'map' },
      { id: 'm4', component: 'map' },
      { id: 'm5', component: 'map' },
      { id: 'm6', component: 'map' },
      { id: 'm7', component: 'map' },
    ]);
    expect(heavy.payloadBytes).toBeGreaterThan(PAYLOAD_WARNING_BYTES);
    expect(heavy.payloadWarning).toBe(true);
    // Weight never blocks. Nothing refuses a save or a publish for bytes.
    expect(heavy.canAdd).toBe(true);
    expect(heavy.tier).toBe('ok');
  });

  it('the section tier and the payload flag are independent', () => {
    // 30 cheap sections: blocked on count, fine on weight.
    const many = budgetState(sections(30));
    expect(many.tier).toBe('blocked');
    expect(many.payloadWarning).toBe(false);
  });
});

describe('formatPayload', () => {
  it('prints MB at and above 1MB, with one decimal', () => {
    expect(formatPayload(1024 * 1024)).toBe('1.0MB');
    expect(formatPayload(1.5 * 1024 * 1024)).toBe('1.5MB');
  });

  it('prints whole KB below 1MB', () => {
    expect(formatPayload(5 * 1024)).toBe('5KB');
    expect(formatPayload(250 * 1024)).toBe('250KB');
  });

  it('never prints a bare number without a unit', () => {
    for (const bytes of [0, 1, 999, 1024, 10 ** 7]) {
      expect(formatPayload(bytes)).toMatch(/^\d+(\.\d)?(KB|MB)$/);
    }
  });

  it('shows an author near the threshold a comparable unit', () => {
    // The threshold is 1.5MB, so anything close to it must read in MB — "1400KB vs
    // 1.5MB" is a comparison an author should not have to do.
    expect(formatPayload(PAYLOAD_WARNING_BYTES - 1)).toMatch(/MB$/);
  });
});
