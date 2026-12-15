/**
 * Resolved View Definition types — hand-mirrored from
 * `contracts/entity-view-definition/view-definition.schema.json`.
 *
 * Hand-written on purpose: there is no JSON-Schema→TS generator in this repo,
 * and the one thing that MUST not drift — the component key set — is pinned by
 * the conformance gate (`__tests__/registry.conformance.test.ts`) reading the
 * schema off disk. Everything else here is the shape the renderer consumes; the
 * server is the structural validator (`views_api` validates every write against
 * the closed schema), so the runtime treats a definition as well-formed and
 * degrades per section when it is not.
 *
 * Deliberately permissive where the schema is: `bindings` is an open object
 * (binding *resolution* is the semantic validator's job), and
 * reserved-not-evaluated fields (`visibilityRules`, action `confirmation` /
 * `parameterFormRef`) are typed so a future definition parses but are never
 * read by v1.
 */

/**
 * The closed v1 component catalog. MUST equal
 * `$defs.section.properties.component.enum` in the contract — asserted both
 * directions by the conformance gate.
 */
export type ViewComponentKey =
  | 'metadata-table'
  | 'field-group'
  | 'asset-gallery'
  | 'asset-table'
  | 'relationship-list'
  | 'relationship-table'
  | 'sequence-strip'
  | 'timeline'
  | 'hierarchy-cards'
  | 'map'
  | 'graph-launcher'
  | 'entity-graph'
  | 'help-block';

/** Page arrangement: identity rail + content region, or one stacked column. */
export type ViewArrangement = 'rail' | 'stacked';

/** Wire scope vocabulary. Store vocabulary never appears on the wire. */
export type ViewScope = 'platform' | 'tenant';

/** Resolution-ladder rung the resolution landed on. */
export type ViewRung = 'tenant' | 'platform' | 'fallback';

/**
 * Header configuration. The header is NOT a section — it is never placed.
 *
 * `keyArt` is the AUTHOR half of the two-key inline-editing rule (EXPERIENCE →
 * Inline editing): it gates the "✎ Change key art" affordance, not the image. The
 * identity image always renders, with the monogram as its floor — gating the
 * image on a flag whose contract default is `false` would make the
 * "title/subtitle/thumbnail pre-bind with zero header configuration" unreachable.
 *
 * `aspect` reuses the closed preset list from `ViewSectionStyle.aspect`. It was
 * added to the contract because the header had no aspect channel at
 * all, and the design system's Person rail is 4:5 while Episode/Location are 16/10 — a
 * difference the renderer must READ rather than hardcode per type.
 */
export interface ViewHeader {
  titleBinding?: string;
  subtitleBindings?: string[];
  thumbnailBinding?: string;
  badgeBindings?: string[];
  keyArt?: boolean;
  aspect?: '16:9' | '16:10' | '4:5' | '2:3';
  breadcrumb?: boolean;
  /**
   * How much of the header the identity image claims. `compact` (the contract default)
   * is the 190px stacked-header photo; `feature` makes the stacked header's identity
   * media a block of roughly half the header width — the Interview page's primary
   * video, cued to the interview's start. Read by `StackedHeader` only; the rail's
   * width is fixed by design.
   */
  mediaSize?: 'compact' | 'feature';
}

/** A content-region group sections can be placed into. Treated as ORDERED. */
export interface ViewGroup {
  id: string;
  label: string;
  /** Short label for the group jump chip; the chip renders `chipLabel ?? label`. */
  chipLabel?: string;
}

/** Placed in the identity rail. */
export interface ViewRailPlacement {
  rail: true;
}

/** Placed in a group zone in the content region. */
export interface ViewGroupPlacement {
  /**
   * Target group id. **Optional**: a section may state a `zone` or
   * `span` with no group, which places it in the page-level zone grid a GROUPLESS
   * view renders — `ContentRegion`'s `renderZoneRows(ungrouped)` path. That path
   * was built and tested from the start and was unreachable from authored content,
   * because the contract's `oneOf` required `group` on this branch; the Location
   * reference composition (which declares no groups and assigns zones A and B) was
   * therefore inexpressible. The relaxed branch requires at least one property, so
   * `{}` is still invalid.
   */
  group?: string;
  zone?: 'a' | 'b';
  span?: 1 | 2;
}

/**
 * Where a section renders. Interpreted by `layout.ts`: `{rail}` OR
 * `{group?, zone?, span?}`, never both — the content-region branch declares no
 * `rail` property and is closed, so `oneOf`'s exactly-one rule still holds. A
 * `{rail}` placement in a `stacked` view is inert but persisted, and a `group`
 * naming an undeclared group is tolerated — neither is dropped.
 */
export type ViewPlacement = ViewRailPlacement | ViewGroupPlacement;

/** Relationship rendering profile for relationship-driven components. */
export interface ViewRelationshipProfile {
  relationshipType: string;
  renderer?:
    | 'list'
    | 'table'
    | 'cards'
    | 'chips'
    | 'sequence-strip'
    | 'timeline'
    | 'map-linked-cards'
    // A story's parts in time order, and its possibly-same-story proposals (decision S9).
    | 'parts'
    | 'proposals';
  /**
   * Restrict the section to rows whose counterpart is one of these entity types.
   * Threaded to the section route as `counterpartTypes`; absent means no filter.
   */
  counterpartTypes?: string[];
  targetFields?: string[];
  edgeFields?: string[];
  sort?: { field: string; direction?: 'asc' | 'desc' };
  /** Rows per page (default 25, max 100). */
  pageSize?: number;
  /** Rows shown in the collapsed preview (semantic rule: ≤ pageSize). */
  previewSize?: number;
  /**
   * One further hop: the rows become the edges of
   * `via.relationshipType`, followed in `via.direction` from each counterpart of the first
   * hop. A narrative scene's "Shot at" is `represents` (incoming) via `uses-location`
   * (outgoing). `counterpartTypes` and `edgeFields` then describe the SECOND hop — the
   * rows the section actually shows.
   */
  via?: ViewRelationshipVia;
}

