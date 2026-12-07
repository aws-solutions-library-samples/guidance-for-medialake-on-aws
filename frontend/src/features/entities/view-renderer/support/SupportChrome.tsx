/**
 * The two dashed blocks all four support sections share.
 *
 * Role two of the split (model → chrome → thin key components).
 * There are **SEVEN** call sites inside this story, which is what justifies one
 * component rather than seven copies of a class string and a two-paragraph shape:
 *
 * | Section | {@link SupportGapBlock} | {@link SupportEmptyBlock} |
 * |---|---|---|
 * | `timeline` | no bound fields | bound, settled, no dates |
 * | `map` | bound fields, none geo-classified | no coordinate resolved |
 * | `graph-launcher` | not placed by the definition | the strip, in both surface states |
 * | `help-block` | no `helpText`, or a blank body | — |
 *
 * The map's **tile placeholder is NOT one of them**, though this doc counted it: it is
 * an inline `<span>` over `TILE_GROUND`, which composes the same dashed SHAPE over
 * `--ev-marker-ground` rather than `--surface-bg`, deliberately and for the reason
 * Decision 7 gives. So the extraction is better justified than the miscount claimed,
 * not worse.
 *
 * ## Why this is NOT an extraction of `RelationshipEmpty` / `AssetEmpty`
 *
 * The AC names "the dashed empty-state block (capability-gated CTA)" as a component,
 * and it already exists twice: `RelationshipEmpty` **with** the gated CTA
 * (`summary.actions.link`, fail-closed, through `ViewSurfaceContext`) and
 * `AssetEmpty` / `AssetFilteredEmpty` deliberately CTA-less because no correct opener
 * exists. Neither is folded into this one, for two reasons that both have to hold:
 *
 * 1. **the CTA half is already correct where it lives**, and a shared component would
 *    have to take both stories' copy-key sets as props — which is how a shared
 *    component becomes a switch, the argument already made about
 *    `AssetChrome`/`RelationshipChrome`;
 * 2. **no 1.15 state has a correct capability-gated CTA.** A timeline cannot offer
 *    "add a date" (there is no such write surface), the map cannot offer "set a
 *    coordinate" (the field does not exist yet, so there is nothing to write into), and
 *    the graph launcher's button is not capability-gated at all — the graph block is
 *    presentation-only. Building the gated variant here would mean building
 *    the gate with nothing behind it.
 *
 * So {@link SupportEmptyBlock} takes an optional `children` slot for the one
 * affordance this story does have (the launcher's button) and offers no capability
 * gate of its own.
 *
 * `ViewSection.tsx` owns the `<section>`, the focusable `<h2>`, the `aria-label`,
 * per-section telemetry and the `FeatureErrorBoundary`. **Nothing in this file renders
 * a second `<section>` or `<h2>`** — a support card's own title is a `<p>`, matching
 * `RelationshipUnbound` and `AssetEmpty`.
 *
 * Only components are exported here, and the two class registers live in
 * `../emptyBlocks.ts` — not because a `.tsx` module cannot export a `const`
 * (`allowConstantExport: true` makes that free), but because three chrome modules in
 * three feature folders consume them and none of the three owns the register.
 */

import type { ReactNode } from 'react';
import { AUTHORING_GAP_CLASS, DESIGNED_EMPTY_CLASS } from '../emptyBlocks';

/**
 * The DESIGNED-EMPTY block: centred, dashed, radius 12, pad 22×16.
 *
 * "This is configured, and the honest answer is nothing." Micro text binds
 * `text-ev-micro-muted`, never `text-text-tertiary`, which fails AA below `text-xs` in
 * 16 of 28 theme × mode combos.
 */
export function SupportEmptyBlock({
  testId,
  title,
  description,
  children,
}: {
  testId: string;
  title: string;
  /** Author/metadata-independent copy. Plain text children — escaped. */
  description: string;
  /** An affordance under the copy, when the state genuinely has one. */
  children?: ReactNode;
}) {
  return (
    <div className={DESIGNED_EMPTY_CLASS} data-testid={testId}>
      <p className="text-[11.5px] font-extrabold text-text-secondary">{title}</p>
      <p className="mt-1 text-[11px] text-ev-micro-muted">{description}</p>
      {children ? <div className="mt-2">{children}</div> : null}
    </div>
  );
}

/**
 * The AUTHORING-GAP block: left-aligned, dashed, radius 8, pad 16.
 *
 * "Nobody configured this yet." Same register as `RelationshipUnbound` and
 * `SectionPlaceholders`, so the three read as one class of problem.
 */
export function SupportGapBlock({
  testId,
  title,
  description,
}: {
  testId: string;
  title: string;
  description: string;
}) {
  return (
    <div className={AUTHORING_GAP_CLASS} data-testid={testId}>
      <p className="text-xs font-medium text-text-secondary">{title}</p>
      <p className="mt-1 text-micro-1 text-ev-micro-muted">{description}</p>
    </div>
  );
}
