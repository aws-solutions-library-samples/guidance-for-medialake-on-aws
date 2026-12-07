/**
 * `map` — the provider-independent location card (the design system's Location map card).
 *
 * ## The CARD is real. The TILES are the placeholder.
 *
 * **The map-provider security review is UNDECIDED**: there is no decision, no
 * design record, no config flag and no map library anywhere in this repo — `frontend/package.json`
 * has zero map dependencies, and a repo-wide search for
 * `mapbox|maplibre|google maps|amazon location|openstreetmap|leaflet` finds only a
 * vendored `aws_cdk.aws_location` site-package and a skill template. `epics.md:255`
 * marks it "decision, not code", so the AC's own fallback clause governs.
 *
 * **But the fallback is not `map: SectionStub`.** The same AC sentence requires the pin
 * + ring, the zoom controls, the geo field lines, Copy GPS and the ⛶ expand — "owned
 * by the card". Registering the stub would replace the whole card and lose all five,
 * and the stub's copy is `SECTION_NOT_BUILT` interpolating `{component}`, which is a
 * different statement from "map not yet available". So the card ships and the TILE
 * LAYER is the honest placeholder: dashed register, its own copy, saying that the
 * provider is undecided rather than that there is no data.
 *
 * ## Three things a reader must be able to tell apart, plus the unanswered case
 *
 * | State | testid | Means |
 * |---|---|---|
 * | tile placeholder | `map-tile-placeholder-{id}` | the PROVIDER is undecided. Always drawn. |
 * | no coordinate | `map-no-data-{id}` | the card is fine, the entity has no coordinate. |
 * | bound fields are not geo | `map-unbound-{id}` | the AUTHORING gap: fields bound, none geo-classified. |
 * | entity not landed | `map-lines-pending-{id}` | no answer yet — never drawn as one of the three. |
 *
 * The last row is the page-open discipline: the entity read runs in parallel with view
 * resolution, so every binding resolves to `null` on the first render and "this entity
 * has no coordinate" would be a settled claim about an unanswered read.
 *
 * **The AUTHORING gap is the only state that blames a PERSON, so it has the strictest
 * preconditions.** It needs bound fields, a capability document that has ANSWERED and
 * that classifies this entity type, and no geo-classified field among the bound ones.
 * Two cases therefore fall to `map-no-data-{id}` rather than to the accusation:
 *
 * - **the read FAILED.** `capabilities` is a shared, 5-minute-cached query behind a
 *   grants-bearing endpoint, so a 403 or a 500 is ordinary. "No coordinate resolved" is
 *   still true; "you bound the wrong fields" is not something a failed read can say.
 * - **the document answered with no entry for the type token.** `resolvableTypes`
 *   enumerates every active entity type by name, so a missing entry means the document
 *   declined to classify this type — again not a statement about the bindings. Folded
 *   into the no-data state rather than given a third message: `MAP_NO_DATA` is a settled
 *   fact about the ENTITY ("no coordinate resolved"), which is exactly what is true in
 *   both cases, and a fourth on-screen sentence would describe an internal read state a
 *   reader cannot act on.
 *
 * ## The pin is CENTRED, and says so
 *
 * With no provider there is no projection, so there is no honest position to place a
 * pin at. It is centred on the ground and its accessible name states that the position
 * is indicative. `--ev-marker-ground` and `--ev-pin-ring` are the theme's derived pair
 * for exactly this — the ring carries the 3:1 obligation because a ground fill carries
 * none — and this story is their FIRST consumer.
 *
 * ## The expand is in place, not a modal
 *
 * Local state plus a LITERAL class swap (Tailwind has no safelist here, so
 * `aspect-[${x}]` produces no styling at all). The expanded surface is differentiated
 * by **ring and shadow, never by colour**: `--surface-elevated-bg === --surface-bg` in
 * 56 of 56 theme × mode × reduceEffects combos, so an
 * "elevated" background is byte-identical to the card it expanded from. Nothing here
 * claims AA on a modal tier — the contrast gate's elevated row measures the card tier.
 *
 * ## What the geo lines read
 *
 * ONE coordinate source, `supportSectionModel.geoLines` owns it: a capabilities-typed
 * `geoPoint` field (an OBJECT, so it needs the object-aware resolver — `resolveBinding`
 * nulls objects on purpose). The `address` and `timezone` lines still come from the
 * `STACKED_HEADER_METADATA_KEYS` string convention the stacked header shares. The
 * `latitude`/`longitude` string pair that used to be a second coordinate arm was
 * removed with the location-edit work; the seeded `location`
 * type declares `coordinates` as a `geoPoint`, so the geo arm is the live path.
 * `data-geo-source` still names the arm (`geoPoint` or `none`).
 *
 * The capabilities read is `enabled` only when the section binds fields, the entity type
 * is known, AND the entity has landed. The third term is what keeps it out of the
 * page-open wave: `EAGER_SECTION_COUNT` is 2, so a bound map in the first two slots
 * mounts during page open, and an earlier gate made this a FOURTH page-open read. Holding it until the entity lands costs
 * nothing — until then the card draws its lines placeholder and could not use an answer.
 *
 * ## The header minimap depends on this section's ANCHOR, not on this component
 *
 * `StackedHeader.openMapSection()` resolves `sectionAnchorId(mapSection.id)` against
 * the pre-mount DOM — `LazySection`'s skeleton carries the id its `<h2>` will — and
 * that is what stopped it being a dead button when the map sat past
 * `EAGER_SECTION_COUNT`. Nothing here touches it, and nothing here
 * introduces a second scroll offset: the anchor's own `scroll-margin-top` supplies it.
 */

