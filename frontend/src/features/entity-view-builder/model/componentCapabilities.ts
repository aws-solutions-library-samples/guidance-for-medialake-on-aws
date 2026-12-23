/**
 * What each component actually consumes — the inspector's copy of the contract table.
 *
 * The server keeps `COMPONENT_CONTRACTS`, which is the authority: it decides whether a
 * binding key is declared (`ENTITYVIEW-029`) and whether a `relationshipProfile` is inert
 * (`ENTITYVIEW-012`). This module is the same knowledge shaped for the question the
 * inspector asks — "does this component read anything I could offer a control for?" —
 * because a form that offers a control nothing reads is a dead affordance, and one that
 * omits a control something does read is a hole.
 *
 * A `.ts` module rather than exports beside the components: a non-component export from a
 * `.tsx` file costs a `react-refresh/only-export-components` warning each, against a
 * warning budget this repo keeps at zero headroom. Same reason `dropTargets.ts` exists.
 */

import type { ViewSectionStyle } from '@/features/entities/view-renderer';

/** The four aspect presets the contract offers, in the order the schema lists them. */
export const ASPECT_PRESETS: readonly NonNullable<ViewSectionStyle['aspect']>[] = [
  '16:9',
  '16:10',
  '4:5',
  '2:3',
];

/** Components that declare a metadata `namespace` binding. */
export const NAMESPACE_COMPONENTS: ReadonlySet<string> = new Set([
  'metadata-table',
  'field-group',
  'facts-strip',
]);

/** Components that declare a `fields` binding. */
export const FIELD_COMPONENTS: ReadonlySet<string> = new Set([
  'field-group',
  'facts-strip',
  'timeline',
  'map',
]);

/** Asset-scoped components — they declare `assetType` and read `savedFilters`. */
export const ASSET_SECTION_COMPONENTS: ReadonlySet<string> = new Set([
  'asset-gallery',
  'asset-table',
]);

/**
 * Components that render discrete ROWS — the only place a `row` action slot is legal.
 *
 * Mirrors the server's `ComponentContract.offers_rows`, which is the authority
 * (`ENTITYVIEW-039` refuses a `row` slot anywhere else at publish). Literally the two TABLE
 * components: a "row" is the table row the UX contract puts the per-row `⋯` overflow in, and
 * `asset-gallery` / `relationship-list` / `sequence-strip` repeat items with a counterpart id
 * but have no row container.
 *
 * This set exists so the inspector cannot AUTHOR a slot the publish gate will refuse.
 * Duplicated knowledge, deliberately — same trade this whole module makes — and the
 * divergence risk is bounded in the safe direction: if the server WIDENS `offers_rows` and
 * this set lags, an author is offered less than they could have, not a body that fails to
 * publish.
 */
export const ROW_SECTION_COMPONENTS: ReadonlySet<string> = new Set([
  'asset-table',
  'relationship-table',
]);

/**
 * The action-slot placements an author may add to one section.
 *
 * `section` is always legal — every component sits in the section frame, which is where the
 * section toolbar renders. `row` needs {@link ROW_SECTION_COMPONENTS} (ENTITYVIEW-039) and
 * `selection` needs {@link ASSET_SECTION_COMPONENTS} (ENTITYVIEW-017).
 *
 * Returned in the order the UX contract lists the placements, which is also the order they
 * appear on screen.
 */
export function authorablePlacementsFor(
  component: string
): readonly ('section' | 'row' | 'selection')[] {
  const out: ('section' | 'row' | 'selection')[] = ['section'];
  if (ROW_SECTION_COMPONENTS.has(component)) out.push('row');
  if (ASSET_SECTION_COMPONENTS.has(component)) out.push('selection');
  return out;
}

/** Components that declare a `direction` binding override. */
export const DIRECTION_COMPONENTS: ReadonlySet<string> = new Set([
  'relationship-list',
  'relationship-table',
  'sequence-strip',
  'segment-bar',
]);

/**
 * Components that read `bindings.startField` / `bindings.endField` — the edge fields holding
 * a link's time range. The segment bar only; `ComponentContract.opaque_bindings` on the
 * server declares them for it and nothing else.
 */
