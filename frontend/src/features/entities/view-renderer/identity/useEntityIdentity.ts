/**
 * `useEntityIdentity` — the ONE resolution from an entity-type slug to the three
 * things that identify it: a label, an icon, and (through the slug) a hue.
 *
 * Everything that identifies a type goes through here — the page header chip,
 * the breadcrumb crumbs, and later the relationship rows and the graph nodes —
 * so identity cannot drift between them. The identity rule is explicit that identity is
 * icon + tint + **text label**, always all three, never colour alone.
 *
 * ## Why the label has three tiers and not one
 *
 * The catalog (`GET /entities/types`) is a shared, 5-minute-cached read; it is
 * usually already warm from the entities list, but on a deep link the header
 * renders before it lands. So:
 *
 * 1. `EntityTypeOption.displayName` — the authored label, the answer;
 * 2. a **humanized slug** (`sound-stage` → `Sound Stage`) while the catalog is in
 *    flight or when the slug is not in it (a type deprecated out of the catalog
 *    while an entity still carries it);
 * 3. a neutral i18n "Unknown type" when there is no slug at all.
 *
 * A raw slug is never rendered as a label — `sound-stage` in a header is a leak
 * of an internal identifier, and tier 2 exists specifically to avoid it.
 *
 * ## The icon gotcha
 *
 * `DynamicIcon` resolves through `ICON_MAP` and falls back to `Box` **with no
 * warning**, so a catalog icon that map lacks degrades invisibly. The seeded
 * catalog names `user` (person) and `map-pin` (location) — both registered —
 * and `organization` / `topic` / `story` were added to that map for exactly this
 * reason. A new seeded icon needs a line there too.
 *
 * `.ts`, not `.tsx`: hooks and helpers only.
 */

import { useMemo } from 'react';
import { useI18n } from '@/i18n';
import { useEntityTypes, type EntityTypeOption, type EntityTypePresentation } from '../../api';

/** `DynamicIcon`'s neutral default, matching the server's own fallback icon. */
export const DEFAULT_ENTITY_TYPE_ICON = 'heroicons:cube';

/** One entity type, resolved to everything needed to render its identity. */
export interface EntityIdentity {
  /** The type slug, normalized (trimmed, lower-cased). `''` when unknown. */
  slug: string;
  /** Human label. Never a raw slug — see the module doc's three tiers. */
  label: string;
  /** Iconify/lucide name for `DynamicIcon`. */
  icon: string;
  /**
   * Whether the slug resolved against the live catalog. `false` means the label
   * is a humanized or neutral fallback, which a caller may want to mark as
   * provisional but must never treat as an error.
   */
  isKnown: boolean;
  /**
   * The type's Presentation Block, or `null` when it declares none / the catalog
   * has not answered. `null` is what the "type-name identity" fallback keys off.
   */
  presentation: EntityTypePresentation | null;
  /**
   * The type's bound schema id — its governed NAMESPACE — or `null` for an
   * ungoverned type / before the catalog answers.
   *
   * Carried here because a write to one of the type's own fields has to name a
   * namespace: `PATCH /entities/{id}/metadata` treats top-level keys as
   * namespaces, so the key-art write is `{[sourceSchemaId]: {[field]: value}}` and
   * the grant it needs is `metadata_grants: write · {sourceSchemaId}`.
   */
  sourceSchemaId: string | null;
}

/**
 * `sound-stage` / `sound_stage` / `soundStage` → `Sound Stage`.
 *
 * Only ever a FALLBACK label. Exported so the tests can pin the transformation
 * rather than restating it.
 */
export function humanizeSlug(slug: string): string {
  return slug
    .replace(/([a-z0-9])([A-Z])/g, '$1 $2')
    .replace(/[-_]+/g, ' ')
    .trim()
    .split(/\s+/)
    .filter(Boolean)
    .map((word) => word.charAt(0).toUpperCase() + word.slice(1))
    .join(' ');
}

/**
 * Resolve a slug against an already-loaded catalog.
 *
 * Split out from the hook so the precedence is unit-testable without a
 * QueryClient, and so the breadcrumb can resolve several crumbs against ONE
 * catalog read instead of calling a hook per crumb.
 *
 * @param unknownLabel - the neutral i18n string for "no slug at all".
 */
