/**
 * Ancestry → breadcrumb: which chain, in which order, with which crumbs.
 *
 * ## The undecidable bit, decided
 *
 * `summary.ancestry` is an ARRAY — one entry per hierarchy-contract relationship
 * type that has at least one parent edge from the page entity — keyed only by
 * `relationshipType`, with **no primacy signal**. The documented determinism
 * rule ("oldest edge wins, relationshipId tiebreak") governs multiple *parents
 * within* one chain, which is implemented server-side. It says nothing
 * about which hierarchy *type* to render when an entity sits in several.
 *
 * **Decision: the LONGEST chain wins; ties break lexicographically by
 * `relationshipType`.** The breadcrumb answers "where am I in the hierarchy", so
 * the deepest trail is the most informative, and both halves are deterministic
 * from the payload alone — no server change, no new field, and the same input
 * always produces the same crumb row. Recorded beside the parent rule as the
 * *chain*-selection rule: the parent rule picks within a chain, this picks
 * between chains.
 *
 * The array order is deliberately NOT used as the tiebreak. The server builds it
 * by iterating the tenant's hierarchy relationship types, so its order is a
 * projection-scan artifact that a new relationship type can silently permute —
 * a breadcrumb that changes because an unrelated type was published would be a
 * mystery, and lexicographic order cannot do that.
 *
 * `.ts`, not `.tsx`: pure functions only.
 */

import type { ContextSummary, ContextSummaryAncestry } from '../api';

/**
 * Lifted from `asset-detail`'s Breadcrumb: keep one crumb from swallowing the row.
 *
 * A single ellipsis character, not `text-overflow: ellipsis`, because these crumbs
 * wrap rather than sitting in one fixed-width line box — CSS truncation needs a
 * constrained box and this row has none. Lives here rather than beside the
 * component because a `.tsx` module exporting a non-component costs one
 * `react-refresh/only-export-components` warning against a zero-headroom budget.
 */
export function truncateCrumb(text: string, max = 28): string {
  return text.length > max ? `${text.slice(0, max - 1)}\u2026` : text;
}

/** One rendered crumb. `entityId === null` marks the non-interactive ellipsis. */
export interface AncestryCrumb {
  /** React key. Stable per position, since ids can repeat across a truncation. */
  key: string;
  entityId: string | null;
  /** Display text. Never null — a null title resolves to an i18n fallback. */
  label: string;
  entityTypeId: string | null;
  /** True when the crumb must NOT be a link (tombstone, ellipsis, or current). */
  isPlain: boolean;
  /** True for the page entity itself — the `aria-current="page"` crumb. */
  isCurrent: boolean;
  /** True for the leading "…" standing in for the chain the walk cut off. */
  isEllipsis: boolean;
  /** True when the target row is missing or soft-deleted. */
  isTombstone: boolean;
}

/**
 * The ancestry chain to render, or `null` when there is nothing to render.
 *
 * `null` for an empty `ancestry` array AND for one whose every chain is empty —
 * "missing relation → no breadcrumb", which means no breadcrumb at all
 * rather than a one-crumb trail of the current entity talking to itself.
 */
export function selectAncestryChain(
  ancestry: readonly ContextSummaryAncestry[] | undefined
): ContextSummaryAncestry | null {
  let best: ContextSummaryAncestry | null = null;
  for (const candidate of ancestry ?? []) {
    if (candidate.chain.length === 0) continue;
    if (best === null) {
      best = candidate;
      continue;
    }
    if (candidate.chain.length > best.chain.length) {
      best = candidate;
      continue;
    }
    if (
      candidate.chain.length === best.chain.length &&
      candidate.relationshipType < best.relationshipType
    ) {
      best = candidate;
    }
  }
  return best;
}

/**
 * Build the crumb row for a page.
 *
 * - The chain arrives **nearest parent first** (contract: "parents upward,
 *   nearest first"), and a breadcrumb reads root-first, so it is REVERSED.
 * - `truncated: true` prepends a non-interactive `…` — the walk hit the depth cap
 *   with more parents above, or detected a cycle. Both set the same flag, and both
 *   mean "there is more above this that is not shown".
 * - `title: null` becomes `untitledLabel`, never a blank crumb.
 * - `tombstone: true` still RENDERS (the edge is truth) but is never a link — a
 *   live link into a 404 is the platform tombstone rule's one prohibition.
 * - The page entity is the last crumb, plain, `aria-current="page"`.
 *
 * Returns `[]` when there is no chain, so the caller renders nothing.
 */
export function buildAncestryCrumbs(
  summary: ContextSummary | undefined,
  currentTitle: string,
  currentEntityTypeId: string | null,
  untitledLabel: string
): AncestryCrumb[] {
  const chain = selectAncestryChain(summary?.ancestry);
  if (chain === null) return [];

  const crumbs: AncestryCrumb[] = [];
  if (chain.truncated) {
    crumbs.push({
      key: 'ellipsis',
      entityId: null,
      // Not an i18n string: a horizontal ellipsis is punctuation, and it is
      // `aria-hidden` at the component boundary because "…" read aloud is noise.
      label: '\u2026',
      entityTypeId: null,
      isPlain: true,
      isCurrent: false,
      isEllipsis: true,
      isTombstone: false,
    });
  }

  // Nearest-first → root-first.
  const ordered = [...chain.chain].reverse();
  ordered.forEach((node, index) => {
    crumbs.push({
      key: `${node.entityId}-${index}`,
      entityId: node.entityId,
      label: node.title?.trim() || untitledLabel,
      entityTypeId: node.entityTypeId,
      isPlain: node.tombstone,
      isCurrent: false,
      isEllipsis: false,
      isTombstone: node.tombstone,
    });
  });

  crumbs.push({
    key: 'current',
    entityId: summary?.entityId ?? null,
    label: currentTitle,
    entityTypeId: currentEntityTypeId,
    isPlain: true,
    isCurrent: true,
    isEllipsis: false,
    isTombstone: false,
  });

  return crumbs;
}
