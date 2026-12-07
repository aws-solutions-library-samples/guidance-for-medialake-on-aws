/**
 * The ephemeral surface store.
 *
 * The rail-collapse assertions are gone with the rail: the facet rail was replaced
 * by a toolbar of dropdowns, so there is no collapse preference left to preserve.
 * What remains is the store's actual job — applied selections, the staged set a
 * narrow-viewport drawer commits from, and the independence of the two.
 */
import { act, renderHook } from '@testing-library/react';
import { beforeEach, describe, expect, it } from 'vitest';

import {
  __resetTemplatesSurfaceStore,
  useAppliedFacets,
  useStagedFacets,
  useTemplatesSurfaceActions,
} from '../stores/surfaceStore';

/** One render reading every selector, so assertions see a consistent snapshot. */
function useSurface() {
  return {
    applied: useAppliedFacets(),
    staged: useStagedFacets(),
    actions: useTemplatesSurfaceActions(),
  };
}

function mount() {
  return renderHook(() => useSurface());
}

describe('templates surface store', () => {
  beforeEach(() => {
    __resetTemplatesSurfaceStore();
  });

  it('starts with nothing applied', () => {
    const { result } = mount();
    expect(result.current.applied).toEqual({});
    expect(result.current.staged).toBeNull();
  });

  describe('axis selections', () => {
    it('holds several values in one axis — OR within the group', () => {
      const { result } = mount();
      act(() => result.current.actions.setAppliedAxis('kind', ['pipeline', 'agent']));
      expect(result.current.applied.kind).toEqual(['pipeline', 'agent']);
    });

    it('keeps groups separate — AND across groups', () => {
      const { result } = mount();
      act(() => {
        result.current.actions.setAppliedAxis('kind', ['pipeline']);
        result.current.actions.setAppliedAxis('category', ['review']);
      });
      expect(result.current.applied).toEqual({ kind: ['pipeline'], category: ['review'] });
    });

    it('removes an emptied axis rather than storing an empty array', () => {
      // Two spellings of "nothing selected here" would give one filter state two
      // query keys, and therefore two cache entries.
      const { result } = mount();
      act(() => result.current.actions.setAppliedAxis('kind', ['pipeline']));
      act(() => result.current.actions.setAppliedAxis('kind', []));
      expect('kind' in result.current.applied).toBe(false);
    });

    it('toggles one value off — the applied-filter chip dismiss', () => {
      const { result } = mount();
      act(() => result.current.actions.setAppliedAxis('kind', ['pipeline', 'agent']));
      act(() => result.current.actions.toggleApplied('kind', 'agent'));
      expect(result.current.applied.kind).toEqual(['pipeline']);
    });

    it('drops the axis when the last value is toggled off', () => {
      const { result } = mount();
      act(() => result.current.actions.setAppliedAxis('kind', ['pipeline']));
      act(() => result.current.actions.toggleApplied('kind', 'pipeline'));
      expect(result.current.applied).toEqual({});
    });

    it('de-duplicates so a repeated value cannot double a filter', () => {
      const { result } = mount();
      act(() => result.current.actions.setAppliedAxis('tags', ['review', 'review']));
      expect(result.current.applied.tags).toEqual(['review']);
    });

    it('clears one axis without touching the others', () => {
      const { result } = mount();
      act(() => {
        result.current.actions.setAppliedAxis('kind', ['pipeline']);
        result.current.actions.setAppliedAxis('category', ['review']);
      });
      act(() => result.current.actions.clearAxis('kind'));
      expect(result.current.applied).toEqual({ category: ['review'] });
    });
  });

  describe('pre-commit staging', () => {
    it('seeds from the applied set and leaves it untouched until commit', () => {
      const { result } = mount();
      act(() => result.current.actions.setAppliedAxis('kind', ['pipeline']));
      act(() => result.current.actions.beginStaging());
      act(() => result.current.actions.setStagedAxis('category', ['review']));

      expect(result.current.applied).toEqual({ kind: ['pipeline'] });
      expect(result.current.staged).toEqual({ kind: ['pipeline'], category: ['review'] });
    });

    it('promotes the staged set on commit and closes the session', () => {
      const { result } = mount();
      act(() => result.current.actions.beginStaging());
      act(() => result.current.actions.setStagedAxis('kind', ['agent']));
      act(() => result.current.actions.commitStaging());

      expect(result.current.applied).toEqual({ kind: ['agent'] });
      expect(result.current.staged).toBeNull();
    });

    it('discards the staged set without changing what is applied', () => {
      const { result } = mount();
      act(() => result.current.actions.setAppliedAxis('kind', ['pipeline']));
      act(() => result.current.actions.beginStaging());
      act(() => result.current.actions.setStagedAxis('kind', ['agent']));
      act(() => result.current.actions.discardStaging());

      expect(result.current.applied).toEqual({ kind: ['pipeline'] });
      expect(result.current.staged).toBeNull();
    });
  });
});
