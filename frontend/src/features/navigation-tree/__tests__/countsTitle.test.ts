import { describe, expect, it, vi } from 'vitest';

vi.mock('@/shared/utils/format', () => ({ formatRelativeTime: () => '2 minutes ago' }));

import { countsTitle } from '../treeCounts';
import type { TreeNodeEntity } from '../tree-store';

const t = (key: string, vars?: Record<string, unknown>) =>
  `${key}${vars ? ':' + Object.values(vars).join(',') : ''}`;

const row = (over: Partial<TreeNodeEntity>) => ({ assetCount: 3, ...over }) as TreeNodeEntity;

describe('countsTitle', () => {
  it('says only the item count when nothing else is known', () => {
    expect(countsTitle(row({}), t)).toBe('COUNTS.ITEMS:3');
  });

  it('adds sub-collections, the subtree total and the time the counts were taken', () => {
    expect(
      countsTitle(
        row({ subCollectionCount: 2, subtreeItemCount: 10, countsAsOf: '2026-12-08T10:00:00Z' }),
        t
      )
    ).toBe(
      'COUNTS.ITEMS:3 · COUNTS.COLLECTIONS:2 · HEADER.IN_SUBTREE:10 (HEADER.AS_OF:2 minutes ago)'
    );
  });

  it('leaves out a subtree total that adds nothing', () => {
    expect(countsTitle(row({ subtreeItemCount: 3 }), t)).toBe('COUNTS.ITEMS:3');
  });
});
