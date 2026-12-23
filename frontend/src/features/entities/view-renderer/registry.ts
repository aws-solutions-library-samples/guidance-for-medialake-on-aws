/**
 * THE component registry — the one place a View Definition's `component`
 * value becomes a React component.
 *
 * The registry's key set IS the contract: it must equal
 * `$defs.section.properties.component.enum` in
 * `contracts/entity-view-definition/view-definition.schema.json`, asserted BOTH
 * directions by `__tests__/registry.conformance.test.ts` (a missing key and an
 * extra key both fail). That is why all 12 keys were registered here up front
 * even though the real section components arrived later: keys never
 * change, so the gate keeps passing while implementations are swapped in one at a
 * time.
 *
 * Every remaining value is `SectionStub` — a labelled "not built yet" placeholder
 * inside the section frame. Visibly unfinished, never blank, never an error.
 * Replacing one is a single line here plus the component.
 *
 * **The first two swapped were** `metadata-table` and `field-group`. **Then four more:**
 * `relationship-list`, `relationship-table`, `sequence-strip` and `hierarchy-cards`. **Then
 * `asset-gallery` and `asset-table`.** **Then the last four:** `timeline`,
 * `map`, `graph-launcher` and `help-block`. The gate compares key SETS in both
 * directions, so swapping a VALUE cannot move it — which is precisely the property that
 * let the twelve keys be filled in one story at a time.
 *
 * ## `SectionStub` has no registered value any more, and is deliberately KEPT
 *
 * No entry points at it now, and `__tests__/registry.conformance.test.ts`
 * asserts that — so a future story cannot leave a placeholder shipped by accident. It is
 * not deleted, for a reason that outlives this epic: a 13th component enum member has
 * to be registered the moment the contract admits it (the gate compares key sets in
 * both directions, so a missing key fails the build), and `SectionStub` is the one
 * honest value to register it with while its component is being built. Deleting it would
 * leave the next author choosing between an unregistered key and a fabricated
 * component. `MissingComponentSection` is a different state — a key this BUILD does not
 * know — and cannot serve that purpose.
 *
 * `.ts`, not `.tsx`: the JSX lives in `SectionPlaceholders.tsx`, and a `.tsx`
 * module that exports no components trips `react-refresh/only-export-components`
 * once per export.
 */

import { MissingComponentSection } from './SectionPlaceholders';
import { AssetGallerySection } from './assets/AssetGallerySection';
import { AssetTableSection } from './assets/AssetTableSection';
import { FactsStripSection } from './metadata/FactsStripSection';
import { FieldGroupSection } from './metadata/FieldGroupSection';
import { MetadataTableSection } from './metadata/MetadataTableSection';
import { HierarchyCardsSection } from './relationships/HierarchyCardsSection';
import { RelationshipListSection } from './relationships/RelationshipListSection';
import { RelationshipTableSection } from './relationships/RelationshipTableSection';
import { SegmentBarSection } from './relationships/SegmentBarSection';
import { SequenceStripSection } from './relationships/SequenceStripSection';
import { EntityGraphSection } from './graph/EntityGraphSection';
import { GraphLauncherSection } from './support/GraphLauncherSection';
import { HelpBlockSection } from './support/HelpBlockSection';
import { MapSection } from './support/MapSection';
import { TimelineSection } from './support/TimelineSection';
import type { ViewComponent } from './componentContract';
import type { ViewComponentKey } from './types';

export type { ViewComponent, ViewComponentProps } from './componentContract';

/**
 * THE registry. Keys MUST equal the contract's component enum, both directions.
 *
 * Ordered exactly as the contract enumerates them so a diff against the schema
 * reads top-to-bottom.
 */
export const COMPONENT_REGISTRY: Record<ViewComponentKey, ViewComponent> = {
  // Real components. Both go through `MetadataCard`; the difference
  // is which fields they hand it (see `metadata/metadataSectionModel.ts`).
  'metadata-table': MetadataTableSection,
  'field-group': FieldGroupSection,
  // A compact, read-only row of up to six key facts; same bindings as `field-group`.
  'facts-strip': FactsStripSection,
  // The asset sections. Both go through `useAssetSection`; the difference
  // is a tile grid versus a semantic `<table>` (see `assets/assetSectionModel.ts`).
  'asset-gallery': AssetGallerySection,
  'asset-table': AssetTableSection,
  // The relationship sections. `relationship-list` also serves the
  // `cards` / `chips` / `map-linked-cards` renderer values, and a story's `parts` and
  // `proposals`.
  'relationship-list': RelationshipListSection,
  'relationship-table': RelationshipTableSection,
  'sequence-strip': SequenceStripSection,
  // The support sections. `timeline` here is the COMPONENT key: a
  // `renderer: 'timeline'` on a `relationship-list` section is a different, already
  // shipped path (`rendererOf` degrades it to the list with one logged warning), and the
  // two are deliberately not unified.
  timeline: TimelineSection,
  // WHEN things happen: one track per counterpart, each link a segment on one time bar.
  'segment-bar': SegmentBarSection,
  'hierarchy-cards': HierarchyCardsSection,
  map: MapSection,
  'graph-launcher': GraphLauncherSection,
  // The INLINE neighbourhood surface — the related entities as a table OR a graph,
  // behind one toggle. `graph-launcher` opens the same surface in a modal; a view may
  // carry either or both, and neither implies the other.
  'entity-graph': EntityGraphSection,
  'help-block': HelpBlockSection,
};

/** The registered keys — the conformance gate's left-hand side. */
export const COMPONENT_KEYS = Object.keys(COMPONENT_REGISTRY) as ViewComponentKey[];

/** Whether a definition's `component` value has a registry entry. */
export function isRegisteredComponent(component: string): component is ViewComponentKey {
  return Object.prototype.hasOwnProperty.call(COMPONENT_REGISTRY, component);
}

/**
 * Resolve a `component` value to a component. An unknown key resolves to the
 * degraded state rather than `undefined`, so no caller can render blank.
 */
export function resolveComponent(component: string): ViewComponent {
  return isRegisteredComponent(component) ? COMPONENT_REGISTRY[component] : MissingComponentSection;
}
