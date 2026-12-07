import { describe, expect, it } from 'vitest';
import type { ActivityItem } from '../../api/lifecycle';
import {
  diffSourceOf,
  formatDiffValue,
  humanizeNamespace,
  isPurgeSoon,
  latestAuthorshipByNamespace,
  mergePendingRows,
  pendingMatchesFilters,
  sortByPurge,
} from '../activityModel';

const NOW = Date.parse('2026-11-17T12:00:00Z');
const iso = (offsetMs: number) => new Date(NOW + offsetMs).toISOString();

function row(over: Partial<ActivityItem> = {}): ActivityItem {
  return {
    activityId: 'a#e1',
    operationId: 'a',
    entityId: 'e1',
    kind: 'entity.updated',
    role: 'primary',
    occurredAt: iso(0),
    actor: { type: 'user', id: 'u-me' },
    ...over,
  };
}
const pendingRow = (over: Partial<ActivityItem> = {}) =>
  row({ activityId: 'pending:1:1', pending: true, ...over });

describe('mergePendingRows', () => {
  it('puts pending rows on top, newest first', () => {
    const merged = mergePendingRows(
      [row({ activityId: 'old#e1', occurredAt: iso(-60_000) })],
      [
        pendingRow({ activityId: 'pending:1:1', occurredAt: iso(-5000) }),
        pendingRow({ activityId: 'pending:2:2', occurredAt: iso(-1000) }),
      ],
      {},
      NOW
    );
    expect(merged.map((r) => r.activityId)).toEqual(['pending:2:2', 'pending:1:1', 'old#e1']);
  });

  it('drops a pending row once the indexed feed has the same activityId', () => {
    const auth = pendingRow({ activityId: 'real#e1' });
    expect(mergePendingRows([row({ activityId: 'real#e1' })], [auth], {}, NOW)).toHaveLength(1);
  });

  it('drops a synthesized row when an indexed row of the same kind, namespace and actor arrives', () => {
    const indexed = [row({ activityId: 'real#e1', occurredAt: iso(500) })];
    expect(mergePendingRows(indexed, [pendingRow()], {}, NOW)).toEqual(indexed);
  });

  it('keeps a synthesized row when the indexed row is a different kind, namespace or actor', () => {
    const p = pendingRow({ kind: 'metadata.written', namespace: 'a' });
    for (const other of [
      row({ activityId: 'x#e1', kind: 'entity.updated' }),
      row({ activityId: 'x#e1', kind: 'metadata.written', namespace: 'b' }),
      row({
        activityId: 'x#e1',
        kind: 'metadata.written',
        namespace: 'a',
        actor: { type: 'user', id: 'u-x' },
      }),
    ]) {
      expect(mergePendingRows([other], [p], {}, NOW)).toHaveLength(2);
    }
  });

  it('does not match an indexed row written long before the pending one', () => {
    const indexed = [row({ activityId: 'old#e1', occurredAt: iso(-10 * 60_000) })];
    expect(mergePendingRows(indexed, [pendingRow()], {}, NOW)).toHaveLength(2);
  });

  it('expires pending rows the projection never reports', () => {
    const stale = pendingRow({ occurredAt: iso(-6 * 60_000) });
    expect(mergePendingRows([], [stale], {}, NOW)).toEqual([]);
  });

  it('drops rows with an unreadable time', () => {
    expect(mergePendingRows([], [pendingRow({ occurredAt: 'nope' })], {}, NOW)).toEqual([]);
  });
});

describe('pendingMatchesFilters', () => {
  it('honours kind, actor type and window; never matches a run or batch filter', () => {
    const p = pendingRow({ kind: 'relationship.added' });
    expect(pendingMatchesFilters(p, {})).toBe(true);
    expect(pendingMatchesFilters(p, { kind: ['relationship.added'] })).toBe(true);
    expect(pendingMatchesFilters(p, { kind: ['face.attached'] })).toBe(false);
    expect(pendingMatchesFilters(p, { actorType: 'pipeline' })).toBe(false);
    expect(pendingMatchesFilters(p, { runId: 'r' })).toBe(false);
    expect(pendingMatchesFilters(p, { batchId: 'b' })).toBe(false);
    expect(pendingMatchesFilters(p, { from: iso(1000) })).toBe(false);
    expect(pendingMatchesFilters(p, { to: iso(-1000) })).toBe(false);
  });
});

