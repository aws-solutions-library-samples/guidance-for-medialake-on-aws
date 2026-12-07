/**
 * Permission Set Comparison Hook
 *
 * Selection of 2..4 permission sets for side-by-side comparison. The comparison
 * itself is the shared structured diff — this hook only chooses the sets and
 * shapes them as diff versions; `StructuredDiffGrid` owns the baseline toggle,
 * the changed-only filter and column order.
 *
 * Before this the matrix had its own `computeDiff`, an N-way comparison written
 * once for permission strings and tracking only "all the same or not". It was
 * the proof the pattern was wanted; the core generalised it, so the hand-rolled
 * copy is gone.
 */

import { useState, useCallback, useMemo } from 'react';
import type { DiffVersion } from '@/shared/diff/structuredDiff';
import type { PermissionSet } from '../types';

/** Four is the widest that stays legible; the grid handles any count. */
export const MAX_COMPARISON = 4;

export interface PermissionSetColumn {
  permissionSetId: string;
  name: string;
  isSystem: boolean;
}

export function usePermissionSetComparison(allSets: PermissionSet[]) {
  const [selectedIds, setSelectedIds] = useState<string[]>([]);

  const toggleSelection = useCallback((id: string) => {
    setSelectedIds((prev) => {
      if (prev.includes(id)) return prev.filter((x) => x !== id);
      if (prev.length >= MAX_COMPARISON) return prev;
      return [...prev, id];
    });
  }, []);

  const clearSelection = useCallback(() => setSelectedIds([]), []);

  // Selection order, not catalogue order: the first set picked is the baseline.
  const selectedSets = useMemo(
    () =>
      selectedIds
        .map((id) => allSets.find((s) => s.permissionSetId === id))
        .filter((s): s is PermissionSet => !!s),
    [allSets, selectedIds]
  );

  const versions = useMemo<DiffVersion<PermissionSetColumn>[]>(
    () =>
      selectedSets.map((s) => ({
        id: s.permissionSetId,
        // Only granted permissions are meaningful; an absent key and `false`
        // both mean "not granted". Normalising to the granted set keeps a set
        // that omits a key from diffing against one that spells out `false`.
        value: Object.fromEntries(
          Object.entries(s.permissions)
            .filter(([, granted]) => granted === true)
            .map(([key]) => [key, true])
        ),
        meta: {
          permissionSetId: s.permissionSetId,
          name: s.name,
          isSystem: Boolean(s.isSystem),
        },
      })),
    [selectedSets]
  );

  return {
    selectedIds,
    toggleSelection,
    clearSelection,
    selectedSets,
    versions,
    canAddMore: selectedIds.length < MAX_COMPARISON,
  };
}
