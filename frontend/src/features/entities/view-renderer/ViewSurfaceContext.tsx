/**
 * `ViewSurfaceContext` — the channel from a SECTION to a PAGE-LEVEL surface.
 *
 * A section lives inside the content region. A side panel is page-level, and two
 * metadata sections on one page must not be able to open two version-history
 * panels. So `EntityViewRoute` owns exactly one of each panel, hoists their state,
 * and publishes the openers here — the topology `AssetMetadataTab` already proves
 * for the asset side.
 *
 * ## Why a context and not another prop on `ViewComponentProps`
 *
 * `ViewComponentProps` is FROZEN: eleven other components implement it, and the
 * registry conformance gate is shaped by it. One consumer does not justify changing
 * all twelve signatures, and a section that needs a page-level surface is asking
 * for an ambient capability, not for data about itself.
 *
 * This is also where the later panel/modal seams belong — the original
 * `onChangeKeyArt` logging seam is replaced by {@link ViewSurface.openAssetPicker}
 * here, and the Graph Modal launch will land beside it rather than growing the
 * props again.
 *
 * ## The default is inert, deliberately
 *
 * A section rendered outside a provider (a unit test, or a future embed) must not
 * crash on a pill click. The default value's openers are no-ops, so an unprovided
 * surface degrades to "the affordance does nothing" rather than throwing out of a
 * click handler and into the section's error boundary.
 *
 * `*Context.tsx` — the repo's lint config turns `react-refresh/only-export-
 * components` off for this filename pattern, which is why the provider and its
 * hook can share a module.
 */

import { createContext, useContext, useMemo, type ReactNode } from 'react';
import type { ContextSummaryActionSlot } from '../api';
import type { ActivityPanelTab } from './activity/panelState';
import type { LaunchContext } from './workflowLaunch';

/**
 * What the key-art picker is being opened to write — `keyArtWriteTarget()`'s
 * output, never invented: the picker is not opened at all when it is `null`.
 *
 * Both halves are required because `PATCH /entities/{id}/metadata` addresses a
 * NAMESPACE at the top level and a field inside it. A target carrying only a field
 * would be the flat body a review disproved.
 */
export interface AssetPickerTarget {
  /** The type's bound schema id — the namespace the route grant-checks. */
  namespace: string;
  /** The field inside that namespace the chosen asset is written to. */
  field: string;
}

/**
 * What a section needs to know about the page's graph launch, published here because
 * `ViewComponentProps` is FROZEN.
 *
 * A `graph-launcher` section's own gate lives on `body.graph`, and a section component
 * receives only `{section, entityId, entity, summary}` — the definition body is not
 * among them and `summary.view` echoes only `{entityType, scope, version, rung}`. So
 * the launch state is an **ambient page fact**, which is exactly what this context is
 * for; widening the frozen props for one of twelve components was the rejected
 * alternative.
 */
export interface GraphLaunchState {
  /**
   * `graph.enabled === true && graph.launchPoints.launcherSection === true`, with both
   * JSON-Schema `default: false` annotations applied IN CODE — no validator in this
   * stack applies defaults, so an omitting body arrives `undefined`.
   */
  launcherSection: boolean;
  /**
   * Whether a page-level graph surface EXISTS to open.
   *
   * **Not a permission** — the graph block carries presentation constraints only
   * It is the answer to "is there a modal behind {@link
   * ViewSurface.openGraph}", which is `false` until one is mounted, and it is what
   * stops the launcher rendering a button that opens nothing. Five stories of this
   * epic have refused a dead affordance; this is the flag that keeps that true without
   * hiding the section.
   */
  available: boolean;
}