describe('isPurgeSoon', () => {
  const now = new Date(NOW);
  it('is true under three days even when the display rounds up to three', () => {
    expect(isPurgeSoon(iso(2.1 * 86_400_000), now)).toBe(true);
  });
  it('is false at three days or more, and for missing or bad dates', () => {
    expect(isPurgeSoon(iso(3 * 86_400_000), now)).toBe(false);
    expect(isPurgeSoon(iso(10 * 86_400_000), now)).toBe(false);
    expect(isPurgeSoon(undefined, now)).toBe(false);
    expect(isPurgeSoon('garbage', now)).toBe(false);
  });
  it('is true for an overdue entry', () => {
    expect(isPurgeSoon(iso(-1000), now)).toBe(true);
  });
});

describe('sortByPurge', () => {
  const e = (id: string, purgeAt?: string) => ({ id, purgeAt }) as never;
  it('orders soonest first, undated last, stable for ties', () => {
    const out = sortByPurge([e('c'), e('a', iso(2000)), e('b', iso(1000)), e('d', iso(1000))]);
    expect(out.map((x: { id: string }) => x.id)).toEqual(['b', 'd', 'a', 'c']);
  });
  it('does not mutate its input', () => {
    const input = [e('a', iso(2000)), e('b', iso(1000))];
    sortByPurge(input);
    expect((input[0] as { id: string }).id).toBe('a');
  });
});

describe('latestAuthorshipByNamespace', () => {
  it('keeps the first (newest) row per namespace, sorted by namespace, skipping rows with none', () => {
    const rows = [
      row({ activityId: '1', namespace: 'b', toVersion: 3 }),
      row({ activityId: '2' }),
      row({ activityId: '3', namespace: 'a', toVersion: 1 }),
      row({ activityId: '4', namespace: 'b', toVersion: 2 }),
    ];
    expect(latestAuthorshipByNamespace(rows).map((r) => [r.namespace, r.toVersion])).toEqual([
      ['a', 1],
      ['b', 3],
    ]);
  });
});

describe('diffSourceOf', () => {
  it('core for versioned updates, metadata for namespace writes, otherwise none', () => {
    expect(diffSourceOf(row({ fromVersion: 1, toVersion: 2 }))).toBe('core');
    expect(
      diffSourceOf(row({ kind: 'metadata.written', namespace: 'n', fromVersion: 1, toVersion: 2 }))
    ).toBe('metadata');
    expect(diffSourceOf(row({ fromVersion: 2, toVersion: 2 }))).toBeNull();
    expect(diffSourceOf(row({ fromVersion: 1 }))).toBeNull();
    expect(
      diffSourceOf(row({ kind: 'metadata.written', fromVersion: 1, toVersion: 2 }))
    ).toBeNull();
    expect(diffSourceOf(row({ kind: 'relationship.added' }))).toBeNull();
    expect(diffSourceOf(pendingRow({ fromVersion: 1, toVersion: 2 }))).toBeNull();
  });
});

describe('formatDiffValue', () => {
  it('shows strings as-is, objects as JSON, nothing for undefined', () => {
    expect(formatDiffValue('x')).toBe('x');
    expect(formatDiffValue({ a: [1] })).toBe('{"a":[1]}');
    expect(formatDiffValue(null)).toBe('null');
    expect(formatDiffValue(undefined)).toBe('');
  });

  it('names schema bindings instead of serializing them', () => {
    const label = (ns: string) => (ns === 'sch-system-entity-location' ? 'Location' : ns);
    expect(formatDiffValue([{ schemaId: 'sch-system-entity-location', major: 1 }], label)).toBe(
      'Location (v1)'
    );
    expect(formatDiffValue([{ schemaId: 'sch-system-entity-person', major: 2 }])).toBe(
      'Person (v2)'
    );
    expect(formatDiffValue(['a', 'b'])).toBe('a, b');
  });
});

describe('humanizeNamespace', () => {
  it.each([
    ['sch-system-entity-location', 'Location'],
    ['editorial.interviews', 'Interviews'],
    ['speech.speaker-turns', 'Speaker turns'],
    ['entity.interview', 'Interview'],
    ['blk-8b865c83-da32-4b4b-b457-a3933ef86f73', ''],
  ])('%s → %s', (ns, label) => {
    expect(humanizeNamespace(ns)).toBe(label);
  });
});
