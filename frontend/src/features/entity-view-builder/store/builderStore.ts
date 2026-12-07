/**
 * The builder's session state: the working body, what is selected, and what is pending.
 *
 * Shaped like `entitiesStore.ts` — a module-private store, one atomic selector hook per
 * slice, and a single `useBuilderActions()` — so a component subscribes to exactly what
 * it reads. That matters more here than in a list page: a keystroke in the inspector
 * must not re-render nine canvas sections that render the real components.
 *
 * ## The store holds the DOCUMENT, and the document is the source of truth
 *
 * Every edit goes through the pure functions in `model/composition.ts` and lands here
 * as a whole new body. Nothing derived is stored — not the budget, not the partition,
 * not the validation report's anchors — because a derived value in a store is a value
 * that can disagree with the document it came from.
 *
 * ## Dirty tracking compares to the SAVED body, not to a flag
 *
 * A boolean set by every action cannot tell "moved a section and moved it back" from
 * "moved a section". Comparing the current body to the last saved one can, and it makes
 * the no-op identity returns in `composition.ts` load-bearing rather than decorative.
 */

import { create } from 'zustand';
import { subscribeWithSelector } from 'zustand/middleware';
import type { ViewDefinitionBody } from '@/features/entities/view-renderer';
import { NO_FINDINGS, reanchorFindings, type FindingsReport } from '../model/findings';
import type { PreviewAs } from '../model/preview';

/** The canvas frame widths the device toggles offer. */
export const DEVICE_WIDTHS = { desktop: 1060, tablet: 768, phone: 390 } as const;

/** Which device frame the canvas is drawn at. */
export type DeviceKind = keyof typeof DEVICE_WIDTHS;

/** What the inspector is configuring. `null` = the view itself (canvas background). */
export type Selection =
  | { kind: 'section'; sectionId: string }
  | { kind: 'header' }
  | { kind: 'group'; groupId: string }
  | { kind: 'view' };

/*
  There is deliberately no `pendingUndo` slice here.
  The undo lives on the toast that offers it: the removed section travels in that
  callback's closure, and the BODY it restores into is read live through
  {@link readBuilderBody}. A parallel copy in the store would be a second source of truth
  for the same one-shot gesture, and the first version of this file had one that nothing
  ever read.
*/

interface BuilderState {
  entityTypeId: string;
  /** The body being edited. `null` before the draft has loaded. */
  body: ViewDefinitionBody | null;
  /** The body as last saved — the dirty comparison's other side. */
  savedBody: ViewDefinitionBody | null;
  /** The occ token for the next save. */
  revision: number | null;
  selection: Selection;
  device: DeviceKind;
  /** The section whose inline delete confirm is armed. One at a time. */
  confirmingDeleteFor: string | null;
  findings: FindingsReport;
  /**
   * Whether the canvas region is showing the PREVIEW instead of the authoring surface.
   *
   * A mode of the workspace, not a route: the author keeps their library, their inspector
   * and their selection while they look, and comes back to exactly where they were. A
   * separate route would have thrown all three away on every look.
   */
  previewOpen: boolean;
  /** Which definition the preview draws — the working draft, or the published version. */
  previewAs: PreviewAs;
  /**
   * The entity the author chose to preview against, or `null` for "whatever the picker
   * ranks first". Held as an ID rather than an entity so it survives a list refetch.
   */
  previewSampleId: string | null;
  actions: {
    /** Adopt a loaded draft. Resets dirty, findings and selection. */
    load: (input: { entityTypeId: string; body: ViewDefinitionBody; revision: number }) => void;
    /** Replace the working body — every composition edit funnels through here. */
    setBody: (body: ViewDefinitionBody) => void;
    /**
     * Record a successful save.
     *
     * `body` is the server's echo and becomes the dirty baseline. It replaces the
     * working body only when the author has not edited since the request went out —
     * `sent` is what was written, and if the working body has moved on, adopting the
     * echo would destroy every edit made while the save was in flight.
     */
    markSaved: (input: {
      body: ViewDefinitionBody;
      revision: number;
      sent: ViewDefinitionBody;
    }) => void;
    select: (selection: Selection) => void;
    setDevice: (device: DeviceKind) => void;
    setPreviewOpen: (open: boolean) => void;
    setPreviewAs: (previewAs: PreviewAs) => void;
    setPreviewSampleId: (entityId: string | null) => void;
    armDelete: (sectionId: string | null) => void;
    setFindings: (findings: FindingsReport) => void;
    reset: () => void;
  };
}

const INITIAL: Omit<BuilderState, 'actions'> = {
  entityTypeId: '',
  body: null,
  savedBody: null,
  revision: null,
  selection: { kind: 'view' },
  device: 'desktop',
  confirmingDeleteFor: null,
  findings: NO_FINDINGS,
  previewOpen: false,
  previewAs: 'draft',
  previewSampleId: null,
};

