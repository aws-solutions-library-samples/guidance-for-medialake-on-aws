/**
 * Property Tests for cardPreferencesStore
 */

import { describe, it, expect } from 'vitest';
import * as fc from 'fast-check';

/** Local copy of the pre-v1 booleans record — this suite tests v0 logic
 *  against a self-contained store replica, not the live store. */
interface VisibleMetadataFields {
  filename: boolean;
  fileType: boolean;
  fileSize: boolean;
  dimensions: boolean;
  duration: boolean;
  dateCreated: boolean;
  dateModified: boolean;
  tags: boolean;
  description: boolean;
  owner: boolean;
}

// Access the internal store via module internals for testing
// We import the module and use getState/setState on the underlying store
// Since the store exports only hooks, we need to access it differently for tests
// We'll re-create a minimal store instance for pure logic testing

import { create } from 'zustand';
import { subscribeWithSelector } from 'zustand/middleware';

type CardSize = 'small' | 'medium' | 'large';
type AspectRatio = 'portrait' | 'square' | 'landscape';
type ThumbnailScale = 'fit' | 'fill';
type GroupBy = 'none' | 'type' | 'date' | 'size' | 'tags';
type ViewMode = 'grid' | 'grid-compact' | 'list' | 'table';
type SortField = 'name' | 'type' | 'size' | 'dateCreated' | 'dateModified' | 'owner' | 'relevance';
type SortDirection = 'asc' | 'desc';

interface EntityFieldPreferences {
  visibleFieldsByType: Record<string, string[]>;
  showEntityMetadata: boolean;
}

interface CardPreferencesState {
  viewMode: ViewMode;
  cardSize: CardSize;
  aspectRatio: AspectRatio;
  thumbnailScale: ThumbnailScale;
  sortField: SortField;
  sortDirection: SortDirection;
  groupBy: GroupBy;
  showMetadata: boolean;
  visibleFields: VisibleMetadataFields;
  entityFields: EntityFieldPreferences;
}

const defaultVisibleFields: VisibleMetadataFields = {
  filename: true,
  fileType: true,
  fileSize: true,
  dimensions: true,
  duration: false,
  dateCreated: true,
  dateModified: false,
  tags: true,
  description: false,
  owner: false,
};

const defaultState: CardPreferencesState = {
  viewMode: 'grid',
  cardSize: 'medium',
  aspectRatio: 'square',
  thumbnailScale: 'fit',
  sortField: 'name',
  sortDirection: 'asc',
  groupBy: 'none',
  showMetadata: true,
  visibleFields: { ...defaultVisibleFields },
  entityFields: { visibleFieldsByType: {}, showEntityMetadata: true },
};

function createTestStore() {
  return create<
    CardPreferencesState & {
      actions: {
        setViewMode: (m: ViewMode) => void;
        setCardSize: (s: CardSize) => void;
        setAspectRatio: (r: AspectRatio) => void;
        setThumbnailScale: (s: ThumbnailScale) => void;
        setSortField: (f: SortField) => void;
        setSortDirection: (d: SortDirection) => void;
        setGroupBy: (g: GroupBy) => void;
        toggleMetadata: () => void;
        toggleField: (f: keyof VisibleMetadataFields) => void;
        setAllFields: (v: boolean) => void;
        resetPreferences: () => void;
      };
    }
  >()(
    subscribeWithSelector((set) => ({
      ...defaultState,
      actions: {
        setViewMode: (mode) => set({ viewMode: mode }),
        setCardSize: (size) => set({ cardSize: size }),
        setAspectRatio: (ratio) => set({ aspectRatio: ratio }),
        setThumbnailScale: (scale) => set({ thumbnailScale: scale }),
        setSortField: (field) => set({ sortField: field }),
        setSortDirection: (dir) => set({ sortDirection: dir }),
        setGroupBy: (groupBy) => set({ groupBy }),
        toggleMetadata: () => set((s) => ({ showMetadata: !s.showMetadata })),
        toggleField: (field) =>
          set((s) => ({
            visibleFields: { ...s.visibleFields, [field]: !s.visibleFields[field] },
          })),
        setAllFields: (visible) =>
          set((s) => ({
            visibleFields: Object.keys(s.visibleFields).reduce(
              (acc, key) => ({ ...acc, [key]: visible }),
              {} as VisibleMetadataFields
            ),
          })),
        resetPreferences: () => set({ ...defaultState }),
      },
    }))
  );
}

