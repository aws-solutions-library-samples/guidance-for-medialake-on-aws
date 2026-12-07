/**
 * Review list view state: what is selected (a queue, a saved filter or "requested by
 * me"), the queue's assigned view, the requested-by-me filters and the search text.
 *
 * Held outside the page so it survives the page unmounting: opening a review and
 * pressing "Back to reviews" used to reset the search and filters the reviewer had
 * narrowed the list with. Ephemeral UI state only, no server state, and not
 * persisted across a reload.
 *
 * Follows the project store convention: atomic selector hooks plus one actions hook;
 * the store instance is not exported (AGENTS.md rule 8).
 */

import { create } from 'zustand';
import type { QueueAssignedFilter } from '../api/reviewHooks';
import type { ReviewPriority, ReviewStatus } from '../types/review';

/** The system filter every reader has: the caller's own open assignments. */
export const MY_REVIEWS_FILTER_ID = 'my-reviews';

/** What the list shows: a queue's work, a saved filter's matches, or my requests. */
export type ReviewListSelection =
  | { kind: 'queue'; id: string }
  | { kind: 'filter'; id: string }
  | { kind: 'requested' };

interface ReviewListState {
  selection: ReviewListSelection;
  queueAssigned: QueueAssignedFilter;
  statusFilter: ReviewStatus | null;
  priorityFilter: ReviewPriority | null;
  typeFilter: string | null;
  searchText: string;
}

interface ReviewListActions {
  select: (selection: ReviewListSelection) => void;
  setQueueAssigned: (assigned: QueueAssignedFilter) => void;
  setStatusFilter: (status: ReviewStatus | null) => void;
  setPriorityFilter: (priority: ReviewPriority | null) => void;
  setTypeFilter: (typeId: string | null) => void;
  setSearchText: (text: string) => void;
  reset: () => void;
}

const initialState: ReviewListState = {
  selection: { kind: 'filter', id: MY_REVIEWS_FILTER_ID },
  queueAssigned: 'all',
  statusFilter: null,
  priorityFilter: null,
  typeFilter: null,
  searchText: '',
};

const useReviewListStore = create<ReviewListState & { actions: ReviewListActions }>()((set) => ({
  ...initialState,
  actions: {
    select: (selection) => set({ selection }),
    setQueueAssigned: (queueAssigned) => set({ queueAssigned }),
    setStatusFilter: (statusFilter) => set({ statusFilter }),
    setPriorityFilter: (priorityFilter) => set({ priorityFilter }),
    setTypeFilter: (typeFilter) => set({ typeFilter }),
    setSearchText: (searchText) => set({ searchText }),
    reset: () => set(initialState),
  },
}));

export const useReviewListSelection = () => useReviewListStore((s) => s.selection);
export const useQueueAssignedFilter = () => useReviewListStore((s) => s.queueAssigned);
export const useReviewStatusFilter = () => useReviewListStore((s) => s.statusFilter);
export const useReviewPriorityFilter = () => useReviewListStore((s) => s.priorityFilter);
export const useReviewTypeFilter = () => useReviewListStore((s) => s.typeFilter);
export const useReviewSearchText = () => useReviewListStore((s) => s.searchText);
export const useReviewListActions = () => useReviewListStore((s) => s.actions);
