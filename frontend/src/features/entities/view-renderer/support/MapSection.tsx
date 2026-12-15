/**
 * `map` — the provider-independent location card (DESIGN's Location map card), with
 * TWO data sources.
 *
 * ## The two sources, either or both
 *
 * 1. **The page entity's own point** — a capabilities-typed `geoPoint` among
 *    `bindings.fields`, resolved by `supportSectionModel.geoPointOf`. It is the ANCHOR
 *    marker: the geo lines, Copy GPS and the location editor all belong to it, and it is
 *    the only marker the editor can drag.
 * 2. **A relationship** — `relationshipProfile`, read through the SAME hook every
 *    relationship section uses (`useRelationshipSection`, so the direction is derived by
 *    `decideDirection` and held until it is a decision). Each located counterpart
 *    (`counterpart.geo`, projected server-side from its type's geo display role) is one
 *    NUMBERED pin; the first closed-vocabulary edge field rings it and fills the legend
 *    (`linking/linkedRows.ts`). One page of rows (`pageSize`, default 25, max 100) —
 *    pins beyond it are not drawn and the card says "showing N of M".
 *
 * A narrative location has no point of its own, so its map plots only the second. The
 * view FITS every marker (`geoExtent.fitPoints`; one marker is the old single-pin view at
 * the default zoom) and stays fitted until the reader zooms, pans or picks a pin; ⊡
 * fits again.
 *
 * ## The CARD is real. The TILES are the placeholder without a provider.
 *
 * Without a configured basemap there is no projection, so no honest position for any
 * pin: the tile is the dashed placeholder (its own copy, saying the PROVIDER is pending
 * rather than that data is missing) and the anchor pin is centred with an "indicative"
 * accessible name. Related pins need a projection more than the anchor does — they are
 * several — so without a provider they exist only in the card's pin list.
 *
 * ## The states a reader must be able to tell apart
 *
 * | State | testid | Means |
 * |---|---|---|
 * | tile placeholder | `map-tile-placeholder-{id}` | the PROVIDER is undecided. |
 * | no coordinate | `map-no-data-{id}` | the entity has no coordinate (no relationship source). |
 * | bound fields are not geo | `map-unbound-{id}` | the AUTHORING gap: fields bound, none geo, and NO profile. |
 * | no located counterparts | `map-related-none-{id}` | the relationship answered and nothing on it is placeable. |
 * | related rows in flight | `map-related-pending-{id}` | no answer yet — never drawn as one of the above. |
 * | entity not landed | `map-lines-pending-{id}` | no answer yet — never drawn as one of the above. |
 *
 * **The AUTHORING gap is the only state that blames a PERSON, so it has the strictest
 * preconditions.** It needs bound fields, a capability document that has ANSWERED and
 * that classifies this entity type, no geo-classified field among the bound ones — and
 * no relationship source, because a map with a profile has a second way to have pins and
 * is not "unbound" for lacking the first. A failed or non-classifying capabilities read
 * still falls to `map-no-data-{id}`: "no coordinate resolved" is true, "you bound the
 * wrong fields" is not something an unanswered read can say.
 *
 * ## Linking
 *
 * The map is a SUBSCRIBER on its `(relationshipType, direction)` link key: a hovered card,
 * table row or timeline bar raises its pin; a timeline brush dims pins whose every edge
 * lies outside the period; a `map-linked-cards` ⌖ centres the map on its pin. It registers
 * as a pan target while mounted WITH A BASEMAP, which is what lets a card's ⌖ render at
 * all — without a provider there is nothing for the press to move. It also
 * PUBLISHES hover from its own pins and its keyboard pin list, so focus moves the linked
 * highlight. `linking: false` takes it off the bus in both directions; its own
 * highlight still follows its own pins.
 *
 * ## Size
 *
 * `style.size` — `compact` (a 200px rail minimap), `standard` (default), `hero` — read by
 * `mapSizeOf` and mapped to LITERAL height classes (`mapSize.ts`). The in-place ⛶ remains,
 * one step taller, and is the escape hatch for a compact rail map.
 *
 * ## The expand is in place, not a modal
 *
 * Local state plus a LITERAL class swap (Tailwind has no safelist here). The expanded
 * surface is differentiated by **ring and shadow, never by colour**: `--surface-elevated-bg
 * === --surface-bg` in 56 of 56 theme × mode × reduceEffects combos.
 *
 * ## The capabilities read
 *
 * `enabled` only when the section binds fields, the entity type is known, AND the entity
 * has landed — which keeps it out of the page-open wave (`EAGER_SECTION_COUNT` is 2, so a
 * bound map can mount during page open). The relationship read is a section-wave read like
 * every relationship section's, and a map with no profile issues none of it — not even the
 * catalog (`useRelationshipSection`'s `enabled`).
 *
 * ## The header minimap depends on this section's ANCHOR, not on this component
 *
 * `StackedHeader` resolves `sectionAnchorId(mapSection.id)` against the pre-mount DOM —
 * `LazySection`'s skeleton carries the id its `<h2>` will. Nothing here
 * touches it, and nothing here introduces a second scroll offset.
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
  Maximize,
  Minus,
  Pencil,
  Plus,
  Shrink,
  X,
} from 'lucide-react';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { Button, Skeleton } from '@/shared/components/ui/primitives';
import { useEffectiveCapabilities, useEffectiveEditability } from '@/shared/api/capabilities';
import { getMapStyleUrl } from '@/config/awsConfig';
import { humanizeFieldName } from '../../components/entity-metadata-model';
import type { ViewComponentProps } from '../componentContract';
import { useEntityTypes } from '../../api';
import { LOCATION_FIELDS, type LocationValue } from '../../api/location';
import {
  useLinkedPan,
  usePublishPinBadges,
  useRegisterPanTarget,
  useSectionLink,
} from '../linking/LinkBusContext';
import { sectionLinkKey, type PinBadge } from '../linking/linkBus';
import {
  CATEGORY_SWATCH_CLASS,
  categoryFieldOf,
  categoryLegendOf,
  edgeValueLabel,
  isOutsideBrush,
} from '../linking/linkedRows';
import { relationshipProfileOf } from '../relationships/relationshipSectionModel';
import { useRelationshipSection } from '../relationships/useRelationshipSection';
import { SectionErrorState } from '../ViewSection';
import { SupportEmptyBlock, SupportGapBlock } from './SupportChrome';
import { LocationEditor } from './LocationEditor';
import { MapTile } from './MapTile';
import { fitPoints } from './geoExtent';
import { anchorMarkerOf, relatedPageSizeOf, relatedPointsOf, type MapMarker } from './mapModel';
import { MAP_NOMINAL_VIEWPORT, MAP_TILE_SIZE_CLASS, mapSizeOf } from './mapSize';
import {
  GEO_FIELD_TYPES,
  MAP_ZOOM,
  boundFieldNames,
  clampZoom,
  geoLines,
  geoPointOf,
} from './supportSectionModel';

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
 * count. The widths only differ so the block does not read as a solid slab.
 */