export const SEGMENT_COMPONENTS: ReadonlySet<string> = new Set(['segment-bar']);

/** The edge fields a segment bar reads a range from when none is bound. */
export const SEGMENT_FIELD_DEFAULTS = { startField: 'startTime', endField: 'endTime' } as const;

/** The most facts a `facts-strip` draws (`MAX_FACTS` in the renderer's metadata model). */
export const MAX_FACTS_SHOWN = 6;

/** Components whose contract says they read `relationshipProfile`. */
export const PROFILE_COMPONENTS: ReadonlySet<string> = new Set([
  'relationship-list',
  'relationship-table',
  'sequence-strip',
  'segment-bar',
  'hierarchy-cards',
  // A map plots a relationship's located counterparts and a
  // timeline draws its edges as bars — `consumes_relationship_profile` on both server-side,
  // so a profile on either is a SOURCE, no longer inert configuration (ENTITYVIEW-012).
  'map',
  'timeline',
]);

/**
 * The components with TWO data sources — their own `fields` AND a relationship profile.
 *
 * The inspector names the two apart ("Own fields" / "Related entities"), because on these
 * components a field list and a profile are alternatives an author chooses between (or
 * combines), not a binding and its configuration.
 */
export const DUAL_SOURCE_COMPONENTS: ReadonlySet<string> = new Set(['map', 'timeline']);

/**
 * Components that read `style.size` (`compact | standard | hero`) — the map only, mirroring
 * the server's `consumes_size_preset`. Anywhere else the preset is inert configuration
 * (ENTITYVIEW-012), so it is not offered anywhere else.
 */
export const SIZE_COMPONENTS: ReadonlySet<string> = new Set(['map']);

/**
 * Components on the section LINK BUS — the ones whose renderer publishes or
 * subscribes, and so the only ones a `linking` toggle has an effect on.
 *
 * Narrower than {@link PROFILE_COMPONENTS} on purpose: `sequence-strip` and
 * `hierarchy-cards` read a profile but draw neighbours and ancestors, not a set of
 * counterparts another section could highlight, and neither is wired to the bus — a
 * toggle there would be a control nothing reads.
 */
export const LINKABLE_COMPONENTS: ReadonlySet<string> = new Set([
  'relationship-list',
  'relationship-table',
  'timeline',
  'map',
]);

/**
 * Components that read `inlineEditing`.
 *
 * The metadata renderers only. There is no inert-config rule for it, so
 * `inlineEditing: true` on a gallery validates clean and does nothing — which is exactly
 * why the toggle must not be offered there.
 */
export const EDITABLE_COMPONENTS: ReadonlySet<string> = new Set(['metadata-table', 'field-group']);

/**
 * Components that drop EMPTY fields or table columns inside themselves
 * (`hideEmptyFields`). Mirrors `honours_hide_empty_fields` in the backend's
 * `COMPONENT_CONTRACTS`: anywhere else the flag is inert configuration (ENTITYVIEW-012),
 * so the inspector does not offer it.
 */
export const HIDE_EMPTY_FIELDS_COMPONENTS: ReadonlySet<string> = new Set([
  'metadata-table',
  'field-group',
  'relationship-list',
  'relationship-table',
  'asset-table',
]);

/**
 * Components that report "nothing to show" so the page can drop the whole section
 * (`hideWhenEmpty`). Mirrors `honours_hide_when_empty` in the backend's contract table.
 */
export const HIDE_WHEN_EMPTY_COMPONENTS: ReadonlySet<string> = new Set([
  'metadata-table',
  'field-group',
  'facts-strip',
  'relationship-list',
  'relationship-table',
  'segment-bar',
  'asset-gallery',
  'asset-table',
]);

/** `metadata-table` may narrow the namespace to chosen fields (`bindings.fields`). */
export const NAMESPACE_FIELD_PICKER_COMPONENTS: ReadonlySet<string> = new Set(['metadata-table']);

