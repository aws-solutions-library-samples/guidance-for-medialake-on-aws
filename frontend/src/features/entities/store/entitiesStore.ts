import { create } from 'zustand';
import { subscribeWithSelector } from 'zustand/middleware';
import type { EntityFilters, EntitySort, EntityViewMode, EntityTypeId } from '../types';
import { defaultEntityFilters, defaultEntitySort } from '../types';
import { isFieldSort } from '../model/entitySort';
import { readCollapsedGroups, writeCollapsedGroups } from './collapsedGroupsStorage';

interface EntitiesState {
  // Filter state
  filters: EntityFilters;
  sort: EntitySort;
  viewMode: EntityViewMode;

  // UI state
  isFilterModalOpen: boolean;
  // Section ids are entity-type slugs (system or tenant-authored) plus the
  // synthetic "__other__" bucket, so this is keyed by string rather than the
  // built-in EntityTypeId slugs.
  expandedSections: Set<string>;
  /**
   * Section ids already considered for auto-expansion, so a user who collapses
   * a populated section does not have it re-expanded on the next data refetch.
   * Never rendered — bookkeeping for {@link seedExpandedSections}.
   */
  seededSections: Set<string>;
  selectedEntityId: string | null;
  /**
   * Entity-type groups the user collapsed on the list page. Lives in the store
   * (not component state) so it survives opening an entity and coming back. It is also
   * remembered across a reload (`collapsedGroupsStorage`); nothing else here is.
   */
  collapsedGroups: Set<string>;

  // Actions namespace
  actions: {
    // Filter actions
    setFilters: (filters: Partial<EntityFilters>) => void;
    /**
     * Replace every filter with `filters`, which already holds the field filters chosen
     * for its own type selection (the Filters panel). A field sort is still dropped when
     * the type selection changed.
     */
    applyFilters: (filters: EntityFilters) => void;
    resetFilters: () => void;
    setSearch: (search: string) => void;
    toggleEntityType: (type: EntityTypeId) => void;

    // Sort actions
    setSort: (sort: EntitySort) => void;

    // View actions
    setViewMode: (mode: EntityViewMode) => void;

    // Modal actions
    openFilterModal: () => void;
    closeFilterModal: () => void;
    toggleFilterModal: () => void;

    // Section actions
    toggleSection: (type: string) => void;
    /**
     * Expand any section id not yet seen (one-shot per id).
     *
     * The list page calls this with the ids that actually HAVE entities, so a
     * tenant whose types are all custom sees its data without hunting through
     * collapsed headers. Previously the default-expanded set was hardcoded to
     * `['person', 'interview']` — legacy slugs that may hold no entities (or
     * not exist at all), which hid every populated section.
     */
    seedExpandedSections: (typeIds: string[]) => void;
    expandAllSections: (typeIds: string[]) => void;
    collapseAllSections: () => void;

    // Selection actions
    selectEntity: (entityId: string | null) => void;

    // Group collapse actions (list page)
    toggleGroupCollapsed: (slug: string) => void;
  };
}

function sameTypes(a: readonly string[], b: readonly string[]): boolean {
  return a.length === b.length && a.every((type) => b.includes(type));
}

/**
 * Apply `next`, dropping what belonged to the previous type selection.
 *
 * A metadata field belongs to one entity type, so its filters and a sort on it mean
 * nothing once the selection changes (the server would refuse them: a field query needs
 * exactly one type). Built-in sorts stay.
 */
function withTypeScope(
  state: Pick<EntitiesState, 'filters' | 'sort'>,
  next: EntityFilters
): Pick<EntitiesState, 'filters' | 'sort'> {
  if (sameTypes(state.filters.entityTypes, next.entityTypes)) {
    return { filters: next, sort: state.sort };
  }
  return {
    filters: { ...next, fields: {} },
    sort: isFieldSort(state.sort.field) ? defaultEntitySort : state.sort,
  };
}