const useBuilderStoreInternal = create<BuilderState>()(
  subscribeWithSelector((set) => ({
    ...INITIAL,
    actions: {
      load: ({ entityTypeId, body, revision }) =>
        set({
          ...INITIAL,
          entityTypeId,
          body,
          savedBody: body,
          revision,
        }),
      setBody: (body) =>
        set((state) => {
          // The pure edits return the SAME body for a no-op, so a cancelled gesture
          // does not replace the working body at all.
          //
          // This guard is a short-circuit, not the mechanism: what keeps a no-op from
          // marking the draft dirty is that `useBuilderDirty` COMPARES, and what keeps
          // it from re-rendering the canvas is that a zustand selector re-renders only
          // when its output changes by `Object.is`. Both hold with or without the line,
          // which is why no test can distinguish them — it is kept because a
          // no-op write is still a write, and this one costs nothing.
          if (state.body === body) return {};
          // A finding's index named a section in the document the SERVER saw. Following
          // the ids through this edit is what keeps the marker on the section the server
          // objected to instead of sliding it onto its neighbour.
          const findings = reanchorFindings(
            state.findings,
            (body.sections ?? []).map((section) => section.id)
          );
          return findings === state.findings ? { body } : { body, findings };
        }),
      markSaved: ({ body, revision, sent }) =>
        set((state) => {
          const unedited =
            state.body === sent || JSON.stringify(state.body) === JSON.stringify(sent);
          return unedited ? { body, savedBody: body, revision } : { savedBody: body, revision };
        }),
      select: (selection) =>
        set((state) => {
          if (isSameSelection(state.selection, selection)) return {};
          // Selecting anything cancels an armed delete: the confirm belongs to the
          // section the author was pointing at, not to the one they moved to.
          return { selection, confirmingDeleteFor: null };
        }),
      setDevice: (device) => set((state) => (state.device === device ? {} : { device })),
      setPreviewOpen: (previewOpen) =>
        set((state) => (state.previewOpen === previewOpen ? {} : { previewOpen })),
      setPreviewAs: (previewAs) =>
        set((state) => (state.previewAs === previewAs ? {} : { previewAs })),
      setPreviewSampleId: (previewSampleId) =>
        set((state) => (state.previewSampleId === previewSampleId ? {} : { previewSampleId })),
      armDelete: (sectionId) =>
        set((state) =>
          state.confirmingDeleteFor === sectionId ? {} : { confirmingDeleteFor: sectionId }
        ),
      setFindings: (findings) => set({ findings }),
      reset: () => set({ ...INITIAL }),
    },
  }))
);

function isSameSelection(a: Selection, b: Selection): boolean {
  if (a.kind !== b.kind) return false;
  if (a.kind === 'section' && b.kind === 'section') return a.sectionId === b.sectionId;
  if (a.kind === 'group' && b.kind === 'group') return a.groupId === b.groupId;
  return true;
}

export const useBuilderBody = () => useBuilderStoreInternal((state) => state.body);
export const useBuilderRevision = () => useBuilderStoreInternal((state) => state.revision);
export const useBuilderEntityTypeId = () => useBuilderStoreInternal((state) => state.entityTypeId);
export const useBuilderSelection = () => useBuilderStoreInternal((state) => state.selection);
export const useBuilderDevice = () => useBuilderStoreInternal((state) => state.device);
export const useBuilderConfirmingDelete = () =>
  useBuilderStoreInternal((state) => state.confirmingDeleteFor);
export const useBuilderFindings = () => useBuilderStoreInternal((state) => state.findings);
export const useBuilderPreviewOpen = () => useBuilderStoreInternal((state) => state.previewOpen);
export const useBuilderPreviewAs = () => useBuilderStoreInternal((state) => state.previewAs);
export const useBuilderPreviewSampleId = () =>
  useBuilderStoreInternal((state) => state.previewSampleId);

/**
 * Whether the working body differs from the last saved one.
 *
 * Reference equality is the fast path and is correct for an unedited draft; the deep
 * compare is what makes an edit-and-revert clean. It runs on a definition of at most a
 * few dozen sections, on a selector, and only when the reference check fails.
 */
export const useBuilderDirty = () =>
  useBuilderStoreInternal((state) => {
    if (state.body === state.savedBody) return false;
    if (state.body === null || state.savedBody === null) return state.body !== state.savedBody;
    return JSON.stringify(state.body) !== JSON.stringify(state.savedBody);
  });

/** The single actions hook. Its identity never changes, so it never re-renders. */
export const useBuilderActions = () => useBuilderStoreInternal((state) => state.actions);

/**
 * The working body, read OUTSIDE React.
 *
 * For callbacks that outlive the render that created them — the undo action on a toast is
 * the one this exists for. Reading the body through a hook would capture it at delete
 * time, and an undo that restores a stale document silently discards every edit made
 * while the toast was on screen.
 */
export function readBuilderBody(): ViewDefinitionBody | null {
  return useBuilderStoreInternal.getState().body;
}

/** A TEST SEAM: the store is module-level, so a test must be able to clear it. */
export function resetBuilderStore(): void {
  useBuilderStoreInternal.getState().actions.reset();
}
