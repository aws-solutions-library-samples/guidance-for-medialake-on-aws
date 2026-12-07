/**
 * Unit tests for conditionalBranchSimulator.ts
 *
 * Run with:
 *   cd frontend && pnpm test -- src/features/workflow-canvas/__tests__/conditionalBranchSimulator.test.ts
 */

import { describe, it, expect } from 'vitest';
import { simulate } from '../utils/conditionalBranchSimulator';
import type { BranchRule } from '../utils/conditionalBranchOperators';

// Helpers

function branch(id: string, field: string, operator: string, value?: unknown): BranchRule {
  return { id, field, operator, value, value_type: null };
}

// Basic routing

describe('simulate — basic routing', () => {
  it('returns matched=default when branches is empty', () => {
    const result = simulate({ status: 'active' }, []);
    expect(result.matched).toBe('default');
    expect(result.perBranch).toEqual([]);
  });

  it('returns matched="branch_<id>" when first rule matches', () => {
    const branches = [branch('a', 'status', 'eq', 'active')];
    const result = simulate({ status: 'active' }, branches);
    expect(result.matched).toBe('branch_a');
  });

  it('returns matched=default when no rule matches', () => {
    const branches = [branch('a', 'status', 'eq', 'active')];
    const result = simulate({ status: 'archived' }, branches);
    expect(result.matched).toBe('default');
  });

  it('first-match-wins: second branch not matched when first fires', () => {
    const branches = [
      branch('first', 'status', 'eq', 'active'),
      branch('second', 'status', 'eq', 'active'),
    ];
    const result = simulate({ status: 'active' }, branches);
    expect(result.matched).toBe('branch_first');
  });

  it('second branch fires when first does not match', () => {
    const branches = [
      branch('first', 'status', 'eq', 'active'),
      branch('second', 'status', 'eq', 'archived'),
    ];
    const result = simulate({ status: 'archived' }, branches);
    expect(result.matched).toBe('branch_second');
  });
});

// perBranch results

describe('simulate — perBranch', () => {
  it('returns perBranch entry for each branch', () => {
    const branches = [
      branch('a', 'status', 'eq', 'active'),
      branch('b', 'status', 'eq', 'pending'),
    ];
    const result = simulate({ status: 'active' }, branches);
    expect(result.perBranch).toHaveLength(2);
    expect(result.perBranch[0]).toEqual({ id: 'a', matched: true });
    expect(result.perBranch[1]).toEqual({ id: 'b', matched: false });
  });

  it('all perBranch false when nothing matches', () => {
    const branches = [
      branch('a', 'status', 'eq', 'active'),
      branch('b', 'status', 'eq', 'pending'),
    ];
    const result = simulate({ status: 'archived' }, branches);
    expect(result.perBranch.every((b) => !b.matched)).toBe(true);
    expect(result.matched).toBe('default');
  });

  it('perBranch shows second branch matched even though first also matches (shows raw eval)', () => {
    // simulate evaluates all branches for perBranch, but matched is first-winner.
    const branches = [
      branch('a', 'status', 'eq', 'active'),
      branch('b', 'status', 'ne', 'archived'), // also matches "active"
    ];
    const result = simulate({ status: 'active' }, branches);
    expect(result.matched).toBe('branch_a'); // first-match-wins
    expect(result.perBranch[0]).toEqual({ id: 'a', matched: true });
    expect(result.perBranch[1]).toEqual({ id: 'b', matched: true });
  });
});

// Dot-path and exists

describe('simulate — dot-path and exists', () => {
  it('resolves nested dot-path', () => {
    const branches = [branch('e', 'asset.status', 'eq', 'ok')];
    const result = simulate({ asset: { status: 'ok' } }, branches);
    expect(result.matched).toBe('branch_e');
  });

  it('absent dot-path → null → eq no match', () => {
    const branches = [branch('e', 'asset.status', 'eq', 'ok')];
    const result = simulate({ asset: {} }, branches);
    expect(result.matched).toBe('default');
  });

  it('notExists on absent field → matches', () => {
    const branches: BranchRule[] = [
      { id: 'ne', field: 'name', operator: 'notExists', value_type: null },
    ];
    const result = simulate({}, branches);
    expect(result.matched).toBe('branch_ne');
  });
});
