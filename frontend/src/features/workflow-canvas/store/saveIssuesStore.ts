/**
 * The problems the last failed save reported, keyed by node.
 *
 * Deliberately NOT part of the workflow store: these are a report about an
 * attempt, not part of the pipeline, and must never be serialized, undone or
 * counted as a change. Replaced wholesale on every save attempt — cleared by a
 * successful one — and a node's entry is dropped as soon as that node is edited
 * or connected, so a fixed node stops showing a problem it no longer has.
 */

import { create } from 'zustand';

/** One problem the last save reported about a node. */
export interface SaveIssue {
  code: string;
  message: string;
  /** The setting it is about; the panel shows it on that box. */
  field?: string;
  fieldScope?: 'parameter' | 'step';
  params?: Record<string, string | number>;
}

interface SaveIssuesState {
  byNode: Record<string, SaveIssue[]>;
  actions: {
    /** Replace everything with the problems of the latest attempt. */
    report: (byNode: Record<string, SaveIssue[]>) => void;
    clear: () => void;
    clearNode: (instanceId: string) => void;
    /** Drop a node's issues about one field, once that field is edited. */
    clearField: (instanceId: string, field: string) => void;
  };
}

const useSaveIssuesInternal = create<SaveIssuesState>()((set) => ({
  byNode: {},
  actions: {
    report: (byNode) => set({ byNode }),
    clear: () => set({ byNode: {} }),
    clearNode: (instanceId) =>
      set((s) => {
        if (!(instanceId in s.byNode)) return s;
        const next = { ...s.byNode };
        delete next[instanceId];
        return { byNode: next };
      }),
    clearField: (instanceId, field) =>
      set((s) => {
        const issues = s.byNode[instanceId];
        if (!issues?.some((i) => i.field === field)) return s;
        const kept = issues.filter((i) => i.field !== field);
        const next = { ...s.byNode };
        if (kept.length > 0) next[instanceId] = kept;
        else delete next[instanceId];
        return { byNode: next };
      }),
  },
}));

const NONE: SaveIssue[] = [];
export const useNodeSaveIssues = (instanceId: string) =>
  useSaveIssuesInternal((s) => s.byNode[instanceId] ?? NONE);
export const useSaveIssuesActions = () => useSaveIssuesInternal((s) => s.actions);
export const getSaveIssuesActions = () => useSaveIssuesInternal.getState().actions;
export const getSaveIssues = () => useSaveIssuesInternal.getState().byNode;

/**
 * Drop a node's reported problems the moment that node changes — its data
 * (settings) or the edges touching it. Position changes do not count: dragging
 * a node does not fix it. Returns the unsubscribe function.
 *
 * Takes a subscribe function rather than importing the workflow store, so this
 * module stays free of it (the workflow store must not depend on a report about
 * a save attempt).
 */
export function clearIssuesOnChange(
  subscribe: (
    listener: (state: {
      nodes: { id: string; data: unknown }[];
      edges: { id: string; source: string; target: string }[];
    }) => void
  ) => () => void,
  initial: {
    nodes: { id: string; data: unknown }[];
    edges: { id: string; source: string; target: string }[];
  }
): () => void {
  const incident = (edges: { id: string; source: string; target: string }[], id: string) =>
    edges
      .filter((e) => e.source === id || e.target === id)
      .map((e) => e.id)
      .sort()
      .join('|');
  let prev = initial;
  return subscribe((next) => {
    const issues = useSaveIssuesInternal.getState().byNode;
    const ids = Object.keys(issues);
    if (ids.length > 0) {
      const prevData = new Map(prev.nodes.map((n) => [n.id, n.data]));
      const nextData = new Map(next.nodes.map((n) => [n.id, n.data]));
      for (const id of ids) {
        if (
          !nextData.has(id) ||
          nextData.get(id) !== prevData.get(id) ||
          incident(next.edges, id) !== incident(prev.edges, id)
        ) {
          useSaveIssuesInternal.getState().actions.clearNode(id);
        }
      }
    }
    prev = next;
  });
}