// Internal store - not exported directly
const useEntitiesStoreInternal = create<EntitiesState>()(
  subscribeWithSelector((set, get) => ({
    // Initial state
    filters: defaultEntityFilters,
    sort: defaultEntitySort,
    viewMode: 'grid',
    isFilterModalOpen: false,
    // Seeded from the data by the list page (see seedExpandedSections) rather
    // than hardcoded slugs.
    expandedSections: new Set<string>(),
    seededSections: new Set<string>(),
    selectedEntityId: null,
    collapsedGroups: readCollapsedGroups(),

    // Actions
    actions: {
      // Filter actions
      setFilters: (newFilters) =>
        set((state) => withTypeScope(state, { ...state.filters, ...newFilters })),

      resetFilters: () => set((state) => withTypeScope(state, defaultEntityFilters)),

      applyFilters: (filters) =>
        set((state) => {
          const scoped = withTypeScope(state, filters);
          return { filters, sort: scoped.sort };
        }),

      setSearch: (search) =>
        set((state) => ({
          filters: { ...state.filters, search },
        })),

      toggleEntityType: (type) =>
        set((state) => {
          const entityTypes = [...state.filters.entityTypes];
          const index = entityTypes.indexOf(type);
          if (index === -1) {
            entityTypes.push(type);
          } else {
            entityTypes.splice(index, 1);
          }
          return withTypeScope(state, { ...state.filters, entityTypes });
        }),

      // Sort actions
      setSort: (sort) => set({ sort }),

      // View actions
      setViewMode: (viewMode) => set({ viewMode }),

      // Modal actions
      openFilterModal: () => set({ isFilterModalOpen: true }),
      closeFilterModal: () => set({ isFilterModalOpen: false }),
      toggleFilterModal: () => set((state) => ({ isFilterModalOpen: !state.isFilterModalOpen })),

      // Section actions
      toggleSection: (type) =>
        set((state) => {
          const newSections = new Set(state.expandedSections);
          if (newSections.has(type)) {
            newSections.delete(type);
          } else {
            newSections.add(type);
          }
          return { expandedSections: newSections };
        }),

      seedExpandedSections: (typeIds) =>
        set((state) => {
          const pending = typeIds.filter((id) => id && !state.seededSections.has(id));
          if (pending.length === 0) {
            // No new ids — return the same references so no subscriber re-renders.
            return {};
          }
          const seeded = new Set(state.seededSections);
          const expanded = new Set(state.expandedSections);
          for (const id of pending) {
            seeded.add(id);
            expanded.add(id);
          }
          return { seededSections: seeded, expandedSections: expanded };
        }),

      expandAllSections: (typeIds) =>
        set((state) => ({
          expandedSections: new Set<string>(typeIds),
          // Everything is now an explicit decision — nothing left to auto-seed.
          seededSections: new Set<string>([...state.seededSections, ...typeIds]),
        })),

      collapseAllSections: () =>
        set((state) => ({
          expandedSections: new Set<string>(),
          // Keep the seeded record so a refetch does not undo the collapse.
          seededSections: new Set<string>(state.seededSections),
        })),

      // Selection actions
      selectEntity: (entityId) => set({ selectedEntityId: entityId }),

      toggleGroupCollapsed: (slug) => {
        const next = new Set(get().collapsedGroups);
        if (next.has(slug)) next.delete(slug);
        else next.add(slug);
        set({ collapsedGroups: next });
        // Outside the updater: a state function should stay free of side effects.
        writeCollapsedGroups(next);
      },
    },
  }))
);

// Exported selector hooks (atomic selectors for optimal performance)
export const useEntityFilters = () => useEntitiesStoreInternal((state) => state.filters);
export const useEntitySort = () => useEntitiesStoreInternal((state) => state.sort);
export const useEntityViewMode = () => useEntitiesStoreInternal((state) => state.viewMode);
export const useIsFilterModalOpen = () =>
  useEntitiesStoreInternal((state) => state.isFilterModalOpen);
export const useExpandedSections = () =>
  useEntitiesStoreInternal((state) => state.expandedSections);
export const useCollapsedGroups = () => useEntitiesStoreInternal((state) => state.collapsedGroups);
export const useSelectedEntityId = () =>
  useEntitiesStoreInternal((state) => state.selectedEntityId);

// Single actions hook
export const useEntitiesActions = () => useEntitiesStoreInternal((state) => state.actions);
