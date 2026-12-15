/**
 * `useHeaderModel` — one resolution of the header, shared by all three surfaces
 * that render part of it.
 *
 * The page header row needs the title (its last breadcrumb crumb) and the type
 * identity; the identity rail needs the title, subtitle, thumbnail and badges; the
 * stacked header needs all of those plus the description and address line. Three
 * components resolving the precedence table independently is three chances for them
 * to disagree about what this entity is called, so they resolve it once here.
 *
 * Cheap to call from several components: every function it composes is pure, and
 * the only I/O — the entity-type catalog — is a single shared React Query entry.
 *
 * `.ts`, not `.tsx`: a hook and its type.
 */

import type { ContextSummary } from '../api';
import { useEntityFaces } from '../api';
import { useSignedMediaKey } from '@/features/asset-detail/api/playback';
import type { Entity } from '../types';
import { entityCardArt, entityCardPlace, type EntityCardArt } from '../model/entityCard';
import {
  entityMonogram,
  entityStateChips,
  keyArtAspectClass,
  keyArtIsMap,
  displayHeaderValue,
  resolveBoundBadges,
  resolveSubtitle,
  resolveThumbnail,
  resolveTitle,
  type EntityStateChips,
  type HeaderBadge,
} from './headerBindings';
import { useEffectiveEditability } from '@/shared/api/capabilities';
import { canChangeKeyArt } from './headerAffordances';
import { useEntityIdentity, type EntityIdentity } from './identity';
import { keyArtWriteTarget, type KeyArtWriteTarget } from './metadata/metadataSectionModel';
import type { ViewDefinitionBody } from './types';

/** Everything the header surfaces render, resolved once. */
export interface HeaderModel {
  identity: EntityIdentity;
  /** Never blank — falls back to the type label (type-name identity). */
  title: string;
  /** `null` means render NO subtitle element, not an empty one. */
  subtitle: string | null;
  /** `null` means render the monogram. */
  thumbnail: string | null;
  /**
   * A signed URL for the identity's first stored face crop, when the art chain resolved
   * nothing and the entity is a person.
   *
   * Separate from {@link thumbnail} on purpose: it is what the header RENDERS when there
   * is no authored art, not what the entity's key-art field says. Merging the two would
   * make a face crop look like a curator's choice to `entityCardArt`, the asset picker and
   * `keyArtBlocked`, all of which read `thumbnail` to decide what the author bound.
   */
  faceArt: string | null;
  /**
   * Typed art (`entityCardArt` — the same rule the entity card applies): a
   * playable primary asset makes the header's key art a poster + pooled inline
   * player instead of a still; explicit key art always stays an image — except
   * the one explicit choice that IS a map (`MAP_KEY_ART`), which renders the
   * static map of the entity's coordinates.
   */
  art: EntityCardArt;
  monogram: string;
  /** Resolved `badgeBindings`, misses dropped, in definition order. */
  boundBadges: HeaderBadge[];
  /** The hardcoded state chips — a different source from `boundBadges`. */
  stateChips: EntityStateChips;
  /** Tailwind aspect class for the identity image, read from `header.aspect`. */
  aspectClass: string;
  /** Whether the "✎ Change key art" chip renders (author toggle AND capability). */
  canChangeKeyArt: boolean;
  /**
   * The `{namespace, field}` "✎ Change key art" would write to, or `null` when the
   * type names no key-art field or has no source schema to write it into.
   *
   * The field is the same pointer the READ consults first, so the write and the
   * read agree by construction; the namespace is the type's bound schema id,
   * because the metadata route's top-level keys ARE namespaces. See
   * `metadata/metadataSectionModel.ts`'s `keyArtWriteTarget`.
   */
  keyArtTarget: KeyArtWriteTarget | null;
  /**
   * Why the chip is disabled, or `null` when it is usable.
   *
   * Two eligibility problems, both disabled-with-reason rather than hidden
   * (hidden is for a wholly-lacked capability, which `canChangeKeyArt` covers):
   *
   * - `no-field` — the type names no key-art field, or no schema to put it in;
   * - `no-grant` — the caller holds no `write` grant on that namespace. This is
   *   the gate the WRITE is actually enforced by, so gating the chip on anything
   *   else (as the first cut did, on the core-plane `actions.update`) enables the
   *   affordance precisely for the callers who will always 403.
   */
  keyArtBlocked: 'no-field' | 'no-grant' | null;
}

/**
 * The i18n key (and its variables) explaining a blocked key-art chip.
 *
 * Returned as a `{key, vars}` pair rather than a rendered string so this stays a
 * pure function in a `.ts` module, and so the rail header and the stacked header
 * cannot word the same state two ways.
 */