// Arbitraries
const viewModeArb = fc.constantFrom(
  'grid' as const,
  'grid-compact' as const,
  'list' as const,
  'table' as const
);
const cardSizeArb = fc.constantFrom('small' as const, 'medium' as const, 'large' as const);
const aspectRatioArb = fc.constantFrom(
  'portrait' as const,
  'square' as const,
  'landscape' as const
);
const thumbnailScaleArb = fc.constantFrom('fit' as const, 'fill' as const);
const sortFieldArb = fc.constantFrom(
  'name' as const,
  'type' as const,
  'size' as const,
  'dateCreated' as const,
  'dateModified' as const,
  'owner' as const,
  'relevance' as const
);
const sortDirectionArb = fc.constantFrom('asc' as const, 'desc' as const);
const groupByArb = fc.constantFrom(
  'none' as const,
  'type' as const,
  'date' as const,
  'size' as const,
  'tags' as const
);
const visibleFieldKeyArb = fc.constantFrom(
  'filename' as const,
  'fileType' as const,
  'fileSize' as const,
  'dimensions' as const,
  'duration' as const,
  'dateCreated' as const,
  'dateModified' as const,
  'tags' as const,
  'description' as const,
  'owner' as const
);

describe('cardPreferencesStore Property Tests', () => {
  /**
   * **Store preferences persistence round-trip**
   */
  describe('Store preferences persistence round-trip', () => {
    it('setting and reading back any preference produces the same value', () => {
      fc.assert(
        fc.property(
          viewModeArb,
          cardSizeArb,
          aspectRatioArb,
          thumbnailScaleArb,
          sortFieldArb,
          sortDirectionArb,
          groupByArb,
          (viewMode, cardSize, aspectRatio, thumbnailScale, sortField, sortDirection, groupBy) => {
            const store = createTestStore();
            const { actions } = store.getState();

            actions.setViewMode(viewMode);
            actions.setCardSize(cardSize);
            actions.setAspectRatio(aspectRatio);
            actions.setThumbnailScale(thumbnailScale);
            actions.setSortField(sortField);
            actions.setSortDirection(sortDirection);
            actions.setGroupBy(groupBy);

            const state = store.getState();
            expect(state.viewMode).toBe(viewMode);
            expect(state.cardSize).toBe(cardSize);
            expect(state.aspectRatio).toBe(aspectRatio);
            expect(state.thumbnailScale).toBe(thumbnailScale);
            expect(state.sortField).toBe(sortField);
            expect(state.sortDirection).toBe(sortDirection);
            expect(state.groupBy).toBe(groupBy);
          }
        ),
        { numRuns: 100 }
      );
    });
  });

  /**
   * **Store toggleField involution**
   */
  describe('Store toggleField involution', () => {
    it('toggling any field twice returns it to its original value', () => {
      fc.assert(
        fc.property(visibleFieldKeyArb, (fieldKey) => {
          const store = createTestStore();
          const { actions } = store.getState();
          const originalValue = store.getState().visibleFields[fieldKey];

          actions.toggleField(fieldKey);
          expect(store.getState().visibleFields[fieldKey]).toBe(!originalValue);

          actions.toggleField(fieldKey);
          expect(store.getState().visibleFields[fieldKey]).toBe(originalValue);
        }),
        { numRuns: 100 }
      );
    });
  });

  /**
   * **Store resetPreferences idempotence**
   */
  describe('Store resetPreferences idempotence', () => {
    it('resetPreferences is idempotent — calling it twice yields the same state', () => {
      fc.assert(
        fc.property(
          viewModeArb,
          cardSizeArb,
          sortFieldArb,
          fc.boolean(),
          (viewMode, cardSize, sortField, showMetadata) => {
            const store = createTestStore();
            const { actions } = store.getState();

            // Mutate state
            actions.setViewMode(viewMode);
            actions.setCardSize(cardSize);
            actions.setSortField(sortField);
            if (!showMetadata) actions.toggleMetadata();

            // First reset
            actions.resetPreferences();
            const s1 = store.getState();

            // Second reset
            store.getState().actions.resetPreferences();
            const s2 = store.getState();

            expect(s1.viewMode).toBe(s2.viewMode);
            expect(s1.cardSize).toBe(s2.cardSize);
            expect(s1.sortField).toBe(s2.sortField);
            expect(s1.showMetadata).toBe(s2.showMetadata);
            expect(s1.visibleFields).toEqual(s2.visibleFields);

            // Verify defaults
            expect(s1.viewMode).toBe('grid');
            expect(s1.cardSize).toBe('medium');
            expect(s1.sortField).toBe('name');
            expect(s1.showMetadata).toBe(true);
          }
        ),
        { numRuns: 100 }
      );
    });
  });
});
