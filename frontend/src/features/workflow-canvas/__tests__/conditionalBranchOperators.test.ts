/**
 * Unit tests for conditionalBranchOperators.ts
 *
 * Covers `applyOperator`, `evaluateBranches`, `resolvePath` independently of
 * the conformance fixtures so edge-cases in the TS wrapper (e.g. null-safety,
 * empty branches, dot-path resolution) are exercised directly.
 *
 * Run with:
 *   cd frontend && pnpm test -- src/features/workflow-canvas/__tests__/conditionalBranchOperators.test.ts
 */

import { describe, it, expect } from 'vitest';
import {
  applyOperator,
  evaluateBranches,
  resolvePath,
  type BranchRule,
} from '../utils/conditionalBranchOperators';

// resolvePath

describe('resolvePath', () => {
  it('resolves top-level field', () => {
    expect(resolvePath({ status: 'active' }, 'status')).toBe('active');
  });

  it('resolves nested dot-path', () => {
    expect(resolvePath({ asset: { status: 'ok' } }, 'asset.status')).toBe('ok');
  });

  it('returns null for absent field', () => {
    expect(resolvePath({}, 'status')).toBeNull();
  });

  it('returns null for absent nested segment', () => {
    expect(resolvePath({ asset: {} }, 'asset.status')).toBeNull();
  });

  it('returns null when intermediate is non-object', () => {
    expect(resolvePath({ a: 5 }, 'a.b')).toBeNull();
  });

  it('indexes into arrays with a numeric segment', () => {
    expect(resolvePath({ a: [1, 2] }, 'a.0')).toBe(1);
    expect(resolvePath({ a: [1, 2] }, 'a.1')).toBe(2);
  });

  it('resolves a field inside an array element (e.g. video[0].format)', () => {
    expect(resolvePath({ video: [{ format: 'AVC' }, { format: 'AAC' }] }, 'video.0.format')).toBe(
      'AVC'
    );
  });

  it('supports negative array indices', () => {
    expect(resolvePath({ a: [10, 20, 30] }, 'a.-1')).toBe(30);
  });

  it('returns null for out-of-range or non-numeric array segments', () => {
    expect(resolvePath({ a: [1, 2] }, 'a.5')).toBeNull();
    expect(resolvePath({ a: [1, 2] }, 'a.x')).toBeNull();
  });

  it('returns the value even if it is 0', () => {
    expect(resolvePath({ count: 0 }, 'count')).toBe(0);
  });

  it('returns the value even if it is false', () => {
    expect(resolvePath({ flag: false }, 'flag')).toBe(false);
  });

  it('returns the value even if it is empty string', () => {
    expect(resolvePath({ name: '' }, 'name')).toBe('');
  });
});

// applyOperator — never-throw contract

describe('applyOperator — never-throw contract', () => {
  it('returns false for an unknown operator (no throw)', () => {
    expect(applyOperator('x', 'totally_unknown', 'x', null)).toBe(false);
  });

  it('returns false for gt with non-numeric string field (no throw)', () => {
    expect(applyOperator('not-a-number', 'gt', 50, null)).toBe(false);
  });

  it('returns false for eq with impossible number coercion (no throw)', () => {
    expect(applyOperator('abc', 'eq', 'abc', 'number')).toBe(false);
  });
});

// applyOperator — eq

describe('applyOperator eq', () => {
  it('matches string equality', () => {
    expect(applyOperator('active', 'eq', 'active', null)).toBe(true);
  });

  it('no match string inequality', () => {
    expect(applyOperator('active', 'eq', 'archived', null)).toBe(false);
  });

  it('matches with string coercion', () => {
    expect(applyOperator(42, 'eq', '42', 'string')).toBe(true);
  });

  it('matches with number coercion', () => {
    expect(applyOperator('42.5', 'eq', 42.5, 'number')).toBe(true);
  });

  it('matches with boolean coercion — string "true"', () => {
    expect(applyOperator(true, 'eq', 'true', 'boolean')).toBe(true);
  });

  it('matches with boolean coercion — string "false"', () => {
    expect(applyOperator(false, 'eq', 'false', 'boolean')).toBe(true);
  });
});