export function keyArtDisabledMessage(
  model: HeaderModel
): { key: string; vars?: Record<string, string> } | null {
  if (model.keyArtBlocked === null) return null;
  if (model.keyArtBlocked === 'no-field') return { key: 'VIEW_RENDERER.KEY_ART_NO_FIELD' };
  return {
    key: 'VIEW_RENDERER.KEY_ART_NO_GRANT',
    // The same grant string shape the metadata card's grant-less row names, so a
    // reader learns the identical thing from either surface.
    vars: { grant: `metadata_grants: write · ${model.keyArtTarget?.namespace ?? ''}` },
  };
}

export function useHeaderModel(
  entity: Entity | undefined,
  summary: ContextSummary | undefined,
  body: ViewDefinitionBody | null | undefined
): HeaderModel {
  // The type slug: the entity payload first, then the summary's echo. Either read
  // teaches it, and neither is a dependency of the other.
  const slug = entity?.entityTypeId || summary?.entityType || '';
  const identity = useEntityIdentity(slug);
  const header = body?.header;
  const presentation = identity.presentation;

  const title = resolveTitle(entity, header, presentation, identity.label);
  const thumbnail = resolveThumbnail(entity, header, presentation);

  // The card's own art rule, applied to the header's RESOLVED thumbnail — so an
  // authored view binding (which cards never see) also correctly demotes playable
  // art back to an image.
  //
  // Then ONE header-specific arm: the curator's explicit "use the map" choice
  // (`MAP_KEY_ART` in the key-art field). The header deliberately does NOT take the
  // card's imageless-location default — the page renders the real interactive map
  // beside this — but a decision to make the map the poster is a different thing
  // from a default, and the poster has to honour it or the picker's option lies.
  let art: EntityCardArt = entity
    ? entityCardArt(entity, thumbnail)
    : { kind: 'image', assetId: null };
  if (
    entity &&
    art.kind === 'image' &&
    thumbnail === null &&
    keyArtIsMap(entity, header, presentation)
  ) {
    const place = entityCardPlace(entity);
    if (place) {
      art = { kind: 'map', assetId: null, coordinates: place.coordinates, extent: place.extent };
    }
  }

  const chipRenders = canChangeKeyArt(body, summary);

  // ── The stored-face fallback ────────────────────────────────────────────────
  //
  // An identity with a stored face crop rendered its MONOGRAM, because the art chain
  // (`header.thumbnailBinding` → `presentation.thumbnailField` → the entity's own
  // `thumbnail` → monogram) has no knowledge of faces. So the system held a photograph of
  // the person and showed two initials instead.
  //
  // Deliberately LAST, below every authored pointer and below the curator's explicit map
  // choice: this is a fallback, not a source. Anything a human chose still wins, and
  // `thumbnail` itself is left untouched so `entityCardArt`, the picker and
  // `keyArtBlocked` all keep reading exactly what they read before — a signed crop URL
  // stuffed into `thumbnail` would read as authored art to all three.
  //
  // Costs nothing on a page that does not need it. Both queries are disabled unless the
  // entity is a person with no resolved art, and on a person page the governance panels
  // have already issued these same two reads — identical query keys, so React Query
  // serves them from one entry and the pinned page-open read set is unchanged.
  const wantsFaceArt = thumbnail === null && art.kind === 'image' && slug === 'person';
  const { data: faces } = useEntityFaces(wantsFaceArt ? entity?.id : undefined);
  const faceCropKey = wantsFaceArt ? (faces?.items?.[0]?.cropKey ?? '') : '';
  const { data: faceArt } = useSignedMediaKey(faceCropKey || undefined);

  const keyArtTarget = keyArtWriteTarget(
    header?.thumbnailBinding,
    presentation?.thumbnailField,
    identity.sourceSchemaId
  );
  // Gated on the chip actually being eligible to render, so a page with no
  // key-art affordance issues no capabilities read — the page-open read set is
  // pinned exactly, and a conditional affordance must not make an unconditional
  // request. Observers share one query entry, so this is the same read the
  // metadata cards already make when both are on the page.
  const { canWriteNamespace } = useEffectiveEditability({ enabled: chipRenders });
  const keyArtBlocked: HeaderModel['keyArtBlocked'] =
    keyArtTarget === null
      ? 'no-field'
      : canWriteNamespace(keyArtTarget.namespace)
        ? null
        : 'no-grant';

  return {
    identity,
    title,
    subtitle: resolveSubtitle(entity, header, presentation, displayHeaderValue),
    thumbnail,
    faceArt: faceArt ?? null,
    art,
    monogram: entityMonogram(title, identity.label),
    boundBadges: resolveBoundBadges(entity, header),
    stateChips: entityStateChips(entity),
    aspectClass: keyArtAspectClass(header),
    canChangeKeyArt: chipRenders,
    keyArtTarget,
    keyArtBlocked,
  };
}
