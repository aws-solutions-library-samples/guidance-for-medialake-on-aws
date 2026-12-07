/**
 * Ancestry → crumbs: chain selection, reversal, and the three
 * degraded crumb shapes.
 *
 * Pure, because every claim here is about which of several candidate chains wins and
 * in what order — the kind of comparison a single-shape fixture cannot exercise, so
 * each row builds a DIFFERENT shape rather than reusing one.
 */

import { describe, expect, it } from 'vitest';
import { buildAncestryCrumbs, selectAncestryChain, truncateCrumb } from '../ancestry';
import type { ContextSummary, ContextSummaryAncestry } from '../../api';

function node(entityId: string, title: string | null = entityId, tombstone = false) {
  return { entityId, title, entityTypeId: 'season', tombstone };
}

function chainOf(
  relationshipType: string,
  chain: ContextSummaryAncestry['chain'],
  truncated = false
): ContextSummaryAncestry {
  return { relationshipType, truncated, chain };
}

function summaryWith(ancestry: ContextSummaryAncestry[]): ContextSummary {
  return {
    entityId: 'ent-current',
    entityType: 'episode',
    view: { entityType: 'episode', scope: 'tenant', version: 1, rung: 'tenant' },
    counts: { relationships: [], assets: { total: 0, byType: [] } },
    ancestry,
    actions: {},
  };
}

const crumbLabels = (summary: ContextSummary) =>
  buildAncestryCrumbs(summary, 'Episode 4', 'episode', 'Untitled').map((crumb) => crumb.label);

describe('chain selection between hierarchy types', () => {
  /**
   * The decision correction 5 asks for. `summary.ancestry` is one entry per
   * hierarchy relationship type with NO primacy signal, and the documented rule
   * ("oldest edge wins") governs multiple parents WITHIN a chain, not multiple
   * chains. So: longest wins, because the breadcrumb answers "where am I in the
   * hierarchy" and the deepest trail is the most informative.
   */
  it('picks the LONGEST chain', () => {
    const selected = selectAncestryChain([
      chainOf('partOf', [node('a')]),
      chainOf('inSeason', [node('b'), node('c'), node('d')]),
      chainOf('memberOf', [node('e'), node('f')]),
    ]);
    expect(selected?.relationshipType).toBe('inSeason');
  });

  /** Deterministic, and NOT array order — see `ancestry.ts` for why. */
  it('breaks a length tie lexicographically by relationshipType', () => {
    const selected = selectAncestryChain([
      chainOf('zeta', [node('a'), node('b')]),
      chainOf('alpha', [node('c'), node('d')]),
    ]);
    expect(selected?.relationshipType).toBe('alpha');
  });

  it('gives the same answer whichever order the array arrives in', () => {
    const zeta = chainOf('zeta', [node('a'), node('b')]);
    const alpha = chainOf('alpha', [node('c'), node('d')]);
    expect(selectAncestryChain([zeta, alpha])?.relationshipType).toBe('alpha');
    expect(selectAncestryChain([alpha, zeta])?.relationshipType).toBe('alpha');
  });

  it('ignores empty chains when picking, rather than letting one win on a tie', () => {
    const selected = selectAncestryChain([chainOf('aaa', []), chainOf('zzz', [node('a')])]);
    expect(selected?.relationshipType).toBe('zzz');
  });

  it('returns null for no ancestry and for ancestry whose every chain is empty', () => {
    expect(selectAncestryChain(undefined)).toBeNull();
    expect(selectAncestryChain([])).toBeNull();
    expect(selectAncestryChain([chainOf('partOf', []), chainOf('inSeason', [])])).toBeNull();
  });
});

