/**
 * Mention contract & token types.
 *
 * These types model the Schema Service **capabilities contract** (the
 * INTRINSIC `GET schemas/capabilities` document — no `?effective`, since
 * mentions are not an authorization surface) and the composer's
 * in-flight mention tokens.
 *
 * The document shape mirrors the draft payload. It is a
 * superset of the asset-detail capabilities types (adds `resolver`,
 * `pluralDisplayName`, `defaultKeyPolicy`, and the `grammar` block); the chat
 * feature owns its own copy rather than importing across features (AGENTS.md
 * frontend rule — no cross-feature imports).
 */

/** Per-key capability tuple (structural only — never carries field values). */
export interface CapabilityKey {
  /** Declared match strategies for this key (metadata only, no behavior). */
  match?: string[];
  editable?: boolean;
  /** Only `searchable=true` keys are offered for live value autocomplete. */
  searchable?: boolean;
  filterable?: boolean;
  sortable?: boolean;
  type?: string;
}

/** Which API resolves a type, so consumers never hardcode routing. */
export interface ResolverSpec {
  /** Logical service name (informational; routing derives from the template). */
  service?: string;
  /**
   * Endpoint template with `{type}`/`{key}`/`{value}` placeholders, e.g.
   * `entities?type=person&{key}={value}` or `search?type=asset&{key}={value}`.
   * A `null`/absent resolver marks a dormant type (not resolvable, not
   * selectable).
   */
  endpointTemplate?: string | null;
}

/** One resolvable-type block from the capabilities document. */
export interface ResolvableTypeEntry {
  /** `entityType` (grouped as entity types) or `resourceFamily` (resources). */
  kind?: 'entityType' | 'resourceFamily' | string;
  displayName?: string;
  pluralDisplayName?: string;
  /** Field whose value labels a resolved chip. */
  displayField?: string;
  /** Ordered fallback keys tried first-match-wins when a mention omits its key. */
  defaultKeyPolicy?: string[];
  resolver?: ResolverSpec | null;
  keys?: Record<string, CapabilityKey>;
  /** Deprecated types are listed read-only (flagged, not selectable). */
  deprecated?: boolean;
  /** Dormant types (e.g. `collection`, `resolver=null`) are listed, not selectable. */
  dormant?: boolean;
}

/** The grammar descriptor block (informational; the parser is the source of truth). */
export interface MentionGrammarSpec {
  sigil?: string;
  pattern?: string;
  quoting?: string;
  omittedKey?: string;
}

/** The capabilities document body (`data` in the response envelope). */
export interface CapabilitiesDocument {
  resolvableTypes?: Record<string, ResolvableTypeEntry>;
  grammar?: MentionGrammarSpec;
  [key: string]: unknown;
}

// Composer token model

/** The parsed 3-part grammar of a single mention (`#{type}:{key}:{value}`). */
export interface MentionParts {
  type: string;
  /** Omitted (`undefined`) means resolve through the type's `defaultKeyPolicy`. */
  key?: string;
  value: string;
}

/**
 * Grammar validity of a token against the contract.
 * `unknown-type`/`unknown-key` are grammar errors (block send); `incomplete`
 * covers a token still missing its value.
 */
export type MentionValidity = 'valid' | 'unknown-type' | 'unknown-key' | 'incomplete';

/** Resolution axis, independent of grammar validity. */
export type MentionResolutionStatus = 'pending' | 'resolved' | 'unresolved';

/**
 * A successfully resolved reference handed to the send path.
 * A later change wires these into the invocation context payload.
 */
export interface ResolvedReference {
  type: string;
  /** The effective key used (resolved through `defaultKeyPolicy` if omitted). */
  key: string;
  value: string;
  id: string;
  /** Human label from the type's `displayField`. */
  displayValue: string;
}

/** A mention token as tracked by the composer while editing. */
export interface MentionToken {
  /** Stable local identifier (not the resolved entity id). */
  id: string;
  parts: MentionParts;
  validity: MentionValidity;
  resolution: MentionResolutionStatus;
  /** Present only when `resolution === 'resolved'`. */
  reference?: ResolvedReference;
}

/** A resolver suggestion offered during live value autocomplete. */
export interface ResolverSuggestion {
  id: string;
  /** Label derived from the type's `displayField`. */
  displayValue: string;
  /** The raw value matched (what gets serialized into the grammar). */
  value: string;
}
