/**
 * usePermissionSetComparison — selection of 2..4 sets shaped for the shared grid.
 */
import { describe, it, expect } from 'vitest';
import { renderHook, act } from '@testing-library/react';
import { usePermissionSetComparison, MAX_COMPARISON } from '../usePermissionSetComparison';
import type { PermissionSet } from '../../types';

const set = (id: string, permissions: Record<string, boolean>): PermissionSet =>
  ({ permissionSetId: id, name: `Set ${id}`, permissions, status: 'active' }) as PermissionSet;

const sets = [
  set('a', { 'assets:read': true, 'assets:write': false }),
  set('b', { 'assets:read': true, 'assets:write': true }),
  set('c', { 'assets:read': true }),
  set('d', { 'assets:read': false }),
  set('e', {}),
];

describe('usePermissionSetComparison', () => {
  it(`caps selection at ${MAX_COMPARISON}`, () => {
    const { result } = renderHook(() => usePermissionSetComparison(sets));
    act(() => ['a', 'b', 'c', 'd', 'e'].forEach((id) => result.current.toggleSelection(id)));
    expect(result.current.selectedIds).toEqual(['a', 'b', 'c', 'd']);
    expect(result.current.canAddMore).toBe(false);
  });

  it('keeps selection order — the first picked is the baseline column', () => {
    const { result } = renderHook(() => usePermissionSetComparison(sets));
    act(() => {
      result.current.toggleSelection('c');
      result.current.toggleSelection('a');
    });
    expect(result.current.versions.map((v) => v.id)).toEqual(['c', 'a']);
  });

  it('normalises to the granted set so `false` and absent compare as equal', () => {
    const { result } = renderHook(() => usePermissionSetComparison(sets));
    act(() => {
      result.current.toggleSelection('a'); // write: false
      result.current.toggleSelection('c'); // write: absent
    });
    const [a, c] = result.current.versions;
    expect(a.value).toEqual({ 'assets:read': true });
    expect(c.value).toEqual({ 'assets:read': true });
  });

  it('toggling a selected set removes it', () => {
    const { result } = renderHook(() => usePermissionSetComparison(sets));
    act(() => {
      result.current.toggleSelection('a');
      result.current.toggleSelection('a');
    });
    expect(result.current.selectedIds).toEqual([]);
  });
});
