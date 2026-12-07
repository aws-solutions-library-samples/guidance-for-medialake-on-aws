/**
 * Unit tests for conditionalBranchShadow.ts — shadow / order-warning analysis.
 *
 * Run with:
 *   cd frontend && pnpm test -- src/features/workflow-canvas/__tests__/conditionalBranchShadow.test.ts
 */

import { describe, it, expect } from 'vitest';
import { detectShadows } from '../utils/conditionalBranchShadow';
import type { BranchRule } from '../utils/conditionalBranchOperators';

// Helpers

function rule(id: string, field: string, operator: string, value?: unknown): BranchRule {
  return { id, field, operator, value, value_type: null };
}

// No shadows

describe('detectShadows — no warnings', () => {
  it('empty branches → no warnings', () => {
    expect(detectShadows([])).toEqual([]);
  });

  it('single branch → no warnings', () => {
    expect(detectShadows([rule('a', 'status', 'eq', 'active')])).toEqual([]);
  });

  it('two different fields → no warning (cross-field not detected)', () => {
    const branches = [rule('a', 'status', 'exists'), rule('b', 'type', 'eq', 'video')];
    expect(detectShadows(branches)).toEqual([]);
  });

  it('eq(x) followed by eq(y) on same field (different values) → no warning', () => {
    const branches = [rule('a', 'status', 'eq', 'active'), rule('b', 'status', 'eq', 'archived')];
    expect(detectShadows(branches)).toEqual([]);
  });

  it('startsWith(p) before eq(v) where v does NOT start with p → no warning', () => {
    const branches = [
      rule('a', 'mime', 'startsWith', 'video/'),
      rule('b', 'mime', 'eq', 'image/png'),
    ];
    expect(detectShadows(branches)).toEqual([]);
  });

  it('endsWith(s) before eq(v) where v does NOT end with s → no warning', () => {
    const branches = [rule('a', 'file', 'endsWith', '.mp4'), rule('b', 'file', 'eq', 'photo.jpg')];
    expect(detectShadows(branches)).toEqual([]);
  });

  it('contains(sub) before eq(v) where v does NOT contain sub → no warning', () => {
    const branches = [
      rule('a', 'title', 'contains', 'urgent'),
      rule('b', 'title', 'eq', 'breaking news'),
    ];
    expect(detectShadows(branches)).toEqual([]);
  });

  it('gt before eq on same field → no warning (conservative — range shadowing not detected)', () => {
    const branches = [rule('a', 'score', 'gt', 5), rule('b', 'score', 'eq', 10)];
    expect(detectShadows(branches)).toEqual([]);
  });

  it('ne before anything → no warning (ne does not cover all payloads)', () => {
    const branches = [rule('a', 'status', 'ne', 'inactive'), rule('b', 'status', 'eq', 'active')];
    expect(detectShadows(branches)).toEqual([]);
  });
});

// exists shadows everything on same field

describe('detectShadows — exists shadows', () => {
  it('exists before eq on same field → warning', () => {
    const branches = [rule('a', 'status', 'exists'), rule('b', 'status', 'eq', 'active')];
    const warnings = detectShadows(branches);
    expect(warnings).toHaveLength(1);
    expect(warnings[0].earlierIndex).toBe(0);
    expect(warnings[0].laterIndex).toBe(1);
    expect(warnings[0].reason).toContain('exists');
  });

  it('exists before startsWith on same field → warning', () => {
    const branches = [rule('a', 'mime', 'exists'), rule('b', 'mime', 'startsWith', 'video/')];
    const warnings = detectShadows(branches);
    expect(warnings).toHaveLength(1);
    expect(warnings[0].laterIndex).toBe(1);
  });

  it('exists before two later rules on same field → two warnings', () => {
    const branches = [
      rule('a', 'status', 'exists'),
      rule('b', 'status', 'eq', 'active'),
      rule('c', 'status', 'startsWith', 'act'),
    ];
    const warnings = detectShadows(branches);
    expect(warnings).toHaveLength(2);
    expect(warnings[0]).toMatchObject({ earlierIndex: 0, laterIndex: 1 });
    expect(warnings[1]).toMatchObject({ earlierIndex: 0, laterIndex: 2 });
  });
});