import { isEntityWritable } from '../../model/activityModel';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { clsx } from 'clsx';
import {
  Check,
  Copy,
  Expand,
  Map as MapIcon,
  MapPin,
  Minus,
  Pencil,
  Plus,
  Shrink,
} from 'lucide-react';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { Button, Skeleton } from '@/shared/components/ui/primitives';
import { useEffectiveCapabilities, useEffectiveEditability } from '@/shared/api/capabilities';
import { getMapStyleUrl } from '@/config/awsConfig';
import type { ViewComponentProps } from '../componentContract';
import { useEntityTypes } from '../../api';
import { LOCATION_FIELDS, type LocationValue } from '../../api/location';
import { SupportEmptyBlock, SupportGapBlock } from './SupportChrome';
import { LocationEditor } from './LocationEditor';
import { MapTile } from './MapTile';
import {
  GEO_FIELD_TYPES,
  MAP_ZOOM,
  boundFieldNames,
  clampZoom,
  geoLines,
  geoPointOf,
} from './supportSectionModel';

/**
 * The tile's aspect, as LITERAL classes.
 *
 * Tailwind has no safelist in this repo, so an interpolated `aspect-[${x}]` silently
 * produces nothing. `4/3` is deliberately TALLER than `16/9`,
 * so the ⛶ gains vertical room in place rather than merely re-proportioning.
 */
const TILE_ASPECT = {
  collapsed: 'aspect-[16/9]',
  expanded: 'aspect-[4/3]',
} as const;

/**
 * The tile ground: the DESIGNED-EMPTY register's shape (dashed, radius 12, centred)
 * over `--ev-marker-ground`.
 *
 * The one deliberate deviation from `DESIGNED_EMPTY_CLASS`: the fill is the marker
 * ground rather than `--surface-bg`, because the theme derives `--ev-marker-ground`
 * for a map's ground and left it unclamped precisely because a ground fill carries no
 * self-contrast obligation — the visible boundary is the pin RING against it. Composed
 * as a literal rather than by overriding a `bg-*` class on top of the shared register:
 * two background utilities of equal specificity are resolved by stylesheet order, not
 * by the order they appear in a `className`.
 */
const TILE_GROUND = clsx(
  'relative flex flex-col items-center justify-center gap-1 overflow-hidden',
  'rounded-xl border border-dashed border-[var(--surface-border)] bg-ev-marker-ground'
);