const GEO_LINE_SLOTS = ['70%', '45%', '35%'] as const;

/**
 * The least zoom a "show this pin" (a card's ⌖, or a pin in the keyboard list) moves to:
 * city scale, where two places in one metro area are already apart. Never zooms OUT —
 * a reader who has zoomed in further keeps their zoom.
 */
const PAN_MIN_ZOOM = 11;

/** The reader's own view, once they move it. `null` members = follow the fitted view. */
interface ViewOverride {
  center: { lat: number; lon: number } | null;
  zoom: number | null;
  /** The last link-bus pan request this map consumed. */
  panSeq: number | null;
}

export function MapSection({ section, entityId, entity, summary }: ViewComponentProps) {
  const { t } = useI18n('entities');

  const fields = boundFieldNames(section);
  const profile = relationshipProfileOf(section);
  // The Capabilities Contract's resolvable-type key is the entity TYPE NAME; either
  // page-open read teaches it, and `''` means "not yet".
  const typeToken = summary?.entityType ?? entity?.entityTypeId ?? '';
  /*
    GATED, on three things, and each term removes a read that could not have informed
    anything: bound fields (a section with none cannot have a geo-typed one), a type
    token (the document is keyed by entity TYPE NAME), and a LANDED entity (the
    classification only ever decides what to do with the entity's own metadata). The
    third term keeps it out of the page-open wave — `EntityViewRoute.parallel.test.tsx`
    pins that in both directions.
  */
  const needsCapabilities = fields.length > 0 && typeToken !== '' && entity !== undefined;
  const { data: capabilities } = useEffectiveCapabilities({ enabled: needsCapabilities });

  /**
   * Whether a bare field name is geo-classified for this entity type — matched against
   * {@link GEO_FIELD_TYPES} as a SET, per the field-type docs' warning that the vocabulary may grow.
   */
  const isGeoField = useCallback(
    (field: string): boolean => {
      const type = capabilities?.resolvableTypes?.[typeToken]?.keys?.[field]?.type;
      return typeof type === 'string' && GEO_FIELD_TYPES.has(type);
    },
    [capabilities, typeToken]
  );

  /**
   * Whether a capability document has ANSWERED and CLASSIFIES this entity type — the
   * whole precondition for the authoring accusation (see the module doc). Stronger than
   * `isSuccess`: an errored read has no entry, and a failed background refetch keeps the
   * last real classification.
   */
  const classifiesType = capabilities?.resolvableTypes?.[typeToken] !== undefined;

  const lines = geoLines(section, entity, isGeoField);
  // The plottable own point — the same resolver that produced the coordinates line, so
  // the anchor pin and the line are the same fact.
  const point = geoPointOf(section, entity, isGeoField);
  const mapStyleUrl = getMapStyleUrl();

  /*
    The RELATIONSHIP source. Called unconditionally (hook order cannot depend on the
    definition) and QUIET without a profile: no catalog read, no derivation, no section
    read — so a map that plots only its own point adds nothing to the page's reads.
  */
  const relationship = useRelationshipSection({
    section,
    entityId,
    entity,
    summary,
    previewSize: relatedPageSizeOf(profile),
    enabled: profile !== null,
  });
  const untitled = t('VIEW_RENDERER.UNTITLED_ENTITY');
  const categoryField = profile === null ? null : categoryFieldOf(profile, relationship.rows);
  const related = relatedPointsOf(relationship.rows, categoryField, untitled);
  const legend = categoryLegendOf(categoryField, relationship.rows);
  const relatedPending =
    profile !== null && (!relationship.isDirectionDecided || relationship.isPending);

  const anchor = anchorMarkerOf(point, '');
  const markers: MapMarker[] = anchor === null ? related.markers : [anchor, ...related.markers];

  // Linking: subscriber (hover, brush, pan) AND publisher (its own pins' hover).
  const linkKey = sectionLinkKey(
    section,
    profile?.relationshipType,
    relationship.direction,
    relationship.isDirectionDecided
  );
  const link = useSectionLink(linkKey);
  const pan = useLinkedPan(linkKey);
  // A pan target only with a basemap: without one there is no projection, so centring
  // would move nothing a reader can see, and a card's ⌖ would be a dead press.
  useRegisterPanTarget(mapStyleUrl !== null ? linkKey : null);
  /** The pin this map's OWN pointer or keyboard focus is on — linked or not. */
  const [ownHover, setOwnHover] = useState<string | null>(null);
  /** The related pins the basemap draws as their own number, as `MapTileImpl` reports. */
  const [drawnPinIds, setDrawnPinIds] = useState<readonly string[]>([]);
  const highlightedId = ownHover ?? link.hover;
  const dimmedIds = new Set(
    related.markers
      .filter((marker) => isOutsideBrush(marker.periods ?? [], link.brush))
      .map((marker) => marker.id)
  );
  const hoverPin = (id: string | null) => {
    setOwnHover(id);
    link.publishHover(id);
  };

  /*
    Edit mode. Gated on the same two keys the metadata card
    uses — the type's geoPoint field is editable per the capabilities document, AND the
    caller holds `write` on the type's governed namespace — plus a landed entity. The
    namespace comes from the catalog (`sourceSchemaId`); the server re-resolves it, so this
    is an affordance gate, not an authorization. Capabilities-driven, not name-driven.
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

  const size = mapSizeOf(section);
  const [isExpanded, setExpanded] = useState(false);
  const [copied, setCopied] = useState(false);

  /*
    THE VIEW. Fitted to every marker until the reader moves it: `override` holds only
    what they chose (a zoom, a centre), so the fit keeps following the data as rows land
    and the box changes size, and ⊡ is "forget the override".
  */
  const fitted = fitPoints(
    markers,
    MAP_NOMINAL_VIEWPORT[size][isExpanded ? 'expanded' : 'collapsed']
  );
  const [override, setOverride] = useState<ViewOverride>(() => ({
    center: null,
    zoom: null,
    // A pan requested before this map mounted is history, not a request to it.
    panSeq: pan?.seq ?? null,
  }));
  const zoom = override.zoom ?? fitted?.zoom ?? MAP_ZOOM.default;
  const center = override.center ?? (fitted === null ? null : { lat: fitted.lat, lon: fitted.lon });
  const isFitted = override.center === null && override.zoom === null;

  /** Centre on one pin, at city scale or closer. */
  const showPin = (target: MapMarker, panSeq: number | null = override.panSeq) =>
    setOverride({
      center: { lat: target.lat, lon: target.lon },
      zoom: Math.max(zoom, PAN_MIN_ZOOM),
      panSeq,
    });

  /*
    A PAN REQUEST from a linked card (⌖). Consumed during render — the "store information
    from previous renders" pattern — so the map moves in the same commit as the request
    rather than one effect later. A request for a counterpart this map has no pin for
    (it is unlocated, or past this map's page) is consumed without moving.
  */
  if (pan !== null && pan.seq !== override.panSeq) {
    const target = related.markers.find((marker) => marker.id === pan.counterpartId);
    if (target === undefined) setOverride({ ...override, panSeq: pan.seq });
    else showPin(target, pan.seq);
  }

  /**
   * The Copy-GPS reset timer's handle, so unmounting can cancel it — a timer left
   * running fires into an unmounted tree when a reader copies and navigates inside two
   * seconds (F-9). `asset-detail/components/panels/MetadataField.tsx` has the same
   * omission and is recorded rather than edited from here.
   */
  const resetTimer = useRef<ReturnType<typeof setTimeout> | null>(null);
  useEffect(
    () => () => {
      if (resetTimer.current !== null) clearTimeout(resetTimer.current);
    },
    []
  );

  /**
   * Copy GPS — the local-flag convention from `MetadataField.tsx`: write, a `copied`
   * flag reset after 2s, and a logged warning on rejection.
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
  const showRealMap = markers.length > 0 && mapStyleUrl !== null && center !== null;
  /*
    Linked cards wear the number of the pin they name (link bus `pins`). Only the pins
    the real map is DRAWING right now: none on the placeholder, none still loading, none
    merged into a cluster — a card must never show a number the reader cannot find here.
  */
  const pinBadges: Record<string, PinBadge> = {};
  if (showRealMap) {
    for (const marker of related.markers) {
      if (marker.index !== undefined && drawnPinIds.includes(marker.id)) {
        pinBadges[marker.id] = { index: marker.index, slot: marker.slot ?? null };
      }
    }
  }
  usePublishPinBadges(linkKey, pinBadges);
  /*
    The AUTHORING gap: fields ARE bound, a capability document has ANSWERED and
    classifies this entity type, none of the bound fields is geo-classified — and there
    is no relationship source. Every term is a precondition of the accusation; see the
    module doc. A section with no bound fields is EMPTY, not unbound.
  */
  const isUnbound =
    !hasCoordinate &&
    profile === null &&
    needsCapabilities &&
    classifiesType &&
    !fields.some((field) => isGeoField(field));

  const pinName = (marker: MapMarker) =>
    marker.category && legend
      ? t('VIEW_RENDERER.MAP_PIN_RELATED_CATEGORY', {
          index: marker.index,
          title: marker.label,
          category: edgeValueLabel(t, legend.field, marker.category),
        })
      : t('VIEW_RENDERER.MAP_PIN_RELATED', { index: marker.index, title: marker.label });

  const inBrush = related.markers.length - dimmedIds.size;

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
        {markers.length > 1 ? (
          // ⊡ — back to the view that shows every pin. Disabled while already there, so
          // it is never a press that does nothing.
          <Button
            variant="ghost"
            size="sm"
            onPress={() =>
              setOverride((current) => ({ center: null, zoom: null, panSeq: current.panSeq }))
            }
            isDisabled={isFitted}
            aria-label={t('VIEW_RENDERER.MAP_FIT_ALL')}
            data-testid={`map-fit-${section.id}`}
            className="h-6 min-w-0 px-1.5"
          >
            <Maximize aria-hidden="true" className="size-3" />
          </Button>
        ) : null}
        <Button
          variant="ghost"
          size="sm"
          onPress={() => setOverride((current) => ({ ...current, zoom: clampZoom(zoom - 1) }))}
          isDisabled={zoom <= MAP_ZOOM.min}
          aria-label={t('VIEW_RENDERER.MAP_ZOOM_OUT')}
          data-testid={`map-zoom-out-${section.id}`}
          className="h-6 min-w-0 px-1.5"
        >
          <Minus aria-hidden="true" className="size-3" />
        </Button>
        {/*
          The zoom READOUT — what makes the two buttons not dead. It is observable here
          and on `data-map-zoom` below, and each button disables at its bound.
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
          onPress={() => setOverride((current) => ({ ...current, zoom: clampZoom(zoom + 1) }))}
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
        data-map-size={size}
        data-marker-count={markers.length}
        // Which arm produced the OWN coordinate (`geoPoint`, or `none`).
        data-geo-source={lines.source ?? 'none'}
        className={clsx(
          TILE_GROUND,
          isExpanded ? MAP_TILE_SIZE_CLASS[size].expanded : MAP_TILE_SIZE_CLASS[size].collapsed,
          // Differentiated by RING and SHADOW, never by background: the elevated
          // surface token is byte-identical to the card tier in 56/56 combos.
          isExpanded && 'shadow-lg ring-1 ring-[var(--color-primary)]'
        )}
      >
        {showRealMap ? (
          <MapTile
            markers={markers}
            center={center ?? undefined}
            styleUrl={mapStyleUrl}
            zoom={zoom}
            // Functional updates throughout: a wheel zoom fires `move` and `zoom` in one
            // tick, and an object update built from this render's state would drop the
            // centre the `move` handler queued.
            onZoomChange={(next) =>
              setOverride((current) => ({ ...current, zoom: clampZoom(next) }))
            }
            // Only a map with places to compare is pannable by hand; the single
            // location card keeps its point centred, as it always has.
            onCenterChange={
              related.markers.length > 0
                ? (next) => setOverride((current) => ({ ...current, center: next }))
                : undefined
            }
            sectionId={section.id}
            highlightedId={highlightedId}
            dimmedIds={dimmedIds}
            onMarkerHover={hoverPin}
            onDrawnPinsChange={setDrawnPinIds}
          />
        ) : relatedPending && mapStyleUrl !== null && anchor === null ? (
          // A relationship read in flight is not "no provider" and not "no places": a
          // neutral pulse in the ground the map will paint into.
          <div
            data-testid={`map-related-pending-${section.id}`}
            aria-hidden="true"
            className="absolute inset-0 animate-pulse bg-ev-marker-ground"
          />
        ) : (
          <>
            {/* The provider-undecided / no-style state. Says the PROVIDER is pending,
                not that data is absent. Shown only when no real map can render. */}
            <span
              data-testid={`map-tile-placeholder-${section.id}`}
              className={clsx(
                'flex flex-col items-center gap-1 px-3 text-center text-ev-micro-muted',
                // The pin below is absolutely centred and MUST stay there (no projection,
                // no honest position), so the caption yields rather than the pin — the
                // ring was drawn straight through the label otherwise (found on ml-dev5).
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
                no honest position — the accessible name says the placement is indicative.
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

      {related.markers.length > 0 ? (
        /*
          The KEYBOARD path to the pins. Pins on the canvas are `aria-hidden` and
          not focusable — a hundred tab stops in marker DOM order would be noise — so this
          visually hidden list mirrors them. Focus raises the pin (and publishes the linked
          highlight); activating one centres the map on it.
        */
        <ul
          role="list"
          aria-label={t('VIEW_RENDERER.MAP_PIN_LIST_LABEL')}
          data-testid={`map-pin-list-${section.id}`}
          className="sr-only"
        >
          {related.markers.map((marker) => (
            <li key={marker.id}>
              <button
                type="button"
                data-testid={`map-pin-button-${section.id}-${marker.index}`}
                onFocus={() => hoverPin(marker.id)}
                onBlur={() => hoverPin(null)}
                onClick={() => showPin(marker)}
              >
                {pinName(marker)}
              </button>
            </li>
          ))}
        </ul>
      ) : null}

      {legend !== null && related.markers.length > 0 ? (
        <ul
          role="list"
          aria-label={t('VIEW_RENDERER.MAP_LEGEND_LABEL', {
            field: humanizeFieldName(legend.field),
          })}
          data-testid={`map-legend-${section.id}`}
          data-legend-field={legend.field}
          className="flex list-none flex-wrap items-center gap-x-3 gap-y-1"
        >
          {legend.entries.map((entry) => (
            <li
              key={entry.value}
              data-testid={`map-legend-entry-${section.id}-${entry.value}`}
              data-category-slot={entry.slot}
              className="flex items-center gap-1 text-micro-1 text-text-secondary"
            >
              <span
                aria-hidden="true"
                className={clsx(
                  'size-2.5 shrink-0 rounded-full',
                  CATEGORY_SWATCH_CLASS[entry.slot]
                )}
              />
              {edgeValueLabel(t, legend.field, entry.value)}
            </li>
          ))}
          {legend.otherCount > 0 ? (
            <li
              data-testid={`map-legend-other-${section.id}`}
              className="text-micro-1 text-ev-micro-muted"
            >
              {t('VIEW_RENDERER.MAP_LEGEND_OTHER', { count: legend.otherCount })}
            </li>
          ) : null}
        </ul>
      ) : null}

      {link.brush !== null && related.markers.length > 0 ? (
        // Why some pins are faded, said in words — and the way out of it.
        <div
          data-testid={`map-brush-${section.id}`}
          className="flex items-center gap-1.5 text-micro-1 text-ev-micro-muted"
        >
          <span>
            {t('VIEW_RENDERER.MAP_BRUSH_ACTIVE', {
              active: inBrush,
              total: related.markers.length,
            })}
          </span>
          <Button
            variant="ghost"
            size="sm"
            onPress={() => link.publishBrush(null)}
            aria-label={t('VIEW_RENDERER.LINK_BRUSH_CLEAR')}
            data-testid={`map-brush-clear-${section.id}`}
            className="h-5 min-w-0 px-1"
          >
            <X aria-hidden="true" className="size-3" />
          </Button>
        </div>
      ) : null}

      {entity === undefined ? (
        /*
          The entity read has not answered. NOT one of the states — see the module doc.
          Three text-line slots rather than a `sectionSkeleton*` height: this sits UNDER
          the control row and the tile the card is already drawing.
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
          {profile !== null ? (
            relationship.isError ? (
              <SectionErrorState onRetry={relationship.refetch} />
            ) : relatedPending ? null : related.markers.length > 0 || hasCoordinate ? (
              <RelatedFooter
                sectionId={section.id}
                shown={relationship.rows.length}
                total={relationship.total}
                overflow={relationship.footer.show}
                unlocated={related.unlocated}
              />
            ) : (
              // The relationship ANSWERED and nothing on it is placeable — a fact about
              // the data, never "unbound": a profile IS a source.
              <SupportEmptyBlock
                testId={`map-related-none-${section.id}`}
                title={t('VIEW_RENDERER.MAP_RELATED_NONE')}
                description={
                  relationship.isEmpty
                    ? t('VIEW_RENDERER.MAP_RELATED_EMPTY_DESC')
                    : t('VIEW_RENDERER.MAP_RELATED_NONE_DESC')
                }
              />
            )
          ) : hasCoordinate ? null : isUnbound ? (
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

/**
 * What the relationship half could NOT draw, said out loud: rows past the page ("showing
 * N of M" — the "pins beyond the first page are not drawn and the card says so") and
 * linked entities with no coordinate. Renders nothing when neither applies.
 */
function RelatedFooter({
  sectionId,
  shown,
  total,
  overflow,
  unlocated,
}: {
  sectionId: string;
  shown: number;
  total: number;
  overflow: boolean;
  unlocated: number;
}) {
  const { t } = useI18n('entities');
  if (!overflow && unlocated === 0) return null;
  return (
    <div
      data-testid={`map-related-footer-${sectionId}`}
      className="space-y-0.5 border-t border-[var(--surface-border)] pt-1.5 text-micro-1 text-ev-micro-muted"
    >
      {overflow ? (
        <p data-testid={`map-showing-${sectionId}`}>
          {t('VIEW_RENDERER.MAP_SHOWING', { shown, total })}
        </p>
      ) : null}
      {unlocated > 0 ? (
        <p data-testid={`map-unlocated-${sectionId}`}>
          {t('VIEW_RENDERER.MAP_UNLOCATED', { count: unlocated })}
        </p>
      ) : null}
    </div>
  );
}