// notExists shadows everything on same field

describe('detectShadows — notExists shadows', () => {
  it('notExists before eq on same field → warning', () => {
    const branches = [rule('a', 'status', 'notExists'), rule('b', 'status', 'eq', 'active')];
    const warnings = detectShadows(branches);
    expect(warnings).toHaveLength(1);
    expect(warnings[0].reason).toContain('notExists');
  });
});

// Duplicate eq

describe('detectShadows — duplicate eq', () => {
  it('eq(x) followed by eq(x) same field → warning', () => {
    const branches = [rule('a', 'status', 'eq', 'active'), rule('b', 'status', 'eq', 'active')];
    const warnings = detectShadows(branches);
    expect(warnings).toHaveLength(1);
    expect(warnings[0]).toMatchObject({ earlierIndex: 0, laterIndex: 1 });
    expect(warnings[0].reason).toContain('Duplicate');
  });
});

// startsWith shadows

describe('detectShadows — startsWith shadows', () => {
  it('startsWith("video/") shadows eq("video/mp4")', () => {
    const branches = [
      rule('a', 'mime', 'startsWith', 'video/'),
      rule('b', 'mime', 'eq', 'video/mp4'),
    ];
    const warnings = detectShadows(branches);
    expect(warnings).toHaveLength(1);
    expect(warnings[0].reason).toContain('startsWith');
    expect(warnings[0].reason).toContain('video/');
  });

  it('startsWith("video/") shadows startsWith("video/mp") (narrower prefix)', () => {
    const branches = [
      rule('a', 'mime', 'startsWith', 'video/'),
      rule('b', 'mime', 'startsWith', 'video/mp'),
    ];
    const warnings = detectShadows(branches);
    expect(warnings).toHaveLength(1);
    expect(warnings[0]).toMatchObject({ earlierIndex: 0, laterIndex: 1 });
  });

  it('identical startsWith prefixes → no shadow (not flagged as duplicate — different ids)', () => {
    // Same prefix but identical startsWith → technically not shadowed by this heuristic
    // (lVal.startsWith(eVal) && eVal !== lVal) fails when eVal === lVal.
    // The duplicate-eq heuristic only fires for 'eq', not 'startsWith'.
    // So identical startsWith is currently not flagged (conservative).
    const branches = [
      rule('a', 'mime', 'startsWith', 'video/'),
      rule('b', 'mime', 'startsWith', 'video/'),
    ];
    // Conservative: identical startsWith not detected (not same operator eq)
    expect(detectShadows(branches)).toHaveLength(0);
  });
});

// endsWith shadows

describe('detectShadows — endsWith shadows', () => {
  it('endsWith(".mp4") shadows eq("video.mp4")', () => {
    const branches = [rule('a', 'file', 'endsWith', '.mp4'), rule('b', 'file', 'eq', 'video.mp4')];
    const warnings = detectShadows(branches);
    expect(warnings).toHaveLength(1);
    expect(warnings[0].reason).toContain('endsWith');
  });
});

// contains shadows

describe('detectShadows — contains shadows', () => {
  it('contains("video/") shadows eq("image/video/mpeg")', () => {
    const branches = [
      rule('a', 'path', 'contains', 'video/'),
      rule('b', 'path', 'eq', 'image/video/mpeg'),
    ];
    const warnings = detectShadows(branches);
    expect(warnings).toHaveLength(1);
    expect(warnings[0].reason).toContain('contains');
  });
});

// Result ordering

describe('detectShadows — result ordering', () => {
  it('warnings are in (earlierIndex, laterIndex) order', () => {
    const branches = [
      rule('a', 'x', 'exists'),
      rule('b', 'x', 'eq', '1'),
      rule('c', 'x', 'eq', '2'),
    ];
    const warnings = detectShadows(branches);
    expect(warnings).toHaveLength(2);
    expect(warnings[0]).toMatchObject({ earlierIndex: 0, laterIndex: 1 });
    expect(warnings[1]).toMatchObject({ earlierIndex: 0, laterIndex: 2 });
  });
});