/**
 * The three geo lines' placeholder widths, ONE slot per line the card can draw.
 *
 * `Skeleton variant="text"` reserves the primitive's own text-line height, so the
 * pending block is three lines tall by construction rather than by a pasted pixel
 * count — which is the same reason `sectionSkeletons.ts` composes its addends from
 * class literals instead of magic numbers. The widths only differ so the block does not
 * read as a solid slab.
 */
const GEO_LINE_SLOTS = ['70%', '45%', '35%'] as const;

export function MapSection({ section, entity, summary }: ViewComponentProps) {
  const { t } = useI18n('entities');

  const fields = boundFieldNames(section);
  // The Capabilities Contract's resolvable-type key is the entity TYPE NAME; either
  // page-open read teaches it, and `''` means "not yet".
  const typeToken = summary?.entityType ?? entity?.entityTypeId ?? '';
  /*
    GATED, on three things, and each term removes a read that could not have informed
    anything:

    - **bound fields** — a section with none cannot have a geo-typed one, so there is
      nothing to classify — and, with the legacy string arm gone, nothing to plot;
    - **a type token** — the document is keyed by entity TYPE NAME, so with no token
      every lookup is a miss;
    - **a LANDED entity** — the classification only ever decides what to do with the
      entity's own metadata, and both consumers of it (the geo-typed coordinate arm and
      the authoring-gap message) render inside the `entity !== undefined` branch below.

    The third term is what keeps this out of the page-open wave. `EAGER_SECTION_COUNT`
    is 2, so a map in the first two slots mounts DURING page open — and without the
    entity term it issued `schemas/capabilities?effective=true` there, making a fourth
    page-open read for a one-section page (precisely what
    `EntityViewRoute.parallel.test.tsx` exists to catch). Holding it until the entity
    lands costs nothing — the card is drawing `map-lines-pending-{id}` until then and
    could not use an answer — and it makes the read a post-entity, section-wave read
    rather than a page-open one. Pinned in both directions in that file.
  */
  const needsCapabilities = fields.length > 0 && typeToken !== '' && entity !== undefined;
  const { data: capabilities } = useEffectiveCapabilities({ enabled: needsCapabilities });

  /**
   * Whether a bare field name is geo-classified for this entity type.
   *
   * Matched against {@link GEO_FIELD_TYPES} as a SET rather than `=== 'geoPoint'`,
   * per the field-type spec's own warning that the normative vocabulary may grow. The `keys`
   * lookup is by BARE field name, which is the documented shape .
   */
  const isGeoField = useCallback(
    (field: string): boolean => {
      const type = capabilities?.resolvableTypes?.[typeToken]?.keys?.[field]?.type;
      return typeof type === 'string' && GEO_FIELD_TYPES.has(type);
    },
    [capabilities, typeToken]
  );

  /**
   * Whether a capability document has ANSWERED and CLASSIFIES this entity type.
   *
   * This one term is the whole precondition for the authoring accusation, and it is
   * stronger than the query's `isSuccess`:
   *
   * - **pending / paused / errored** — there is no document, so there is no entry
   *   either. A failed read is the case the previous `!isCapabilitiesLoading` guard got
   *   wrong: React Query reports `isLoading: false` with `data: undefined` for an
   *   errored query, which is the same input shape as "answered, and nothing is geo".
   * - **answered, with no entry for this type** — `resolvableTypes` enumerates every
   *   active entity type by name, so a missing entry is the document declining to
   *   classify this type. That is not a statement about the bindings either.
   * - **answered earlier, and a background refetch failed** — React Query keeps the
   *   last successful `data` and reports `isError`. The classification we hold still
   *   came from a real document, so the accusation is still earned; gating on
   *   `isSuccess` would have suppressed a correct message because a refetch failed.
   *
   * `isSuccess` is therefore not also tested: it is implied everywhere it would matter
   * and wrong in the one place it differs, so adding it would ship a guard term no row
   * could ever fail on.
   */
  const classifiesType = capabilities?.resolvableTypes?.[typeToken] !== undefined;

  const lines = geoLines(section, entity, isGeoField);

  // The plottable point (same resolver that produced the coordinates line, so the
  // pin and the line are the same fact) and the configured basemap style. A real
  // map needs BOTH; without a style URL the card keeps its provider-pending
  // placeholder, so nothing about the no-provider path regresses.
  const point = geoPointOf(section, entity, isGeoField);
  const mapStyleUrl = getMapStyleUrl();
  const showRealMap = point !== null && mapStyleUrl !== null;

  /*
    The affordance is gated on the same two keys
    the metadata card uses — the type's geoPoint field is editable per the capabilities
    document, AND the caller holds `write` on the type's governed namespace — plus a
    landed entity. The type's namespace comes from the catalog (`sourceSchemaId`), the
    same fact the key-art picker uses; the server re-resolves it and never trusts the
    client's copy, so this is an affordance gate, not an authorization.

    Capabilities-driven, not name-driven: the gate asks "does this
    type declare ANY geoPoint field" via `keys[*].type`, so a tenant type whose point is
    called `position` gets the editor exactly as the seeded `location` does.
  */
  const { data: entityTypes } = useEntityTypes({ enabled: entity !== undefined });
  const typeNamespace =
    entityTypes?.find((option) => option.id === entity?.entityTypeId)?.sourceSchemaId ?? null;
  const { canWriteNamespace, isFieldEditable } = useEffectiveEditability({
    enabled: needsCapabilities,
  });
  const typeKeys = capabilities?.resolvableTypes?.[typeToken]?.keys;
  const geoFieldName =
    typeKeys === undefined
      ? null
      : (Object.entries(typeKeys).find(
          ([, key]) => typeof key.type === 'string' && GEO_FIELD_TYPES.has(key.type)
        )?.[0] ?? null);
  const canEditLocation =
    entity !== undefined &&
    isEntityWritable(entity) &&
    typeNamespace !== null &&
    geoFieldName !== null &&
    canWriteNamespace(typeNamespace) &&
    isFieldEditable(typeToken, typeNamespace, geoFieldName);
  const [editing, setEditing] = useState(false);

  /**
   * The stored location, read from the type's namespace payload with the geoPoint
   * field mapped onto the canonical `coordinates` — what the editor starts from.
   */
  const storedLocation = useMemo<LocationValue>(() => {
    if (entity === undefined || typeNamespace === null) return {};
    const payload = entity.metadata?.[typeNamespace];
    if (payload === null || typeof payload !== 'object') return {};
    const record = payload as Record<string, unknown>;
    const out: LocationValue = {};
    for (const key of LOCATION_FIELDS) {
      const from = key === 'coordinates' ? (geoFieldName ?? 'coordinates') : key;
      const value = record[from];
      if (key === 'coordinates') {
        const lat = (value as { lat?: unknown } | undefined)?.lat;
        const lon = (value as { lon?: unknown } | undefined)?.lon;
        if (typeof lat === 'number' && typeof lon === 'number') out.coordinates = { lat, lon };
      } else if (typeof value === 'string') {
        (out as Record<string, unknown>)[key] = value;
      }
    }
    return out;
  }, [entity, typeNamespace, geoFieldName]);

  const [zoom, setZoom] = useState<number>(MAP_ZOOM.default);
  const [isExpanded, setExpanded] = useState(false);
  const [copied, setCopied] = useState(false);

  /**
   * The Copy-GPS reset timer's handle, so unmounting can cancel it.
   *
   * `setTimeout(() => setCopied(false), 2000)` with no `clearTimeout` leaves a timer
   * that fires into an unmounted tree if a reader copies and then navigates inside the
   * two seconds — probed: one timer survives unmount and runs. React 19 dropped the
   * "update on an unmounted component" warning, so it is a silent no-op today rather
   * than a visible bug, which is precisely why it needs stating instead of leaving.
   *
   * **`asset-detail/components/panels/MetadataField.tsx:75-84` has the same omission,
   * and this card copied it verbatim** (Decision 10) — so the gap now exists in two
   * places with a comment pointing one at the other. Fixed here; that file is
   * asset-detail's and is recorded rather than edited from this story.
   */
  const resetTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(
    () => () => {
      if (resetTimer.current !== null) clearTimeout(resetTimer.current);
    },
    []
  );

  /**
   * Copy GPS — the convention from `MetadataField.tsx:75-84`:
   * `navigator.clipboard.writeText`, a local `copied` flag reset after 2s, and a logged
   * warning on rejection.
   *
   * There is no shared clipboard helper in this repo — twelve-plus call sites inline
   * this, split between the local-flag convention and `toast.success` — so this picks
   * the local-flag one (a card-local affordance should not raise a page-level toast)
   * rather than building a shared helper for one caller. The one deliberate departure
   * from that call site is the cleanup above.
   */
  const copyCoordinates = useCallback(async () => {
    if (lines.coordinates === null) return;
    try {
      await navigator.clipboard.writeText(lines.coordinates);
      setCopied(true);
      if (resetTimer.current !== null) clearTimeout(resetTimer.current);
      resetTimer.current = setTimeout(() => {
        resetTimer.current = null;
        setCopied(false);
      }, 2000);
    } catch (error) {
      logger.warn('[EntityView] the coordinates could not be copied to the clipboard', {
        sectionId: section.id,
        error: error instanceof Error ? error.message : String(error),
      });
    }
  }, [lines.coordinates, section.id]);

  const hasCoordinate = lines.coordinates !== null;
  /*
    The AUTHORING gap: fields ARE bound, a capability document has ANSWERED and
    classifies this entity type, and none of the bound fields is geo-classified.

    Every term is a precondition of the accusation, because this copy blames the person
    who authored the section. The predicate used to be `!isCapabilitiesLoading`, which is
    also false on an ERRORED query — so a failed read (a 403 or a 500 on a grants-bearing
    endpoint) drew this state byte-identically to the answered one, telling the author
    their bindings were wrong when the truth was that nothing had been read. Decision 6's
    own sentence is the test: "only claimable once the capability document has ANSWERED".

    A section with no bound fields is not "unbound" either — it is EMPTY. Unbound means
    "you bound the wrong fields"; a section binding nothing has made no claim to be wrong
    about, and the empty state below says so instead.
  */
  const isUnbound =
    !hasCoordinate &&
    needsCapabilities &&
    classifiesType &&
    !fields.some((field) => isGeoField(field));

  return (
    <div className="space-y-2" data-testid={`map-card-${section.id}`}>
      {/*
        The card's own control row. No title: `ViewSection` already renders the
        section's focusable `<h2>`, and a map card's own title is not a second heading.
      */}
      <div className="flex items-center justify-end gap-1">
        {canEditLocation ? (
          <Button
            variant="ghost"
            size="sm"
            onPress={() => setEditing(true)}
            aria-label={t('VIEW_RENDERER.MAP_EDIT_LOCATION')}
            data-testid={`map-edit-location-${section.id}`}
            className="mr-auto h-6 min-w-0 gap-1 px-1.5 text-micro-1"
          >
            <Pencil aria-hidden="true" className="size-3" />
            {t('VIEW_RENDERER.MAP_EDIT_LOCATION')}
          </Button>
        ) : null}
        <Button
          variant="ghost"
          size="sm"
          onPress={() => setZoom((level) => clampZoom(level - 1))}
          isDisabled={zoom <= MAP_ZOOM.min}
          aria-label={t('VIEW_RENDERER.MAP_ZOOM_OUT')}
          data-testid={`map-zoom-out-${section.id}`}
          className="h-6 min-w-0 px-1.5"
        >
          <Minus aria-hidden="true" className="size-3" />
        </Button>
        {/*
          The zoom READOUT — what makes the two buttons not dead. The level is the
          card's own state and it is exactly what a provider would consume; it is
          observable here and on `data-map-zoom` below, and each button disables at its
          bound so no press is ever a no-op.
        */}
        <span
          data-testid={`map-zoom-level-${section.id}`}
          className="min-w-[2.5rem] text-center font-mono text-micro-1 font-bold text-ev-micro-muted"
        >
          {t('VIEW_RENDERER.MAP_ZOOM_LEVEL', { level: zoom })}
        </span>
        <Button
          variant="ghost"
          size="sm"
          onPress={() => setZoom((level) => clampZoom(level + 1))}
          isDisabled={zoom >= MAP_ZOOM.max}
          aria-label={t('VIEW_RENDERER.MAP_ZOOM_IN')}
          data-testid={`map-zoom-in-${section.id}`}
          className="h-6 min-w-0 px-1.5"
        >
          <Plus aria-hidden="true" className="size-3" />
        </Button>
        <Button
          variant="ghost"
          size="sm"
          onPress={() => setExpanded((open) => !open)}
          aria-expanded={isExpanded}
          aria-label={isExpanded ? t('VIEW_RENDERER.MAP_COLLAPSE') : t('VIEW_RENDERER.MAP_EXPAND')}
          data-testid={`map-expand-${section.id}`}
          className="h-6 min-w-0 px-1.5"
        >
          {isExpanded ? (
            <Shrink aria-hidden="true" className="size-3" />
          ) : (
            <Expand aria-hidden="true" className="size-3" />
          )}
        </Button>
      </div>

      <div
        data-testid={`map-tile-${section.id}`}
        data-map-zoom={zoom}
        data-map-expanded={isExpanded}
        // Which arm produced the coordinate (`geoPoint`, or `none`). One arm today;
        // kept as a source name rather than a boolean so a second arm is observable.
        data-geo-source={lines.source ?? 'none'}
        className={clsx(
          TILE_GROUND,
          isExpanded ? TILE_ASPECT.expanded : TILE_ASPECT.collapsed,
          // Differentiated by RING and SHADOW, never by background: the elevated
          // surface token is byte-identical to the card tier in 56/56 combos.
          isExpanded && 'shadow-lg ring-1 ring-[var(--color-primary)]'
        )}
      >
        {showRealMap ? (
          <MapTile
            lat={point.lat}
            lon={point.lon}
            styleUrl={mapStyleUrl}
            zoom={zoom}
            onZoomChange={(next) => setZoom(clampZoom(next))}
            sectionId={section.id}
          />
        ) : (
          <>
            {/* The provider-undecided / no-style state. Says the PROVIDER is pending,
                not that data is absent. Shown only when no real map can render. */}
            <span
              data-testid={`map-tile-placeholder-${section.id}`}
              className={clsx(
                'flex flex-col items-center gap-1 px-3 text-center text-ev-micro-muted',
                // The pin below is absolutely centred on the ground and MUST stay there:
                // with no provider there is no projection, so centred-plus-"indicative" is
                // the only honest placement. This caption is centred too, so whenever a
                // coordinate resolved — the normal case for a location — the ring was drawn
                // straight through the label ("MAP NOT ⊙VAILABLE", found on a dev environment). The
                // caption yields rather than the pin, clearing the 28px ring.
                hasCoordinate && 'translate-y-11'
              )}
            >
              <MapIcon aria-hidden="true" className="size-4" />
              <span className="text-micro-1 font-bold uppercase tracking-[0.1em]">
                {t('VIEW_RENDERER.MAP_PROVIDER_PENDING')}
              </span>
              <span className="text-micro-2">{t('VIEW_RENDERER.MAP_PROVIDER_PENDING_DESC')}</span>
            </span>
            {hasCoordinate ? (
              /*
                Pin + ring, CENTRED. With no provider there is no projection, so there is
                no honest position — the accessible name says the placement is indicative
                rather than surveyed, and a reader is never told a dot means a place.
              */
              <span
                role="img"
                aria-label={t('VIEW_RENDERER.MAP_PIN_LABEL')}
                data-testid={`map-pin-${section.id}`}
                data-pin-placement="centred"
                className="absolute left-1/2 top-1/2 -translate-x-1/2 -translate-y-1/2"
              >
                <span className="flex size-7 items-center justify-center rounded-full border-2 border-ev-pin-ring bg-ev-marker-ground">
                  <MapPin aria-hidden="true" className="size-3.5 text-ev-pin-ring" />
                </span>
              </span>
            ) : null}
          </>
        )}
      </div>

      {entity === undefined ? (
        /*
          The entity read has not answered. NOT one of the three states — see the module
          doc.

          Three text-line slots rather than a `sectionSkeleton*` height, deliberately:
          this placeholder sits UNDER the control row and the tile, which the card is
          already drawing, so reserving the section's whole modelled height here would
          paint that chrome a second time and shift the page. Reserving only what the
          lines themselves occupy is the items-only rule applied to a sub-block, and
          `Skeleton variant="text"` carries that height from the primitive instead of a
          pasted number.
        */
        <div data-testid={`map-lines-pending-${section.id}`} className="space-y-1">
          {GEO_LINE_SLOTS.map((slot) => (
            <Skeleton key={slot} variant="text" width={slot} />
          ))}
        </div>
      ) : (
        <>
          {lines.address !== null || hasCoordinate || lines.timezone !== null ? (
            <dl
              data-testid={`map-lines-${section.id}`}
              className="space-y-1 text-micro-1 text-text-secondary"
            >
              {lines.address !== null ? (
                <div className="flex gap-1.5">
                  <dt className="shrink-0 text-ev-micro-muted">
                    {t('VIEW_RENDERER.MAP_LINE_ADDRESS')}
                  </dt>
                  {/* Metadata-sourced, so plain text children — escaped at the
                      component boundary, as entered. */}
                  <dd data-testid={`map-address-${section.id}`}>{lines.address}</dd>
                </div>
              ) : null}
              {hasCoordinate ? (
                <div className="flex items-center gap-1.5">
                  <dt className="shrink-0 text-ev-micro-muted">
                    {t('VIEW_RENDERER.MAP_LINE_COORDINATES')}
                  </dt>
                  <dd
                    data-testid={`map-coordinates-${section.id}`}
                    data-geo-source={lines.source ?? 'none'}
                    // Mono for machine values, matching the stacked header's address
                    // line so the two spellings of one coordinate look alike.
                    className="font-mono font-semibold"
                  >
                    {lines.coordinates}
                  </dd>
                  <Button
                    variant="ghost"
                    size="sm"
                    onPress={() => void copyCoordinates()}
                    aria-label={
                      copied ? t('VIEW_RENDERER.MAP_COPIED') : t('VIEW_RENDERER.MAP_COPY_GPS')
                    }
                    data-testid={`map-copy-gps-${section.id}`}
                    data-copied={copied}
                    className="h-5 min-w-0 px-1"
                  >
                    {copied ? (
                      <Check aria-hidden="true" className="size-3" />
                    ) : (
                      <Copy aria-hidden="true" className="size-3" />
                    )}
                  </Button>
                </div>
              ) : null}
              {lines.timezone !== null ? (
                <div className="flex gap-1.5">
                  <dt className="shrink-0 text-ev-micro-muted">
                    {t('VIEW_RENDERER.MAP_LINE_TIMEZONE')}
                  </dt>
                  <dd
                    data-testid={`map-timezone-${section.id}`}
                    className="font-mono font-semibold"
                  >
                    {lines.timezone}
                  </dd>
                </div>
              ) : null}
            </dl>
          ) : null}
          {hasCoordinate ? null : isUnbound ? (
            <SupportGapBlock
              testId={`map-unbound-${section.id}`}
              title={t('VIEW_RENDERER.MAP_UNBOUND')}
              description={t('VIEW_RENDERER.MAP_UNBOUND_DESC')}
            />
          ) : (
            <SupportEmptyBlock
              testId={`map-no-data-${section.id}`}
              title={t('VIEW_RENDERER.MAP_NO_DATA')}
              description={t('VIEW_RENDERER.MAP_NO_DATA_DESC')}
            />
          )}
        </>
      )}
      {/* Mounted only while open: the editor's state initialises from `storedLocation`
          on mount, so every open starts fresh without a reset effect. */}
      {editing && canEditLocation && entity !== undefined ? (
        <LocationEditor
          isOpen
          onClose={() => setEditing(false)}
          entityId={entity.id}
          initial={storedLocation}
          primaryAssetId={entity.primaryAssetId}
          mapStyleUrl={mapStyleUrl}
          sectionId={section.id}
        />
      ) : null}
    </div>
  );
}