// applyOperator — ne

describe('applyOperator ne', () => {
  it('matches when values differ', () => {
    expect(applyOperator('active', 'ne', 'archived', null)).toBe(true);
  });

  it('no match when values are equal', () => {
    expect(applyOperator('active', 'ne', 'active', null)).toBe(false);
  });
});

// applyOperator — numeric comparisons

describe('applyOperator numeric', () => {
  it('gt: matches above threshold', () => {
    expect(applyOperator(75, 'gt', 50, null)).toBe(true);
  });

  it('gt: no match at boundary', () => {
    expect(applyOperator(50, 'gt', 50, null)).toBe(false);
  });

  it('gte: matches at boundary', () => {
    expect(applyOperator(50, 'gte', 50, null)).toBe(true);
  });

  it('lt: matches below threshold', () => {
    expect(applyOperator(10, 'lt', 50, null)).toBe(true);
  });

  it('lte: matches at boundary', () => {
    expect(applyOperator(50, 'lte', 50, null)).toBe(true);
  });

  it('gt: null field → false (no throw)', () => {
    expect(applyOperator(null, 'gt', 50, null)).toBe(false);
  });
});

// applyOperator — exists / notExists

describe('applyOperator exists / notExists', () => {
  it('exists: true for non-null value', () => {
    expect(applyOperator('Alice', 'exists', null, null)).toBe(true);
  });

  it('exists: false for null', () => {
    expect(applyOperator(null, 'exists', null, null)).toBe(false);
  });

  it('exists: true for 0', () => {
    expect(applyOperator(0, 'exists', null, null)).toBe(true);
  });

  it('exists: true for false', () => {
    expect(applyOperator(false, 'exists', null, null)).toBe(true);
  });

  it('exists: true for empty string', () => {
    expect(applyOperator('', 'exists', null, null)).toBe(true);
  });

  it('notExists: true for null', () => {
    expect(applyOperator(null, 'notExists', null, null)).toBe(true);
  });

  it('notExists: false for non-null', () => {
    expect(applyOperator('Alice', 'notExists', null, null)).toBe(false);
  });
});

// applyOperator — contains

describe('applyOperator contains', () => {
  it('string field — match', () => {
    expect(applyOperator('The quick brown fox', 'contains', 'quick', null)).toBe(true);
  });

  it('string field — no match', () => {
    expect(applyOperator('The quick brown fox', 'contains', 'slow', null)).toBe(false);
  });

  it('list field — match', () => {
    expect(applyOperator(['a', 'b', 'c'], 'contains', 'b', null)).toBe(true);
  });

  it('list field — no match', () => {
    expect(applyOperator(['a', 'b'], 'contains', 'z', null)).toBe(false);
  });

  it('numeric field → false (no throw)', () => {
    expect(applyOperator(5, 'contains', '5', null)).toBe(false);
  });

  it('value coerced to string for string field', () => {
    expect(applyOperator('abc123def', 'contains', 123, null)).toBe(true);
  });
});

// applyOperator — startsWith / endsWith

describe('applyOperator startsWith / endsWith', () => {
  it('startsWith: match', () => {
    expect(applyOperator('/api/users', 'startsWith', '/api/', null)).toBe(true);
  });

  it('startsWith: no match', () => {
    expect(applyOperator('/api/users', 'startsWith', '/admin/', null)).toBe(false);
  });

  it('endsWith: match', () => {
    expect(applyOperator('video.mp4', 'endsWith', '.mp4', null)).toBe(true);
  });

  it('endsWith: no match', () => {
    expect(applyOperator('video.mp4', 'endsWith', '.png', null)).toBe(false);
  });

  it('startsWith: coerces number field to string', () => {
    expect(applyOperator(42, 'startsWith', '42', null)).toBe(true);
  });

  it('endsWith: coerces number field to string', () => {
    expect(applyOperator(42, 'endsWith', '2', null)).toBe(true);
  });
});

