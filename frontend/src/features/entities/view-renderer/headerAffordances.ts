/**
 * The header actions cluster's algebra, and the gates on it — pure functions, so
 * "when does this affordance render" is table-testable without a DOM.
 *
 * ## Fail-closed, in both directions
 *
 * Every capability here reads `summary.actions`, which the context-summary contract
 * defines as *server-evaluated and fail-closed*: "every value is a boolean and an
 * affordance the server did not evaluate is OMITTED (absent = not offered)". So an
 * ABSENT key must hide the affordance, exactly like `false`. Nothing in this
 * module computes a permission client-side; it only reads booleans the
 * server put there.
 *
 * ## What LEFT this module, and why it is not here any more
 *
 * `boundHeaderWorkflows`, `canRunWorkflow`, `shouldRenderWorkflowMenu` and
 * `RUN_WORKFLOW_ACTION_KEY` were deleted, not deprecated. They built the header
 * workflow menu from `body.actions` and gated it on the single tenant-wide
 * `summary.actions.runWorkflow` boolean — a combination that draws a menu item for a
 * workflow that has since been deleted, because the boolean only says "this tenant has
 * *some* live workflow". That must never happen, so the menu now reads the server's per-slot
 * effective set (`actionSlots.ts` / `summary.actionSlots`) and the definition is not
 * consulted for it at all.
 *
 * They were removed rather than left in place because their only remaining callers were
 * their own tests, and dead production code with a live test is worse than no code: the
 * next reader cannot tell it is dead.
 *
 * What remains here is the genuinely definition-borne half — the graph launcher's config
 * flags, the key-art two-key rule, the minimap conditional — plus
 * {@link isActionPermitted}, which is still the fail-closed primitive for the boolean
 * `actions` map.
 *
 * `.ts`, not `.tsx`: pure functions only. Named `headerAffordances` rather than
 * `headerActions` because `HeaderActions.tsx` renders them — two modules differing
 * only in leading case are the same file on a case-insensitive filesystem, and TS
 * reports it as `TS1149`.
 */

import type { ContextSummary } from '../api';
import type { ViewDefinitionBody, ViewSectionDefinition } from './types';

/** The action key the "✎ Change key art" affordance is gated on. */
export const CHANGE_KEY_ART_ACTION_KEY = 'update';

/**
 * Read one server-evaluated action boolean, fail-closed.
 *
 * `=== true` rather than truthiness: an absent key, a `null`, or anything
 * non-boolean the server should never send all resolve to "not offered".
 */
export function isActionPermitted(summary: ContextSummary | undefined, key: string): boolean {
  return summary?.actions?.[key] === true;
}

/**
 * Whether the definition PLACES `⊞ Explore graph` as a header action.
 *
 * Both flags, and both default to `false` in the contract — which is an
 * annotation nothing applies, so an omitted flag arrives `undefined` and this
 * reads it as off. That matches the contract's stated default, so no separate
 * defaulting step is needed (unlike `breadcrumb`, whose annotation says `true`).
 *
 * The graph config carries PRESENTATION constraints only — never access
 * control — so there is deliberately no capability gate here.
 *
 * **Placement is necessary and no longer sufficient.** `HeaderActions` also requires
 * something that can honour the press — `ViewSurface.graphLaunch.available`, or an
 * explicit handler from the caller — because for a long time the button
 * rendered on this predicate alone and opened nothing. Both
 * launch points now read the same `available` flag, so the header action and the
 * `graph-launcher` section cannot disagree about whether a graph exists.
 */
export function shouldRenderGraphLauncher(body: ViewDefinitionBody | null | undefined): boolean {
  return body?.graph?.enabled === true && body?.graph?.launchPoints?.headerAction === true;
}

/**
 * Whether the "✎ Change key art" chip renders — the two-key rule.
 *
 * EXPERIENCE → Inline editing: an edit affordance appears "only where the
 * section's author toggle is on AND the caller's effective capability allows".
 * For the header the author toggle is `header.keyArt`; the capability is
 * `summary.actions.update`, since changing key art writes the entity.
 */
export function canChangeKeyArt(
  body: ViewDefinitionBody | null | undefined,
  summary: ContextSummary | undefined
): boolean {
  return body?.header?.keyArt === true && isActionPermitted(summary, CHANGE_KEY_ART_ACTION_KEY);
}

/**
 * The `map` section the minimap previews, or `null`.
 *
 * Takes the ALREADY-FILTERED visible sections (`visibleSections()`'s output), so
 * a `visible: false` map section cannot produce a minimap — it is not in the view
 * as rendered, and the minimap is a preview *of the rendered section*. First
 * occurrence wins, matching the id dedupe upstream.
 *
 * A rail-placed map counts: the minimap is a click-through to wherever that
 * section rendered, and `sectionAnchorId` addresses it either way.
 */
export function mapSectionFor(
  sections: readonly ViewSectionDefinition[]
): ViewSectionDefinition | null {
  return sections.find((section) => section.component === 'map') ?? null;
}
