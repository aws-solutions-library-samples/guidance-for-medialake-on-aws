/**
 * Suggestion composition and ranking.
 *
 * Pure, so the rules are asserted directly rather than inferred from a rendered popup.
 * The properties that matter:
 *
 * - **A leading `/` shows commands and nothing else.** Mixing history underneath would put
 *   "run a search" and "invoke an action" in one undifferentiated list at the moment the user
 *   has been most explicit about which they want.
 * - **Completions are prefix, not substring.** A mid-string match does not finish what is
 *   being typed; it replaces it.
 * - **Recency then frequency**, because a search run an hour ago beats one run five times
 *   last month.
 * - **The zero-state has a frequency threshold**, so one typo does not become a fixture of it.
 */

import { describe, expect, it } from 'vitest';
import {
  facetFieldRows,
  SECTION_LIMIT,
  TOTAL_LIMIT,
  aggregateHistory,
  buildSuggestions,
  commandRows,
  completionRows,
  flattenSections,
  recentRows,
  type HistoryLike,
} from '../suggestions';
import type { SearchInlineCommand } from '../types';

const NOW = Date.parse('2026-08-29T12:00:00Z');
const hoursAgo = (h: number) => new Date(NOW - h * 3_600_000).toISOString();
const daysAgo = (d: number) => new Date(NOW - d * 86_400_000).toISOString();

function entry(
  query: string,
  executedAt: string,
  historyId = `h-${query}-${executedAt}`
): HistoryLike {
  return { historyId, query, executedAt };
}

const COMMANDS: SearchInlineCommand[] = [
  {
    commandId: 'rights',
    label: 'Rights',
    fieldIds: ['fld-rights'],
    description: 'Filter by rights',
  },
  { commandId: 'codec', label: 'Codec', fieldIds: ['fld-codec'] },
] as SearchInlineCommand[];

describe('aggregateHistory', () => {
  it('collapses the same query case-insensitively, keeping the newest spelling and id', () => {
    const out = aggregateHistory([
      entry('Sunset', hoursAgo(1), 'newest'),
      entry('sunset', daysAgo(2), 'older'),
    ]);
    expect(out).toHaveLength(1);
    expect(out[0]).toMatchObject({ query: 'Sunset', historyId: 'newest', occurrences: 2 });
  });

  it('orders by recency, then by frequency', () => {
    const out = aggregateHistory([
      entry('recent-once', hoursAgo(1)),
      entry('old-twice', daysAgo(10), 'a'),
      entry('old-twice', daysAgo(11), 'b'),
    ]);
    expect(out.map((q) => q.query)).toEqual(['recent-once', 'old-twice']);
  });

  it('drops blank queries rather than offering an empty row', () => {
    expect(aggregateHistory([entry('   ', hoursAgo(1))])).toEqual([]);
  });

  it('sorts an unparseable timestamp oldest instead of poisoning the comparison', () => {
    const out = aggregateHistory([entry('bad', 'not-a-date'), entry('good', hoursAgo(5))]);
    expect(out.map((q) => q.query)).toEqual(['good', 'bad']);
  });
});

describe('recentRows — the zero state', () => {
  it('shows a recent one-off', () => {
    expect(recentRows([entry('sunset', hoursAgo(2))], { now: NOW })).toHaveLength(1);
  });

  it('hides an OLD one-off, so a single typo does not become a fixture', () => {
    expect(recentRows([entry('sunste', daysAgo(30))], { now: NOW })).toEqual([]);
  });

  it('shows an old query that was run more than once', () => {
    const rows = recentRows(
      [entry('quarterly reel', daysAgo(30), 'a'), entry('quarterly reel', daysAgo(31), 'b')],
      { now: NOW }
    );
    expect(rows.map((r) => r.label)).toEqual(['quarterly reel']);
  });

  it('caps at the section limit', () => {
    const many = Array.from({ length: 12 }, (_, i) => entry(`q${i}`, hoursAgo(i + 1)));
    expect(recentRows(many, { now: NOW })).toHaveLength(SECTION_LIMIT);
  });

  it('carries the historyId so the row can be deleted', () => {
    const rows = recentRows([entry('sunset', hoursAgo(1), 'hist-1')], { now: NOW });
    expect(rows[0]).toMatchObject({ kind: 'recent', historyId: 'hist-1' });
  });
});

describe('completionRows', () => {
  const history = [
    entry('sunset over water', hoursAgo(1)),
    entry('sunset reel', hoursAgo(2)),
    entry('winter sunset', hoursAgo(3)),
    entry('concert', hoursAgo(4)),
  ];

  it('matches on prefix', () => {
    expect(completionRows(history, 'sun').map((r) => r.label)).toEqual([
      'sunset over water',
      'sunset reel',
    ]);
  });

  it('does NOT match mid-string — a completion must finish what is being typed', () => {
    expect(completionRows(history, 'sunset').map((r) => r.label)).not.toContain('winter sunset');
  });

  it('is case-insensitive', () => {
    expect(completionRows(history, 'SUN')).toHaveLength(2);
  });

  it('drops an exact match, which completes nothing', () => {
    expect(completionRows([entry('sunset', hoursAgo(1))], 'sunset')).toEqual([]);
  });

  it('returns nothing for an empty prefix', () => {
    expect(completionRows(history, '   ')).toEqual([]);
  });

  it('keeps recency order', () => {
    expect(completionRows(history, 's')[0].label).toBe('sunset over water');
  });
});