// applyOperator — in

describe('applyOperator in', () => {
  it('matches when field is in list', () => {
    expect(applyOperator('active', 'in', ['active', 'pending'], null)).toBe(true);
  });

  it('no match when field not in list', () => {
    expect(applyOperator('archived', 'in', ['active', 'pending'], null)).toBe(false);
  });

  it('empty list → false', () => {
    expect(applyOperator('active', 'in', [], null)).toBe(false);
  });

  it('non-list value → false', () => {
    expect(applyOperator('active', 'in', 'active', null)).toBe(false);
  });

  it('number coercion', () => {
    expect(applyOperator(2, 'in', [1, 2, 3], 'number')).toBe(true);
  });
});

// applyOperator — regex

describe('applyOperator regex', () => {
  it('matches valid pattern (partial match)', () => {
    expect(applyOperator('user@example.com', 'regex', String.raw`^[^@]+@[^@]+\.[^@]+$`, null)).toBe(
      true
    );
  });

  it('no match when pattern does not match', () => {
    expect(applyOperator('not-an-email', 'regex', String.raw`^[^@]+@[^@]+\.[^@]+$`, null)).toBe(
      false
    );
  });

  it('invalid pattern → false (no throw)', () => {
    expect(applyOperator('anything', 'regex', '[invalid(', null)).toBe(false);
  });

  it('coerces field to string', () => {
    expect(applyOperator(12345, 'regex', String.raw`^\d+$`, null)).toBe(true);
  });

  it('partial match (search not fullmatch)', () => {
    expect(applyOperator('hello world', 'regex', 'world', null)).toBe(true);
  });

  it('exactly 10000 chars → still evaluated, matches', () => {
    expect(applyOperator('a'.repeat(10_000), 'regex', 'a+', null)).toBe(true);
  });

  it('10001 chars → short-circuit, no match', () => {
    expect(applyOperator('a'.repeat(10_001), 'regex', 'a+', null)).toBe(false);
  });
});

// evaluateBranches

describe('evaluateBranches', () => {
  const branch = (id: string, field: string, operator: string, value: unknown): BranchRule => ({
    id,
    field,
    operator,
    value,
    value_type: null,
  });

  it('returns "branch_<id>" for first match', () => {
    const branches = [branch('a', 'status', 'eq', 'active')];
    expect(evaluateBranches({ status: 'active' }, branches)).toBe('branch_a');
  });

  it('returns "default" when no branch matches', () => {
    const branches = [branch('a', 'status', 'eq', 'active')];
    expect(evaluateBranches({ status: 'archived' }, branches)).toBe('default');
  });

  it('first-match-wins — second branch skipped when first matches', () => {
    const branches = [
      branch('first', 'status', 'eq', 'active'),
      branch('second', 'status', 'eq', 'active'),
    ];
    expect(evaluateBranches({ status: 'active' }, branches)).toBe('branch_first');
  });

  it('second branch fires when first does not match', () => {
    const branches = [
      branch('first', 'status', 'eq', 'active'),
      branch('second', 'status', 'eq', 'archived'),
    ];
    expect(evaluateBranches({ status: 'archived' }, branches)).toBe('branch_second');
  });

  it('returns "default" for empty branches array', () => {
    expect(evaluateBranches({ status: 'active' }, [])).toBe('default');
  });

  it('dot-path resolution in evaluateBranches', () => {
    const branches = [branch('e', 'asset.status', 'eq', 'ok')];
    expect(evaluateBranches({ asset: { status: 'ok' } }, branches)).toBe('branch_e');
  });

  it('absent dot-path resolves to null → no match for eq', () => {
    const branches = [branch('e', 'asset.status', 'eq', 'ok')];
    expect(evaluateBranches({ asset: {} }, branches)).toBe('default');
  });

  it('evaluates exists on absent field → notExists matches', () => {
    const branches = [{ id: 'ne', field: 'name', operator: 'notExists', value_type: null }];
    expect(evaluateBranches({}, branches)).toBe('branch_ne');
  });
});