/** Components that read `style.aspect` (`assetAspectClass` is asset-only). */
export const ASPECT_COMPONENTS: ReadonlySet<string> = ASSET_SECTION_COMPONENTS;

/** The only component whose contract admits `helpText` (structurally fenced by `if/then`). */
export const HELP_TEXT_COMPONENTS: ReadonlySet<string> = new Set(['help-block']);

/**
 * The `assetType` values an asset section can actually OPEN on.
 *
 * `ASSET_WIRE_TYPES` is the nine-member wire enum the schema admits, but
 * `initialAssetTypeChip` resolves a pinned type through `ASSET_TYPE_CHIPS` and falls back
 * to `all` — with a logged warning — for anything without a fixed chip. So `caption`,
 * `project`, `model`, `archive` and `other` are schema-legal and INERT: the section opens
 * on every type regardless. Offering them would be four options that quietly do the same
 * thing as leaving the binding unset.
 */
export const ASSET_CHIP_TYPES: readonly string[] = ['video', 'audio', 'image', 'document'];

/** Whether a component declares any binding at all. */
export function hasBindings(component: string): boolean {
  return (
    NAMESPACE_COMPONENTS.has(component) ||
    FIELD_COMPONENTS.has(component) ||
    ASSET_SECTION_COMPONENTS.has(component) ||
    DIRECTION_COMPONENTS.has(component) ||
    SEGMENT_COMPONENTS.has(component)
  );
}

/** Whether a component reads a relationship profile. */
export function readsRelationshipProfile(component: string): boolean {
  return PROFILE_COMPONENTS.has(component);
}

/**
 * The relationship type each story renderer reads, as the server's `ENTITYVIEW-046` rule
 * enforces it: `parts` on `part-of-story` only, `proposals` on `possibly-same-story`
 * only (decision S9). The inspector offers either only on its type, so the builder
 * cannot author a definition the server refuses.
 */
export const STORY_RENDERER_RELATIONSHIP_TYPES: Readonly<Record<'parts' | 'proposals', string>> = {
  parts: 'part-of-story',
  proposals: 'possibly-same-story',
};

/** Whether `renderer` is a story renderer bound to a type other than its own. */
export function storyRendererMismatch(
  renderer: string | undefined,
  relationshipType: string | undefined
): boolean {
  if (renderer !== 'parts' && renderer !== 'proposals') return false;
  return STORY_RENDERER_RELATIONSHIP_TYPES[renderer] !== relationshipType;
}

/** Whether a component reads `style.size`. */
export function readsSize(component: string): boolean {
  return SIZE_COMPONENTS.has(component);
}

/** Whether a component has both an own-fields and a relationship source. */
export function hasDualSources(component: string): boolean {
  return DUAL_SOURCE_COMPONENTS.has(component);
}

/** Whether a component joins the section link bus (and so reads `linking`). */
export function readsLinking(component: string): boolean {
  return LINKABLE_COMPONENTS.has(component);
}

/** Whether a component reads `helpText`. */
export function readsHelpText(component: string): boolean {
  return HELP_TEXT_COMPONENTS.has(component);
}

/**
 * Whether `style.density` reaches a reader — which depends on the RENDERER, not just the
 * component.
 *
 * `hierarchy-cards` always draws cards, so it always reads one. `relationship-list` reads
 * `densityOf` in its CARDS branch only, and `rendererOf` degrades everything except
 * `cards` / `map-linked-cards` to the list — so on the default (absent) renderer the
 * preset is inert. Gating on the component alone offered a live-looking control that did
 * nothing on the most common configuration in the feature.
 */
export function readsDensity(component: string, renderer: string | undefined): boolean {
  if (component === 'hierarchy-cards') return true;
  if (component !== 'relationship-list') return false;
  return renderer === 'cards' || renderer === 'map-linked-cards';
}

/** Whether any style preset has an effect on this component as currently configured. */
export function hasStylePresets(component: string, renderer: string | undefined): boolean {
  return (
    ASPECT_COMPONENTS.has(component) || readsDensity(component, renderer) || readsSize(component)
  );
}
