/**
 * The one Templates surface store — ephemeral view state only.
 *
 * The state split draws the line precisely: TanStack Query owns every server fact, and one
 * Zustand store owns the surface state that has no server representation. That
 * is exactly two things here:
 *
 * * **applied filter selections** — the ones driving the listing query.
 * * **pre-commit filter selections** — the staged selections a narrow-viewport
 *   drawer holds before the user commits them. On a wide viewport the facet
 *   dropdowns apply live and `staged` is simply never opened.
 *
 * `railCollapsed` used to be here too. The facet rail it belonged to was replaced
 * by a toolbar of dropdowns (the shared `FilterBar` / `FilterMultiSelect`), so the
 * collapse preference has nothing left to describe.
 *
 * Deliberately **not** here:
 *
 * * *Row density.* The density affordance is the DataGrid's own control,
 * and the grid already owns that state with its persisted view
 *   state. Mirroring it here would store one fact twice, which is the rule the state split
 *   states in the same sentence that names density.
 * * *Facet counts, result totals, eligibility.* All server-derived.
 *
 * Nothing exports the store itself: atomic selectors plus one `useActions`.
 */
import { create } from 'zustand';
import { subscribeWithSelector } from 'zustand/middleware';

import type { FacetAxis, FacetSelections } from '../types';

interface TemplatesSurfaceState {
  /** Selections the user has applied — the ones driving the listing query. */
  applied: FacetSelections;
  /**
   * Selections staged but not yet committed (narrow-viewport drawer).
   * `null` means "no staging session open", which is the wide-viewport case.
   */
  staged: FacetSelections | null;

  actions: {
    /** Flip one value in one axis of the applied set (OR within the group). */
    toggleApplied: (axis: FacetAxis, value: string) => void;
    /** Replace one axis wholesale — what a `CheckboxGroup`'s change reports. */
    setAppliedAxis: (axis: FacetAxis, values: string[]) => void;
    /** Drop one whole axis — what an applied-filter chip's dismiss does. */
    clearAxis: (axis: FacetAxis) => void;
    /** Drop every selection. Does not touch the search query. */
    clearApplied: () => void;
    /** Open a staging session seeded from the applied set. */
    beginStaging: () => void;
    setStagedAxis: (axis: FacetAxis, values: string[]) => void;
    /** Promote the staged set to applied and close the session. */
    commitStaging: () => void;
    /** Close the session, discarding the staged set. */
    discardStaging: () => void;
  };
}

/**
 * Set `axis` to `values`, dropping the axis when it empties.
 *
 * An emptied axis is *removed* rather than left as `[]` so "no selection in this
 * group" has one representation. Two representations would make the query key —
 * and therefore the cache entry — differ for identical filter state.
 */
function setValues(current: FacetSelections, axis: FacetAxis, values: string[]): FacetSelections {
  const deduped = [...new Set(values.filter(Boolean))];
  const updated: FacetSelections = { ...current };
  if (deduped.length === 0) delete updated[axis];
  else updated[axis] = deduped;
  return updated;
}

/** Flip `value` within `axis`. */
function toggleValue(current: FacetSelections, axis: FacetAxis, value: string): FacetSelections {
  const existing = current[axis] ?? [];
  const next = existing.includes(value)
    ? existing.filter((v) => v !== value)
    : [...existing, value];
  return setValues(current, axis, next);
}

const useSurfaceStore = create<TemplatesSurfaceState>()(
  subscribeWithSelector((set) => ({
    applied: {},
    staged: null,

    actions: {
      toggleApplied: (axis, value) =>
        set((s) => ({ applied: toggleValue(s.applied, axis, value) })),
      setAppliedAxis: (axis, values) =>
        set((s) => ({ applied: setValues(s.applied, axis, values) })),
      clearAxis: (axis) => set((s) => ({ applied: setValues(s.applied, axis, []) })),
      clearApplied: () => set({ applied: {} }),

      beginStaging: () => set((s) => ({ staged: { ...s.applied } })),
      setStagedAxis: (axis, values) =>
        set((s) => ({ staged: setValues(s.staged ?? s.applied, axis, values) })),
      commitStaging: () => set((s) => ({ applied: s.staged ?? s.applied, staged: null })),
      discardStaging: () => set({ staged: null }),
    },
  }))
);

export const useAppliedFacets = () => useSurfaceStore((s) => s.applied);
export const useStagedFacets = () => useSurfaceStore((s) => s.staged);
export const useTemplatesSurfaceActions = () => useSurfaceStore((s) => s.actions);

/** Test-only reset. Production code never reaches past the selectors. */
export function __resetTemplatesSurfaceStore() {
  useSurfaceStore.setState({ applied: {}, staged: null });
}