/** The page-level surfaces a section may ask for. */
export interface ViewSurface {
  /**
   * Open the ONE version-history / two-version-diff side panel for a namespace.
   *
   * `activeVersion` is passed rather than re-read so the panel marks the same
   * production row the calling card is showing, without a second read racing it.
   */
  openVersionHistory: (namespace: string, activeVersion: number | null) => void;
  /** Open the ONE asset-picker side panel (a panel, not a modal). */
  openAssetPicker: (target: AssetPickerTarget) => void;
  /**
   * Open the ONE link-relationship dialog.
   *
   * The capability-gated CTA on a relationship section's designed empty state
   * is the only caller. It takes no argument on purpose: the dialog
   * picks its own relationship type from the catalog, narrowed to types whose
   * SOURCE endpoint admits the page entity's type — so a section cannot preselect
   * a type the dialog would then have to reject.
   *
   * Page-level for the same reason the two panels are: a page with four empty
   * relationship sections must not be able to open four dialogs.
   */
  openLinkRelationship: () => void;
  /**
   * Open the ONE Graph Modal.
   *
   * Zero-arg, matching {@link openLinkRelationship}: the modal centres the page entity
   * and reads its own depth from the definition's graph block, so a section has nothing
   * to pass. Page-level for the same reason the panels are — a page with a launcher
   * section and a header action must not be able to open two.
   *
   * **Gated by {@link GraphLaunchState.available}, not by this member's presence.**
   * The launcher renders its button only when a surface exists to open, so this being
   * inert is never observable as a dead press.
   */
  openGraph: () => void;
  /** The page's graph launch state — see {@link GraphLaunchState}. */
  graphLaunch: GraphLaunchState;
  /**
   * Launch one server-evaluated workflow action slot.
   *
   * Three of the four placements are SECTION-borne (`section`, `row`, `selection`), so the
   * launch has to reach a section — and `ViewComponentProps` is frozen, which is what this
   * context exists for. The header's own placement uses the same member, so there is one
   * launch path for the page and not two.
   *
   * `context` is a discriminated union on placement, so a section that has a row cannot
   * build a selection payload. The OUTCOME does not come back through here: it belongs to
   * the page's one status region (`useWorkflowLaunch.ts`), because every one of these call
   * sites can unmount the instant it is pressed.
   *
   * **Inert outside a provider**, like every member here — a section in a unit test draws
   * its menu and a press does nothing, rather than throwing into the section's error
   * boundary. Note the asymmetry with {@link openGraph}: nothing gates this member on a
   * surface existing, because unlike the graph modal the launch surface DID ship with the
   * story that added the affordance.
   */
  launchWorkflow: (slot: ContextSummaryActionSlot, context: LaunchContext) => void;
  /**
   * Open the page's Provenance & activity panel. Optional: a
   * surface without one (the view builder's preview) leaves the header control out.
   */
  openActivity?: (tab?: ActivityPanelTab) => void;
  /** Re-read everything the page shows about the entity (`⋯` Refresh data). */
  refreshData?: () => void;
  /** Move the entity to Trash (callers with `entities:delete`; absent otherwise). */
  trashEntity?: () => void;
  /** Erase the entity (admins only; absent otherwise, so the menu item is not drawn). */
  eraseEntity?: () => void;
  /** Merge the entity into another (callers with `entities:transition`; absent otherwise). */
  mergeEntity?: () => void;
  /** Edit the entity's name and aliases. Absent when the caller may not. */
  editEntity?: () => void;
  /**
   * Start a link from the header's `⋯` menu. `openLinkRelationship` above is always
   * present because an empty section gates it on the server's capability itself; this
   * one is the MENU's, so it is absent when the caller may not link.
   */
  linkRelationship?: () => void;
  /** Open the view builder for this entity's type. Absent unless there is no designed page. */
  designPage?: () => void;
}

const INERT_SURFACE: ViewSurface = {
  openVersionHistory: () => {},
  openAssetPicker: () => {},
  openLinkRelationship: () => {},
  openGraph: () => {},
  // Nothing placed, nothing to open: a section rendered outside a provider draws the
  // honest authoring gap rather than an affordance it cannot honour.
  graphLaunch: { launcherSection: false, available: false },
  launchWorkflow: () => {},
};

const ViewSurfaceContext = createContext<ViewSurface>(INERT_SURFACE);

/** The page-level surfaces. Inert outside a provider — see the module doc. */
export function useViewSurface(): ViewSurface {
  return useContext(ViewSurfaceContext);
}

/**
 * Publish the page's surfaces to its sections.
 *
 * `useMemo` on the identity so a re-render of the route does not hand every section a
 * new object.
 *
 * **What that is worth today, stated honestly: nothing is depending on it yet.** None
 * of the six `useViewSurface()` consumers puts the surface in a dependency array, and
 * replacing the two destructured primitives below with the `graphLaunch` object leaves
 * the suite green — so no row can fail on this and no render is currently saved by it.
 * It is kept because the cost is one line and the failure mode it prevents is the kind
 * that arrives silently: `EntityViewRoute` passes `graphLaunch` as a fresh object
 * literal on every render, so the first consumer to memoise on the surface would
 * re-memoise on every route render, with nothing on screen to show why. Prudence with a
 * stated absence of consumers, not a claim that one exists.
 */
export function ViewSurfaceProvider({
  openVersionHistory,
  openAssetPicker,
  openLinkRelationship,
  openGraph,
  graphLaunch,
  launchWorkflow,
  openActivity,
  refreshData,
  trashEntity,
  eraseEntity,
  mergeEntity,
  editEntity,
  linkRelationship,
  designPage,
  children,
}: ViewSurface & { children: ReactNode }) {
  // Destructured into its two primitives so a caller passing a fresh object literal
  // every render does not hand every section a new surface identity. Unpinned by
  // design — see the doc above for why there is nothing yet that could pin it.
  const { launcherSection, available } = graphLaunch;
  const value = useMemo<ViewSurface>(
    () => ({
      openVersionHistory,
      openAssetPicker,
      openLinkRelationship,
      openGraph,
      graphLaunch: { launcherSection, available },
      launchWorkflow,
      openActivity,
      refreshData,
      trashEntity,
      eraseEntity,
      mergeEntity,
      editEntity,
      linkRelationship,
      designPage,
    }),
    [
      openVersionHistory,
      openAssetPicker,
      openLinkRelationship,
      openGraph,
      launcherSection,
      available,
      launchWorkflow,
      openActivity,
      refreshData,
      trashEntity,
      eraseEntity,
      mergeEntity,
      editEntity,
      linkRelationship,
      designPage,
    ]
  );
  return <ViewSurfaceContext.Provider value={value}>{children}</ViewSurfaceContext.Provider>;
}