/** The second hop of a relationship profile. Direction is explicit: nothing derives it. */
export interface ViewRelationshipVia {
  relationshipType: string;
  direction: 'incoming' | 'outgoing';
}

/**
 * The `map` box presets: a rail minimap, a content card,
 * a page-width hero. Closed on purpose — no raw dimension is authorable, and the
 * literal classes each one maps to live in `support/mapSize.ts`.
 */
export type ViewMapSize = 'compact' | 'standard' | 'hero';

/**
 * Design-system presets ONLY. The closed shape IS the enforcement —
 * no property here can carry a raw style value.
 *
 * Every member here is read: `density` by `densityOf`, `aspect` by
 * `assetAspectClass`, `span` by `layout.ts`, `size` by `mapSizeOf` (`map` only — the
 * server reports it as inert configuration, ENTITYVIEW-012, on any other component).
 * A `variant` free-text member was
 * removed for failing exactly that test — its schema description claimed
 * semantic-stage registry validation, and there was no registry, no rule and no
 * reader. A free-form string inside the object whose closed shape IS the
 * no-raw-styles enforcement was a hole in the invariant it exists for.
 * `backend/tests/entities/domain/test_contract_matches_its_readers.py` now fails
 * on any preset declared without a reader.
 */
export interface ViewSectionStyle {
  density?: 'compact' | 'comfortable';
  aspect?: '16:9' | '16:10' | '4:5' | '2:3';
  span?: 1 | 2;
  size?: ViewMapSize;
}

/** help-block content (help-block sections only). */
export interface ViewHelpText {
  title?: string;
  body: string;
}

/** One configured saved-filter chip for an asset section. */
export interface ViewSavedFilter {
  label: string;
  assetType?: string;
  predicate: { field: string; value?: unknown };
}

/** One section of a resolved view. `id` is the stable addressing handle. */
export interface ViewSectionDefinition {
  id: string;
  /**
   * Typed as `string`, not `ViewComponentKey`: a definition CAN name a
   * component this build's registry does not know (a newer platform definition
   * against an older bundle). That is precisely the degraded-state path, so
   * the type must admit it instead of lying.
   */
  component: string;
  label?: string;
  visible?: boolean;
  placement?: ViewPlacement;
  /** Permissive by contract — binding resolution is the semantic validator's. */
  bindings?: Record<string, unknown>;
  relationshipProfile?: ViewRelationshipProfile;
  style?: ViewSectionStyle;
  /**
   * Whether this section joins the page's LINKED group — sections bound to the same
   * `(relationshipType, direction)` share hover, period brushing and map panning
   * (`linking/`). The contract's `default: true` is an annotation no validator applies,
   * so it is defaulted IN CODE by `isLinkingEnabled`: only an authored `false` opts out.
   */
  linking?: boolean;
  inlineEditing?: boolean;
  helpText?: ViewHelpText;
  savedFilters?: ViewSavedFilter[];
  /** RESERVED — never evaluated in v1. */
  visibilityRules?: Record<string, unknown>[];
}

/** Graph Modal configuration (presentation constraints only). */
export interface ViewGraphConfig {
  enabled?: boolean;
  defaultDepth?: number;
  allowedDepths?: number[];
  relationshipTypeAllowList?: string[];
  launchPoints?: { headerAction?: boolean; launcherSection?: boolean };
}

/** An action slot. v1 `actionType` is workflow-trigger only. */
export interface ViewActionSlot {
  placement: 'header' | 'section' | 'row' | 'selection' | 'relationship-contextual';
  actionType: 'workflow-trigger';
  workflowId: string;
  label?: string;
  sectionId?: string;
  /** RESERVED — never evaluated in v1. */
  visibilityRules?: Record<string, unknown>[];
  /** RESERVED — never evaluated in v1. */
  confirmation?: Record<string, unknown>;
  /** RESERVED — never evaluated in v1. */
  parameterFormRef?: string;
}

/** The View Definition document body (`body` on the resolve response). */
export interface ViewDefinitionBody {
  schemaVersion: string;
  entityTypeId: string;
  scope?: ViewScope;
  arrangement?: ViewArrangement;
  header?: ViewHeader;
  groups?: ViewGroup[];
  sections?: ViewSectionDefinition[];
  graph?: ViewGraphConfig;
  actions?: ViewActionSlot[];
}

/**
 * `GET entity-views/resolve?entityType={id}` — the resolution-ladder response.
 *
 * NEVER a 404 on view absence: the fallback rung is an HTTP 200 with
 * `body`/`scope`/`version` explicitly null, which is the Generic
 * Fallback View signal the renderer keys off.
 */
export interface ResolvedView {
  entityType: string;
  scope: ViewScope | null;
  version: number | null;
  rung: ViewRung;
  body: ViewDefinitionBody | null;
}