describe('crumb row', () => {
  /**
   * The contract says the chain is "parents upward, nearest first"; a breadcrumb
   * reads root-first. Getting this backwards produces a plausible-looking trail
   * that is exactly inverted, which is why the assertion is on the ORDER of
   * labels and not on their presence.
   */
  it('reverses the nearest-first chain and puts the current entity last', () => {
    const summary = summaryWith([
      chainOf('inSeason', [node('s1', 'Season 1'), node('sh', 'Edge of Tomorrow')]),
    ]);
    expect(crumbLabels(summary)).toEqual(['Edge of Tomorrow', 'Season 1', 'Episode 4']);
  });

  it('marks only the last crumb current, and never links it', () => {
    const summary = summaryWith([chainOf('inSeason', [node('s1', 'Season 1')])]);
    const crumbs = buildAncestryCrumbs(summary, 'Episode 4', 'episode', 'Untitled');
    expect(crumbs.filter((crumb) => crumb.isCurrent)).toHaveLength(1);
    const last = crumbs[crumbs.length - 1];
    expect(last.isCurrent).toBe(true);
    expect(last.isPlain).toBe(true);
    expect(last.label).toBe('Episode 4');
  });

  /** Missing relation → NO breadcrumb, not a one-crumb trail of itself. */
  it('returns no crumbs at all when there is no ancestry', () => {
    expect(buildAncestryCrumbs(summaryWith([]), 'Episode 4', 'episode', 'Untitled')).toEqual([]);
    expect(buildAncestryCrumbs(undefined, 'Episode 4', 'episode', 'Untitled')).toEqual([]);
  });

  it('prepends a non-interactive ellipsis crumb when the walk was truncated', () => {
    const summary = summaryWith([chainOf('inSeason', [node('s1', 'Season 1')], true)]);
    const crumbs = buildAncestryCrumbs(summary, 'Episode 4', 'episode', 'Untitled');
    expect(crumbs[0].isEllipsis).toBe(true);
    expect(crumbs[0].isPlain).toBe(true);
    expect(crumbs[0].entityId).toBeNull();
    expect(crumbs[0].label).toBe('\u2026');
    // And the real chain still follows it, in order.
    expect(crumbs.map((crumb) => crumb.label)).toEqual(['\u2026', 'Season 1', 'Episode 4']);
  });

  it('substitutes the untitled fallback for a null title, never a blank crumb', () => {
    const summary = summaryWith([chainOf('inSeason', [node('s1', null)])]);
    const crumbs = buildAncestryCrumbs(summary, 'Episode 4', 'episode', 'Untitled');
    expect(crumbs[0].label).toBe('Untitled');
    // Whitespace-only is a blank crumb too.
    const blank = summaryWith([chainOf('inSeason', [node('s2', '   ')])]);
    expect(buildAncestryCrumbs(blank, 'E', 'episode', 'Untitled')[0].label).toBe('Untitled');
  });

  /**
   * The platform tombstone rule: the edge is truth, so the crumb RENDERS — but a
   * live link into a 404 is the one thing it may not be.
   */
  it('renders a tombstoned parent as a plain crumb, never as a link', () => {
    const summary = summaryWith([
      chainOf('inSeason', [node('gone', 'Deleted Season', true), node('sh', 'Edge of Tomorrow')]),
    ]);
    const crumbs = buildAncestryCrumbs(summary, 'Episode 4', 'episode', 'Untitled');
    const tombstoned = crumbs.find((crumb) => crumb.entityId === 'gone');
    expect(tombstoned?.isTombstone).toBe(true);
    expect(tombstoned?.isPlain).toBe(true);
    expect(tombstoned?.label).toBe('Deleted Season');
    // Its live sibling is still a link.
    expect(crumbs.find((crumb) => crumb.entityId === 'sh')?.isPlain).toBe(false);
  });

  it('keys crumbs distinctly even when a cycle repeats an entity id', () => {
    const summary = summaryWith([
      chainOf('partOf', [node('loop', 'Loop'), node('loop', 'Loop')], true),
    ]);
    const keys = buildAncestryCrumbs(summary, 'Here', 'episode', 'Untitled').map((c) => c.key);
    expect(new Set(keys).size).toBe(keys.length);
  });
});

describe('truncateCrumb', () => {
  it('leaves a short label untouched', () => {
    expect(truncateCrumb('Season 1')).toBe('Season 1');
  });

  it('caps a long label with a single ellipsis character', () => {
    const long = 'A'.repeat(40);
    const result = truncateCrumb(long);
    expect(result).toHaveLength(28);
    expect(result.endsWith('\u2026')).toBe(true);
  });
});
