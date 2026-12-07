/**
 * Search scope — what a query searches (Concept C).
 *
 * Replaces the Assets/Entities lens. The lens was a switch on the RESULTS page that swapped
 * one rail for the other after the fact; the scope is chosen beside the QUERY, before it runs,
 * and it has three values rather than two:
 *
 * - `all`      — assets AND entities, as two collapsible sections with entities first.
 *                When no entity matches, the entities section is not rendered at all and the
 *                header says so; the page is then just assets, exactly as before.
 * - `assets`   — assets only. No entity section, no strip. The clean view.
 * - `entities` — entities only: people, places and organisations by name.
 *
 * Precedence, highest first:
 *
 * 1. A profile that PINS the scope (`scope.userSelectable: false`). The reader cannot override it,
 *    including with the `#` grammar.
 * 2. The `#` grammar. ANY `#` token — a bare `#`, a `#type`, a `#type:Name`
 *    — asks for the entity side, so an `assets` pill (or no choice) becomes `entities`. An
 *    explicit `all` already shows the entity side beside the media and is kept. This is the
 *    rule the reader sees happen: type `#`, press Enter, the pill reads Entities. Text beside
 *    the token ranks the entities; it does not change the side.
 * 3. The `@` grammar, the mirror of rule 2. `@` is the MEDIA side's sigil — an asset filter
 *    (`@topic`, `@topic:Politics`, `@format:mp4`) — so a query with `@` tokens and no `#`
 *    token asks for assets: no choice (the profile's `all`) or `entities` becomes `assets`.
 *    An explicit `all` is kept, as for `#`. `#` wins when both are present.
 * 4. The URL (`?scope=`) — an EXPLICIT choice the reader made in the pill. `all` is written
 *    as `scope=all`; absence means "derive it".
 * 5. The profile's `scope.defaultScope`: `assets`, `entities` or `all` as stated; unset (or
 *    a value this client does not know) is `all`, the server's default — a plain query
 *    such as a person's name finds the person and the media linked to them.
 *
 * A query-derived scope is never written anywhere, so it is withdrawn automatically the moment
 * the committed query loses its last `#` or `@` token. The one exception is an `@` FACET
 * token (`@format:mp4`): it is cut from `q` into `f` at submit, so `nextSearchAddress` writes
 * the `assets` it asked for into the address (see `submittedScope`).
 *
 * Pure, so every rule is testable without a router or a profile fetch.
 */
import type { SearchCapabilities } from '../types';

export type SearchScope = 'all' | 'assets' | 'entities';

export const SEARCH_SCOPES: readonly SearchScope[] = ['all', 'assets', 'entities'];

export function isSearchScope(value: unknown): value is SearchScope {
  return typeof value === 'string' && (SEARCH_SCOPES as readonly string[]).includes(value);
}

/**
 * Whether the profile has an entity rail. The ONE question every surface asks (route, bar,
 * suggestions), answered from the server's DERIVED availability.
 */
export function hasEntityRail(capabilities: SearchCapabilities | undefined): boolean {
  return Boolean(capabilities?.scope?.available?.includes('entities'));
}

export interface ResolvedScope {
  scope: SearchScope;
  /** Whether the entity rail exists for this profile at all. */
  entitiesAvailable: boolean;
  /** Whether the reader may change the scope (the pill is a menu, not a label). */
  selectable: boolean;
  /** Where the value came from — for the pill's affordance, and for tests. */
  source: 'query' | 'url' | 'profile' | 'unavailable';
}

export function resolveScope({
  urlScope,
  capabilities,
  hasEntityTokens,
  hasMediaTokens = false,
}: {
  urlScope: SearchScope | undefined;
  capabilities: SearchCapabilities | undefined;
  /** From `compileEntityTokens`: the query carries a `#` token. */
  hasEntityTokens: boolean;
  /** From `compileEntityTokens`: the query carries an `@` token. */
  hasMediaTokens?: boolean;
}): ResolvedScope {
  const scopePolicy = capabilities?.scope;
  // Availability is DERIVED by the server from the profile's channels:
  // there is an entity rail exactly when `entities` is a servable scope.
  const available = hasEntityRail(capabilities);
  const selectable = available && (scopePolicy?.userSelectable ?? true);
  const defaultScope = scopePolicy?.defaultScope;

  // No entity rail: there is nothing to scope. A stale `?scope=entities` from a profile that
  // had one must not leave the reader on an empty page.
  if (!available) {
    return { scope: 'assets', entitiesAvailable: false, selectable: false, source: 'unavailable' };
  }
  // A profile that pins the scope decides it — including over the reader's `#` grammar. A
  // pinned `assets` profile reads `#person` as "assets linked to a person", never as a switch
  // to an entity page the profile chose not to offer.
  if (!selectable) {
    return {
      scope: profileScope(defaultScope),
      entitiesAvailable: true,
      selectable: false,
      source: 'profile',
    };
  }
  if (hasEntityTokens) {
    // `#` asks for the entity side. An explicit `all` already shows it — beside the media the
    // `@` tokens narrow — so it stands; `assets` (which excludes it) and no choice become
    // `entities`.
    if (urlScope === 'all') {
      return { scope: 'all', entitiesAvailable: true, selectable, source: 'url' };
    }
    return { scope: 'entities', entitiesAvailable: true, selectable, source: 'query' };
  }
  if (hasMediaTokens) {
    // `@` asks for the media side: it is an asset filter, and the entity rail cannot apply it.
    // An explicit `all` stands (the reader chose both); `entities` and no choice become `assets`.
    if (urlScope === 'all') {
      return { scope: 'all', entitiesAvailable: true, selectable, source: 'url' };
    }
    return { scope: 'assets', entitiesAvailable: true, selectable, source: 'query' };
  }
  if (urlScope) {
    return { scope: urlScope, entitiesAvailable: true, selectable, source: 'url' };
  }
  return {
    scope: profileScope(defaultScope),
    entitiesAvailable: true,
    selectable,
    source: 'profile',
  };
}