export function resolveEntityIdentity(
  slug: string | null | undefined,
  catalog: readonly EntityTypeOption[] | undefined,
  unknownLabel: string
): EntityIdentity {
  const normalized = (slug ?? '').trim().toLowerCase();
  if (normalized === '') {
    return {
      slug: '',
      label: unknownLabel,
      icon: DEFAULT_ENTITY_TYPE_ICON,
      isKnown: false,
      presentation: null,
      sourceSchemaId: null,
    };
  }
  const match = catalog?.find((option) => option.id.trim().toLowerCase() === normalized);
  if (match) {
    return {
      slug: normalized,
      // `displayName` is required by the response model but an empty string
      // satisfies `type: string`, so the humanized slug still backs it up.
      label: match.displayName || humanizeSlug(normalized),
      icon: match.icon || DEFAULT_ENTITY_TYPE_ICON,
      isKnown: true,
      presentation: match.presentation,
      sourceSchemaId: match.sourceSchemaId,
    };
  }
  return {
    slug: normalized,
    label: humanizeSlug(normalized),
    icon: DEFAULT_ENTITY_TYPE_ICON,
    isKnown: false,
    presentation: null,
    sourceSchemaId: null,
  };
}

/**
 * The identity of one entity type.
 *
 * Reads the shared type catalog. Several callers on one page share the single
 * `entityKeys.custom('types')` query, so this is one read regardless of how many
 * chips render.
 */
export function useEntityIdentity(slug: string | null | undefined): EntityIdentity {
  const { t } = useI18n('entities');
  const { data: catalog } = useEntityTypes();
  return resolveEntityIdentity(slug, catalog, t('VIEW_RENDERER.UNKNOWN_TYPE'));
}

/**
 * The whole catalog plus a resolver, for a caller that identifies MANY types in
 * one render (the breadcrumb, the entity grid's card factory). Calling
 * {@link useEntityIdentity} per crumb would work — they share the query — but it
 * cannot be done in a `.map()`.
 *
 * **Both the function and the objects it returns are referentially stable** for a
 * given catalog, and on the grid that is load-bearing rather than tidiness. The
 * resolver used to be a fresh closure returning a freshly-built object per call, so
 * every card's `identity` prop changed on every render of the page — which defeats
 * memoization across the card boundary and made the list re-render all of its
 * visible cards whenever anything on the page changed. The route had to work around
 * the unstable closure to compute memo deps at all (it could not be a dependency).
 * Resolved once per catalogued slug here instead, which fixes it for every caller at once.
 */
export function useEntityIdentityResolver(): (slug: string | null | undefined) => EntityIdentity {
  const { t } = useI18n('entities');
  const { data: catalog } = useEntityTypes();
  const unknownLabel = t('VIEW_RENDERER.UNKNOWN_TYPE');

  // ONE memo, built EAGERLY: an identity per catalogued slug, plus the empty-slug answer.
  // Eager rather than lazily cached on first use because a memoized value must not be
  // mutated after render — `react-hooks/immutability` (React Compiler) rejects a cache
  // filled from inside the returned closure, and it is right to: the compiler may reuse
  // that value across renders.
  return useMemo(() => {
    // Keyed on the SAME normalization `resolveEntityIdentity` applies, so a lookup can
    // never disagree with what resolving that slug directly would return.
    const bySlug = new Map<string, EntityIdentity>();
    for (const option of catalog ?? []) {
      const normalized = option.id.trim().toLowerCase();
      bySlug.set(normalized, resolveEntityIdentity(option.id, catalog, unknownLabel));
    }
    const empty = resolveEntityIdentity(null, catalog, unknownLabel);

    return (slug: string | null | undefined) => {
      const normalized = (slug ?? '').trim().toLowerCase();
      if (normalized === '') return empty;
      // An UNCATALOGUED slug resolves fresh, and deliberately is not cached: it cannot be
      // precomputed (its label is humanized from the slug itself) and caching it would mean
      // mutating this memo. It is also the rare path — every entity the list renders has a
      // type in the catalog — so the stability that matters is unaffected.
      return bySlug.get(normalized) ?? resolveEntityIdentity(slug, catalog, unknownLabel);
    };
  }, [catalog, unknownLabel]);
}