describe('commandRows', () => {
  it('lists every command for a bare slash', () => {
    expect(commandRows(COMMANDS, '/')).toHaveLength(2);
  });

  it('filters by token', () => {
    expect(commandRows(COMMANDS, '/rig').map((r) => r.label)).toEqual(['Rights']);
  });

  it('is empty without a leading slash', () => {
    expect(commandRows(COMMANDS, 'rights')).toEqual([]);
  });

  it('carries the command so the row can be invoked', () => {
    expect(commandRows(COMMANDS, '/rig')[0].command?.commandId).toBe('rights');
  });

  it('is empty when the profile declares none', () => {
    expect(commandRows(undefined, '/')).toEqual([]);
    expect(commandRows([], '/')).toEqual([]);
  });
});

describe('buildSuggestions', () => {
  const history = [
    entry('sunset reel', hoursAgo(1)),
    entry('concert', hoursAgo(2)),
    entry('winter', hoursAgo(3)),
  ];

  it('shows recent searches on an empty input', () => {
    const sections = buildSuggestions({ query: '', history, commands: COMMANDS, now: NOW });
    expect(sections.map((s) => s.kind)).toEqual(['recent']);
  });

  it('hands off to completions once typing starts', () => {
    const sections = buildSuggestions({ query: 'sun', history, commands: COMMANDS, now: NOW });
    expect(sections.map((s) => s.kind)).toEqual(['completion']);
    expect(sections[0].rows[0].label).toBe('sunset reel');
  });

  it('shows ONLY commands for a leading slash', () => {
    // The rule that keeps "run a search" and "invoke an action" from sharing a flat list.
    const sections = buildSuggestions({ query: '/', history, commands: COMMANDS, now: NOW });
    expect(sections.map((s) => s.kind)).toEqual(['command']);
  });

  it('returns nothing when a prefix matches no history', () => {
    expect(buildSuggestions({ query: 'zzz', history, now: NOW })).toEqual([]);
  });

  it('returns nothing when there is no history at all', () => {
    expect(buildSuggestions({ query: '', history: [], now: NOW })).toEqual([]);
  });

  it('never exceeds the total cap', () => {
    const many = Array.from({ length: 40 }, (_, i) => entry(`q${i}`, hoursAgo(i + 1)));
    const rows = flattenSections(buildSuggestions({ query: '', history: many, now: NOW }));
    expect(rows.length).toBeLessThanOrEqual(TOTAL_LIMIT);
  });

  it('ignores a mid-string slash, which is an ordinary character', () => {
    // `AC/DC`, `24/7` — the command parser is anchored to the start for this reason.
    const sections = buildSuggestions({
      query: 'AC/DC',
      history: [entry('AC/DC live', hoursAgo(1))],
      commands: COMMANDS,
      now: NOW,
    });
    expect(sections.map((s) => s.kind)).toEqual(['completion']);
  });
});

describe('flattenSections', () => {
  it('produces the single index space arrow keys move through', () => {
    const sections = buildSuggestions({
      query: '/',
      history: [],
      commands: COMMANDS,
      now: NOW,
    });
    const rows = flattenSections(sections);
    expect(rows.map((r) => r.kind)).toEqual(['command', 'command']);
    expect(new Set(rows.map((r) => r.id)).size).toBe(rows.length);
  });
});

describe('a newly added facet is reachable from @', () => {
  const facets = Array.from({ length: 30 }, (_, i) => ({ fieldId: `fld-${i}` }));
  const label = (fieldId: string) => (fieldId === 'fld-29' ? 'Slug' : fieldId);

  it('lists every facet in the field-first menu, including the last one added', () => {
    const rows = facetFieldRows(facets, '', { fieldLabel: label, limit: Number.POSITIVE_INFINITY });
    const sections = buildSuggestions({
      query: '@',
      history: [],
      valueSections: [{ kind: 'facetField', rows }],
    });
    const all = sections.flatMap((s) => s.rows);
    expect(all).toHaveLength(30);
    expect(all[all.length - 1]?.label).toBe('Slug');
  });

  it('finds a facet by its label, not only its id', () => {
    expect(facetFieldRows(facets, 'slug', { fieldLabel: label }).map((r) => r.fieldId)).toEqual([
      'fld-29',
    ]);
  });

  it('never lets value rows push a field-name match out of the menu', () => {
    const values = {
      kind: 'value' as const,
      rows: Array.from({ length: 12 }, (_, i) => ({
        kind: 'value' as const,
        id: `v${i}`,
        label: `slug-${i}`,
      })),
    };
    const fields = {
      kind: 'facetField' as const,
      rows: facetFieldRows(facets, 'slug', { fieldLabel: label }),
    };
    const sections = buildSuggestions({
      query: '@slug',
      history: [],
      valueSections: [values, fields] as never,
    });
    expect(sections[sections.length - 1]?.kind).toBe('facetField');
    expect(sections[sections.length - 1]?.rows[0]?.label).toBe('Slug');
  });
});