/**
 * The scope a profile's `scope.defaultScope` gives a query.
 *
 * Unset is `all`, matching the server's `SearchScope.ALL` default. The `#` rule for pinned
 * profiles is applied by the caller; here the profile's word is final.
 */
function profileScope(defaultScope: string | undefined): SearchScope {
  if (defaultScope === 'assets' || defaultScope === 'entities' || defaultScope === 'all') {
    return defaultScope;
  }
  return 'all';
}

/**
 * Whether the asset rail's `POST /search` may run yet.
 *
 * The request body is built from inputs that arrive asynchronously: capabilities decide
 * the rail's `types` scope and the resolved scope, and — for a query carrying `#`
 * tokens — the entity catalog decides how those tokens compile. Running before they settle
 * sends a request whose body is about to change, so react-query abandons it for a new key
 * and the server pays for a full search nobody reads (seen live on every search-page load).
 *
 * "Settled" includes failure: a capabilities error (no published profile) must still show
 * results, and an entity-catalog error leaves tokens as literal text, exactly as before.
 */
export function assetSearchReady({
  capabilitiesSettled,
  resolved,
  query,
  entityCatalogSettled,
}: {
  capabilitiesSettled: boolean;
  resolved: ResolvedScope;
  query: string;
  entityCatalogSettled: boolean;
}): boolean {
  if (!capabilitiesSettled) return false;
  if (resolved.scope === 'entities') return false;
  // Either sigil can name an entity type: `#topic` scopes the entity rail,
  // `@topic` narrows media. Both need the catalog before the request means what was typed —
  // without the wait an `@topic` deep link fired one unscoped media request first.
  if (resolved.entitiesAvailable && /[#@]/.test(query) && !entityCatalogSettled) return false;
  return true;
}

/**
 * What the pill should SHOW while the user is still typing, before Enter.
 *
 * The bar cannot know the resolved scope — that needs the compiled tokens, which need the
 * entity catalog — but it can apply the one rule the reader is watching for: text that is
 * only `#` tokens previews as Entities. Anything else previews as the current scope.
 * A `#` followed by anything — a type, a name, nothing — previews Entities, because that is
 * what the sigil means now; text beside it ranks entities rather than changing the side.
 */
export function previewScope(
  text: string,
  current: SearchScope,
  explicit: boolean = false
): SearchScope {
  // The sigil decides the side, so the bar can apply the rule without the
  // entity catalog: `#` previews Entities, `@` (with no `#`) previews Assets. An explicit
  // `all` is kept by both, exactly as `resolveScope` keeps it.
  if (explicit && current === 'all') return current;
  if (HAS_ENTITY_SIGIL.test(text)) return 'entities';
  if (HAS_MEDIA_SIGIL.test(text)) return 'assets';
  return current;
}

/** A `#` token: the sigil at the start of the text or after whitespace. */
const HAS_ENTITY_SIGIL = /(^|\s)#/;
/** An `@` token: the sigil followed by a type or value (a lone `@` is text). */
const HAS_MEDIA_SIGIL = /(^|\s)@[^\s@]/;

/**
 * The scope a submission writes into the address, or `undefined` to leave it derived.
 *
 * `@` facet tokens (`@format:mp4`) are compiled into `f` and CUT from `q` at submit, so the
 * results page can no longer see the sigil that asked for assets. The submission therefore
 * carries it, with `resolveScope`'s `@` rule: facet values from the bar and no `#` token left
 * in the query → `assets`, unless the reader explicitly chose `all`. Otherwise the chosen
 * scope (or none) is kept. `@` ENTITY tokens stay in `q` and are derived by `resolveScope`.
 */
export function submittedScope({
  query,
  facetValues,
  chosen,
}: {
  query: string | undefined;
  facetValues: Record<string, string[]> | undefined;
  chosen: SearchScope | undefined;
}): SearchScope | undefined {
  const narrowed = Object.values(facetValues ?? {}).some((values) => values.length > 0);
  if (!narrowed || chosen === 'all' || HAS_ENTITY_SIGIL.test(query ?? '')) return chosen;
  return 'assets';
}
