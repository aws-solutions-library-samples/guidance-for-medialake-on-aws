/**
 * Contract accessors — pure derivations over the
 * capabilities document. NO hardcoded type lists, key lists, or resolver
 * routes (M2 code-review metric): everything below reads the fetched document.
 */

import type {
  CapabilitiesDocument,
  CapabilityKey,
  ResolvableTypeEntry,
  ResolverSpec,
} from './types';

/** Which suggestion group a resolvable type belongs to (grouped popover). */
export type MentionGroup = 'entityType' | 'resourceFamily';

/** A type option surfaced after typing `@`. */
export interface TypeSuggestion {
  /** The type token (e.g. `person`, `asset`) — inserted into the grammar. */
  token: string;
  displayName: string;
  pluralDisplayName?: string;
  group: MentionGroup;
  /** Deprecated types render read-only (flagged, not selectable). */
  deprecated: boolean;
  /** Dormant types (e.g. `collection`, `resolver=null`) list but aren't selectable. */
  dormant: boolean;
  /** Whether the user can pick this type (not deprecated, not dormant). */
  selectable: boolean;
}

/** A key option surfaced after `#{type}:`. */
export interface KeySuggestion {
  key: string;
  match?: string[];
  type?: string;
  /** Whether this key supports live value autocomplete (searchable). */
  searchable: boolean;
  /** Whether this key is the (or a) default-key-policy entry, for the hint. */
  isDefault: boolean;
}

/** A type is dormant when explicitly flagged or its resolver can't route. */
export function isDormant(entry: ResolvableTypeEntry): boolean {
  if (entry.dormant) return true;
  const template = entry.resolver?.endpointTemplate;
  return template === null || template === undefined || template === '';
}

/** Look up a single resolvable type entry. */
export function getTypeEntry(
  document: CapabilitiesDocument | undefined,
  type: string
): ResolvableTypeEntry | undefined {
  return document?.resolvableTypes?.[type];
}

/**
 * Derive the grouped type suggestions from the document, optionally filtered
 * by a case-insensitive query fragment (the text typed after `@`). Deprecated
 * and dormant types are included but flagged `selectable: false`.
 */
export function getTypeSuggestions(
  document: CapabilitiesDocument | undefined,
  query = ''
): TypeSuggestion[] {
  const types = document?.resolvableTypes;
  if (!types) return [];
  const needle = query.trim().toLowerCase();

  return Object.entries(types)
    .map(([token, entry]): TypeSuggestion => {
      const deprecated = entry.deprecated === true;
      const dormant = isDormant(entry);
      const group: MentionGroup = entry.kind === 'resourceFamily' ? 'resourceFamily' : 'entityType';
      return {
        token,
        displayName: entry.displayName ?? token,
        pluralDisplayName: entry.pluralDisplayName,
        group,
        deprecated,
        dormant,
        selectable: !deprecated && !dormant,
      };
    })
    .filter((s) => {
      if (!needle) return true;
      return s.token.toLowerCase().includes(needle) || s.displayName.toLowerCase().includes(needle);
    });
}

/**
 * Derive the key suggestions for a type from its `keys` map, optionally
 * filtered by a query fragment. Keys named in the type's `defaultKeyPolicy`
 * are flagged `isDefault` so the popover can hint the omitted-key behavior.
 */
export function getKeySuggestions(
  document: CapabilitiesDocument | undefined,
  type: string,
  query = ''
): KeySuggestion[] {
  const entry = getTypeEntry(document, type);
  const keys = entry?.keys;
  if (!keys) return [];
  const defaults = new Set(entry?.defaultKeyPolicy ?? []);
  const needle = query.trim().toLowerCase();

  return Object.entries(keys)
    .map(
      ([key, cap]: [string, CapabilityKey]): KeySuggestion => ({
        key,
        match: cap.match,
        type: cap.type,
        searchable: cap.searchable === true,
        isDefault: defaults.has(key),
      })
    )
    .filter((k) => (needle ? k.key.toLowerCase().includes(needle) : true));
}

/** The ordered default-key policy for a type (empty when undeclared). */
export function getDefaultKeyPolicy(
  document: CapabilitiesDocument | undefined,
  type: string
): string[] {
  return getTypeEntry(document, type)?.defaultKeyPolicy ?? [];
}

/** Whether a specific `type:key` pair supports live value autocomplete. */
export function isKeySearchable(
  document: CapabilitiesDocument | undefined,
  type: string,
  key: string
): boolean {
  return getTypeEntry(document, type)?.keys?.[key]?.searchable === true;
}

/**
 * Build the resolver request path for a `type:value` lookup from the
 * contract's per-type `resolver.endpointTemplate` — NO hardcoded routing.
 *
 * The template uses `{type}` and `{value}` placeholders (e.g.
 * `entities?type=person&q={value}` or `search?q={value}`). This module's
 * convention: `{type}` and `{value}` are substituted URL-encoded so the
 * resolver receives a well-formed free-text query
 * (`entities?type=person&q=Ted%20Calder`). The template deliberately does NOT
 * carry a `{key}={value}` filter — the consumer endpoints do free-text /
 * multi-field matching, and per-key precision is verified client-side by
 * {@link resolveMention} (candidate retrieval here; exact match there — never
 * a silent first-hit guess). A `{key}` placeholder, if a future template
 * reintroduces one, is still substituted from the passed `key` for
 * compatibility.
 *
 * Returns `null` when the type has no routable resolver (dormant).
 */
export function buildResolverPath(
  resolver: ResolverSpec | null | undefined,
  args: { type: string; key: string; value: string }
): string | null {
  const template = resolver?.endpointTemplate;
  if (!template) return null;
  // Global regex replace (not String.replaceAll) — the project targets ES2020.
  return template
    .replace(/\{type\}/g, encodeURIComponent(args.type))
    .replace(/\{key\}/g, encodeURIComponent(args.key))
    .replace(/\{value\}/g, encodeURIComponent(args.value));
}
