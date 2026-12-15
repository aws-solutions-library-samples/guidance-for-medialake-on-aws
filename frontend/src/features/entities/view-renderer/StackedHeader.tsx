/**
 * `StackedHeader` — the `stacked` arrangement's identity block ("Arrangement B").
 *
 * DESIGN: `margin-bottom: 18px`, gap 16px — photo 190px @16/10 · title / badges /
 * description (desc `max-width: 560px`) + address line (mono coordinates + timezone)
 * · minimap 230px @16/9.
 *
 * ## A SIBLING of the content region, never a child
 *
 * Same rule as the page header row, and it matters more here: this block contains a
 * 190px photo, which is exactly the kind of element that wins an LCP. Inside
 * `entity-view-content-region` it would become the *content* region's LCP and the LCP target
 * would silently start measuring the header. Asserted negatively in
 * `__tests__/header.test.tsx`.
 *
 * ## The minimap
 *
 * Renders **iff the view contains a visible `map` section** (`mapSectionFor` over the
 * already-filtered sections — a `visible: false` map is not in the view as rendered,
 * so it produces no minimap). Clicking scrolls to that section's anchor via Story
 * 1.10's `sectionAnchorId`; the sticky-chrome offset comes from the `scroll-margin-top`
 * the ANCHOR already carries, so this file introduces no offset of its own.
 *
 * The click works for a **deferred** map section — the normal case, since DESIGN puts
 * the map below the fold and only the first `EAGER_SECTION_COUNT` sections mount
 * eagerly — because `LazySection`'s skeleton answers to the same anchor id its `<h2>`
 * will. The scroll runs against the pre-mount DOM and the section's own observer
 * mounts it on arrival. That dependency is load-bearing: strip the skeleton's id and
 * this becomes a button that does nothing at all.
 *
 * **The tile surface is a labelled placeholder.** The map component does not exist
 * yet, and the minimap is a *preview of that section* — same provider, same data, no
 * independent tile stack (DESIGN) — so it cannot render tiles before the section can.
 * What is real here and must survive the map component landing: the conditional, the
 * click-through target, and the fact that it is non-interactive as a map.
 *
 * ## Description and address
 *
 * Read from `entity.metadata` through the documented
 * `STACKED_HEADER_METADATA_KEYS` convention — the contract's closed `header` object
 * has no `descriptionBinding` / `addressBindings`, so there is no authorable channel
 * for either yet. Each part is omitted when absent (the partial state), so a
 * type with none of these fields renders title + badges and nothing else.
 */

import { isEntityWritable } from '../model/activityModel';
import { clsx } from 'clsx';
import { MapPin, Minus, Pencil, Plus } from 'lucide-react';
import { useCallback, useMemo, useState } from 'react';
import { useI18n } from '@/i18n';
import { getMapStyleUrl } from '@/config/awsConfig';
import { useEffectiveCapabilities, useEffectiveEditability } from '@/shared/api/capabilities';
import { Button } from '@/shared/components/ui/primitives';
import { useEntityTypes, type ContextSummary } from '../api';
import { LOCATION_FIELDS, type LocationValue } from '../api/location';
import type { Entity } from '../types';
import { HeaderBadges } from './HeaderBadges';
import { InterviewTiming, InterviewTitleLink } from './InterviewTiming';
import { interviewSpanOf } from '../model/interviewSpan';
import { EntityAliases } from './EntityAliases';
import { EntityWebSources } from './EntityWebSources';
import { mapSectionFor } from './headerAffordances';
import {
  STACKED_HEADER_METADATA_KEYS,
  resolveBinding,
  resolveFirstMetadataKey,
} from './headerBindings';
import { KeyArt } from './KeyArt';
import { FeatureMediaPlayer } from './FeatureMediaPlayer';
import type { EntityCardArt } from '../model/entityCard';
import { MapTile } from './support/MapTile';
import { ANCHOR_MARKER_ID } from './support/mapModel';
import { LocationEditor } from './support/LocationEditor';
import { viewForPlace } from './support/geoExtent';
import {
  GEO_FIELD_TYPES,
  MAP_ZOOM,
  clampZoom,
  formatCoordinates,
  humanizePlaceType,
  geoPointOf,
} from './support/supportSectionModel';
import { useViewSurface } from './ViewSurfaceContext';
import type { KeyArtWriteTarget } from './metadata/metadataSectionModel';
import type { ViewDefinitionBody, ViewSectionDefinition } from './types';
import { keyArtDisabledMessage, useHeaderModel } from './useHeaderModel';
import { useCuedPosterResolver } from '../model/cuedPoster';
import { readAnalysisStatus, readInterviewParts } from '../model/analysisStatus';

/** The `summaryReason` values the note can word; anything else reads as `other`. */
const SUMMARY_NOTE_REASONS = new Set([
  'closed_without_model',
  'transcript_unavailable',
  'summary_rejected',
  'model_error',
  'disabled',
]);

/**
 * The i18n key explaining why a final interview has no generated summary, or `null`.
 *
 * The live pipeline records `summaryStatus` / `summaryReason` beside the description
 * (flat, or in `entity.interview`; `resolveBinding` reads both). Only `not_run` and
 * `skipped` say "no summary was written"; `pending` and `summarized` need no note, and an
 * entity that never had a summary step carries neither key.
 */
function summaryNoteKey(entity: Entity | undefined): string | null {
  const status = resolveBinding(entity, 'summaryStatus');
  if (status !== 'not_run' && status !== 'skipped') return null;
  const reason = resolveBinding(entity, 'summaryReason');
  const known = reason !== null && SUMMARY_NOTE_REASONS.has(reason) ? reason : 'other';
  return `DETAIL.SUMMARY_NOT_GENERATED.${known.toUpperCase()}`;
}

interface StackedHeaderProps {
  entityId: string;
  entity?: Entity;
  summary?: ContextSummary;
  body: ViewDefinitionBody | null | undefined;
  /** Already-filtered visible sections — the header reads the `map` section's bindings. */
  sections: readonly ViewSectionDefinition[];
}

/**
 * The header map panel's rendered size, in CSS px, used to fit a place's extent.
 *
 * Approximates the panel at the target desktop width: two fifths of the header row
 * (`@min-[1024px]:w-2/5`) at `aspect-[5/4]`. An approximation is fine and deliberate:
 * it only picks the opening zoom, and being one step out is invisible next to the bug it
 * fixes (a country shown as its capital).
 */
const HEADER_MAP_VIEWPORT_PX = { width: 520, height: 416 };

export function StackedHeader({ entityId, entity, summary, body, sections }: StackedHeaderProps) {
  const { t } = useI18n('entities');
  const model = useHeaderModel(entity, summary, body);
  // One art, so one filmstrip read — and none at all unless the art carries a cue.
  const cuedPosterFor = useCuedPosterResolver([model.art]);
  const keyArtBlocked = keyArtDisabledMessage(model);
  // See `IdentityRail`: the picker is page-level, so it comes from the surface
  // context rather than from a prop threaded through the route.
  const surface = useViewSurface();

  const conventionDescription = resolveBinding(entity, STACKED_HEADER_METADATA_KEYS.description);
  // The closed `header` contract has no `descriptionBinding`, so the description block
  // below is convention-driven and drawn for every stacked view. A view that ALSO binds
  // `description` as its subtitle therefore printed the SAME sentence twice, stacked —
  // which is what the shipped `location-entity-view` seed does
  // (`subtitleBindings: ["description"]`), found rendering doubled on a dev environment.
  // The authored channel wins and the convention block yields, so this stays correct for
  // tenant-authored views too rather than being patched one seed at a time.
  const description = conventionDescription === model.subtitle ? null : conventionDescription;
  const summaryNote = summaryNoteKey(entity);
  const address = resolveFirstMetadataKey(entity, STACKED_HEADER_METADATA_KEYS.address);
  const timezone = resolveFirstMetadataKey(entity, STACKED_HEADER_METADATA_KEYS.timezone);
  const placeType = resolveFirstMetadataKey(entity, STACKED_HEADER_METADATA_KEYS.placeType);
  const placeParts = (
    [
      ['locality', 'VIEW_RENDERER.PLACE_LOCALITY'],
      ['region', 'VIEW_RENDERER.PLACE_REGION'],
      ['postalCode', 'VIEW_RENDERER.PLACE_POSTAL_CODE'],
      ['countryCode', 'VIEW_RENDERER.PLACE_COUNTRY_CODE'],
    ] as const
  )
    .map(([key, label]) => ({
      key,
      label,
      value: resolveFirstMetadataKey(entity, STACKED_HEADER_METADATA_KEYS[key]),
    }))
    .filter((part): part is { key: typeof part.key; label: typeof part.label; value: string } =>
      Boolean(part.value)
    );

  // The header map (right column) and the coordinates LINE share one point. It
  // comes from `geoPointOf`, the SAME resolver the map card uses, with its ONE arm:
  // the view's `map` section's bound fields, classified against the capabilities
  // document (`isGeoField`), so a compiled `geoPoint` stored under a schema
  // namespace (`metadata[schemaId].coordinates = {lat, lon}`) resolves. The former
  // second arm — the `latitude`/`longitude` string convention — was removed with
  // Field-name guessing is not allowed for geo fields. Capabilities is read only when a map section actually binds fields,
  // so a view with no map adds no page-open read.
  //
  // It replaces the former "map preview" placeholder AND the redundant content-region
  // map section — `ViewComposition` filters the `map` section out of the stacked
  // content region so only this renders. A real map needs a plottable coordinate and
  // a configured basemap; without either the right column simply does not draw (the
  // coordinate still shows in the address line), so nothing regresses on a
  // no-coordinate or no-provider entity.
  const headerMapSection = mapSectionFor(sections);
  const typeToken = entity?.entityTypeId ?? summary?.entityType ?? '';
  const mapFields = (headerMapSection?.bindings?.fields ?? []) as string[];
  const needsCapabilities = mapFields.length > 0 && typeToken !== '' && entity !== undefined;
  const { data: capabilities } = useEffectiveCapabilities({ enabled: needsCapabilities });
  const isGeoField = useCallback(
    (field: string): boolean => {
      const type = capabilities?.resolvableTypes?.[typeToken]?.keys?.[field]?.type;
      return typeof type === 'string' && GEO_FIELD_TYPES.has(type);
    },
    [capabilities, typeToken]
  );
  const headerMapPoint = geoPointOf(
    (headerMapSection ?? {
      id: 'entity-view-header-map',
      component: 'map',
      fields: [],
    }) as ViewSectionDefinition,
    entity,
    isGeoField
  );
  // The ONE formatter, so the header line, the card line and Copy GPS agree.
  const coordinates = headerMapPoint === null ? null : formatCoordinates(headerMapPoint);
  const hasAddressLine =
    address !== null || coordinates !== null || timezone !== null || placeType !== null;

  const mapStyleUrl = getMapStyleUrl();
  const showHeaderMap = headerMapPoint !== null && mapStyleUrl !== null;

  /** The reader's own zoom, once they touch +/-. `null` = follow the place's extent. */
  const [zoomOverride, setZoomOverride] = useState<number | null>(null);
  const [editingLocation, setEditingLocation] = useState(false);

  /*
    The stacked arrangement moves the map into this
    header and `ViewComposition` drops the content-region `MapSection` — which carried the
    edit affordance — so on the shipped location view the ONLY place a user can open the
    editor is here. Same two-key gate as `MapSection`: the type declares a geoPoint field
    editable per the capabilities document AND the caller holds `write` on the type's
    namespace. The namespace comes from the type catalog (`sourceSchemaId`); the server
    re-resolves it and never trusts the client's copy.
  */
  const { data: entityTypes } = useEntityTypes({ enabled: entity !== undefined });
  const locationNamespace =
    entityTypes?.find((o) => o.id === (entity?.entityTypeId ?? typeToken))?.sourceSchemaId ?? null;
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
    locationNamespace !== null &&
    geoFieldName !== null &&
    canWriteNamespace(locationNamespace) &&
    isFieldEditable(typeToken, locationNamespace, geoFieldName);

  const storedLocation = useMemo<LocationValue>(() => {
    if (entity === undefined || locationNamespace === null) return {};
    const payload = entity.metadata?.[locationNamespace];
    if (payload === null || typeof payload !== 'object') return {};
    const record = payload as Record<string, unknown>;
    const out: LocationValue = {};
    for (const key of LOCATION_FIELDS) {
      const from = key === 'coordinates' ? (geoFieldName ?? 'coordinates') : key;
      const value = record[from];
      if (key === 'coordinates') {
        const lat = (value as { lat?: unknown } | undefined)?.lat;
        const lon = (value as { lon?: unknown } | undefined)?.lon;
        if (lat != null && lon != null) out.coordinates = { lat: Number(lat), lon: Number(lon) };
      } else if (key === 'mapView') {
        if (Array.isArray(value)) out.mapView = value.map(Number);
      } else if (typeof value === 'string') {
        (out as Record<string, unknown>)[key] = value;
      }
    }
    return out;
  }, [entity, locationNamespace, geoFieldName]);

  /*
    The view the map opens at. A geocoder answers a coarse query with a representative
    POINT — Amazon Location returns Washington DC for "United States" and Paris for
    "France" — so centring on `coordinates` alone shows a city and presents it as the
    country. When the lookup stored an EXTENT (`mapView`), the map opens fitted to that
    box instead: the country's own centre at the country's own scale.

    `zoomOverride` (not an initialised `useState`) is what keeps this correct while the
    entity is still loading: the extent arrives with the entity, several renders after
    mount, and state initialised at mount would have already missed it. Once the reader
    touches +/- their choice wins, which is why the override is separate rather than the
    derived value being written back into state.
  */
  const openingView = viewForPlace(headerMapPoint, storedLocation.mapView, HEADER_MAP_VIEWPORT_PX);
  const effectiveZoom = zoomOverride ?? openingView?.zoom ?? MAP_ZOOM.default;

  // `header.mediaSize` (contract default `compact`). `feature` is the Interview page's
  // shape: the identity media — its primary video, cued to the interview's start —
  // claims roughly half the header on the LEFT at its authored aspect, and the title
  // block sits beside it top-aligned rather than vertically centred, so a two-line
  // title and its description read from the top of the video down. Read here and
  // nowhere else: the rail arrangement's width is fixed by design.
  const isFeatureMedia = body?.header?.mediaSize === 'feature';

  // A playable primary asset on a `feature` header gets its own player.
  const featurePlayable =
    isFeatureMedia &&
    (model.art.kind === 'video' || model.art.kind === 'audio') &&
    model.art.assetId !== null
      ? (model.art as EntityCardArt & { kind: 'video' | 'audio'; assetId: string })
      : null;
  // The header's key art, optionally framing a player the caller owns. When it frames
  // the feature player, the player's wrapper carries the width steps and the frame fills it.
  const renderKeyArt = (media: React.ReactNode | undefined) => (
    <KeyArt
      media={media}
      src={model.thumbnail ?? model.faceArt}
      monogram={model.monogram}
      slug={model.identity.slug}
      title={model.title}
      // A playable primary asset makes the header photo a poster + pooled
      // inline player (the card rule, resolved once in useHeaderModel).
      art={model.art}
      // The frame at the interview's in point, so the header still and the playhead
      // agree before anything is armed.
      cuedPosterUrl={cuedPosterFor(model.art)}
      aspectClass={model.aspectClass}
      canChange={model.canChangeKeyArt}
      // See `IdentityRail` — the same two eligibility gates (no field/schema, or
      // no write grant on the namespace), because exactly one of the two headers
      // renders per page and they must not word the same state two ways.
      changeDisabledReason={keyArtBlocked ? t(keyArtBlocked.key, keyArtBlocked.vars) : null}
      onChangeKeyArt={
        keyArtBlocked !== null || model.keyArtTarget === null
          ? undefined
          : () => surface.openAssetPicker(model.keyArtTarget as KeyArtWriteTarget)
      }
      size={isFeatureMedia ? 'md' : 'sm'}
      className={
        media !== undefined
          ? 'w-full'
          : clsx(
              'w-full shrink-0',
              // Half the header, and it KEEPS GROWING on a bigger display — but in capped
              // steps, so it never becomes a cinema screen with the title stranded beside it.
              //
              // A single 720px cap made the player stop growing at roughly a 1440px window
              // while the page around it kept widening, which reads as a small video on a big
              // monitor. The steps track the CONTAINER rather than the viewport (see
              // `PAGE_CONTAINER_CLASS`), so the same rule holds whatever the nav is doing.
              isFeatureMedia
                ? [
                    '@min-[1024px]:w-1/2 @min-[1024px]:max-w-[720px]',
                    '@min-[1440px]:max-w-[880px]',
                    '@min-[1800px]:max-w-[1040px]',
                  ]
                : '@min-[1024px]:w-[190px]'
            )
      }
      data-testid="entity-view-stacked-photo"
    />
  );

  return (
    <div
      data-testid="entity-view-stacked-header"
      data-media-size={isFeatureMedia ? 'feature' : 'compact'}
      className={clsx(
        'mb-[18px] flex flex-col gap-4 @min-[1024px]:flex-row',
        isFeatureMedia
          ? '@min-[1024px]:items-start @min-[1024px]:gap-6'
          : '@min-[1024px]:items-center'
      )}
    >
      {featurePlayable ? (
        // `feature` with a playable primary asset: the header's own player, built on the
        // same player foundation as asset detail (see `FeatureMediaPlayer`). Compact
        // headers and image/map art keep the key art exactly as before.
        <FeatureMediaPlayer
          art={featurePlayable}
          title={model.title}
          posterUrl={cuedPosterFor(model.art)}
          className={clsx(
            'w-full shrink-0',
            '@min-[1024px]:w-1/2 @min-[1024px]:max-w-[720px]',
            '@min-[1440px]:max-w-[880px]',
            '@min-[1800px]:max-w-[1040px]'
          )}
          renderFrame={(player) => renderKeyArt(player)}
        />
      ) : (
        renderKeyArt(undefined)
      )}

      <div className="min-w-0 flex-1 space-y-3 text-left">
        {/* The page's `h1` in this arrangement — exactly one of the rail's and this
            renders per page, so the outline stays h1 → h2. Enlarged per request:
            the location title is the page's anchor, so it now leads at display size. */}
        <h1
          data-testid="entity-view-title"
          // Two lines, then an ellipsis: an interview's title is a sentence ("Budget
          // interview with the Finance Minister on the spring statement"), and a header
          // that grows a line per clause pushes the description below the video's fold.
          // The full title stays in `title` for hover and in the document title.
          title={model.title}
          className="line-clamp-2 text-[28px] font-extrabold leading-[1.15] tracking-tight text-text @min-[1024px]:text-[34px]"
        >
          {/* An interview's title opens its programme at the interview's start. */}
          <InterviewTitleLink entity={entity}>{model.title}</InterviewTitleLink>
        </h1>
        {model.subtitle !== null ? (
          <p data-testid="entity-view-subtitle" className="text-[14px] text-text-secondary">
            {model.subtitle}
          </p>
        ) : null}
        <EntityAliases aliases={entity?.aliases} data-testid="entity-view-stacked-aliases" />
        <HeaderBadges
          boundBadges={model.boundBadges}
          stateChips={model.stateChips}
          identity={entity}
          analysisStatus={readAnalysisStatus(entity)}
          // The timing row below shows the parts as links; not twice.
          interviewParts={entity && interviewSpanOf(entity) ? null : readInterviewParts(entity)}
          data-testid="entity-view-stacked-badges"
        />
        <InterviewTiming entity={entity} data-testid="entity-view-stacked-interview-timing" />
        {/*
          No provenance line here: who made the entity and with which prompts is
          stated once, in the Provenance & activity panel the header opens.
        */}
        <EntityWebSources
          metadata={entity?.metadata}
          entityId={entityId}
          data-testid="entity-view-stacked-web-sources"
        />
        {description !== null ? (
          <p
            data-testid="entity-view-stacked-description"
            // the design system's 560px measure, scaled up with the enlarged title. Plain text
            // children — metadata-sourced and therefore untrusted.
            // Never clamped: this is where an interview's full summary is read.
            className="max-w-[620px] whitespace-pre-line break-words text-[13.5px] leading-relaxed text-text-secondary"
          >
            {description}
          </p>
        ) : null}
        {summaryNote !== null ? (
          <p
            data-testid="entity-view-summary-note"
            className="max-w-[620px] text-[12px] italic text-ev-micro-muted"
          >
            {t(summaryNote)}
          </p>
        ) : null}
        {hasAddressLine ? (
          <div
            data-testid="entity-view-stacked-address"
            className="flex flex-wrap items-center gap-x-3 gap-y-1.5 text-[13px] text-ev-micro-muted"
          >
            {address !== null ? <span>{address}</span> : null}
            {/* Mono for machine values, per the design system's address line. */}
            {coordinates !== null ? (
              <span
                data-testid="entity-view-stacked-coordinates"
                className="font-mono font-semibold"
              >
                {coordinates}
              </span>
            ) : null}
            {timezone !== null ? (
              <span data-testid="entity-view-stacked-timezone" className="font-mono font-semibold">
                {timezone}
              </span>
            ) : null}
            {/* Labelled, because "Street" alone beside an address reads as part of it. */}
            {placeType !== null ? (
              <span data-testid="entity-view-stacked-placetype">
                {t('VIEW_RENDERER.PLACE_TYPE', { type: humanizePlaceType(placeType) })}
              </span>
            ) : null}
          </div>
        ) : null}
        {placeParts.length > 0 ? (
          <dl
            data-testid="entity-view-stacked-place-parts"
            className="flex flex-wrap items-baseline gap-x-4 gap-y-1 text-[12.5px]"
          >
            {placeParts.map((part) => (
              <div
                key={part.key}
                className="flex items-baseline gap-1.5"
                data-testid={`entity-view-stacked-place-${part.key}`}
              >
                <dt className="text-ev-micro-muted">{t(part.label)}</dt>
                <dd className="text-text-secondary">{part.value}</dd>
              </div>
            ))}
          </dl>
        ) : null}
      </div>

      {showHeaderMap ? (
        // The interactive location map, right-aligned and vertically centred against the
        // title block (the parent row is `items-center`). It takes TWO FIFTHS of the
        // header, wider than tall (`aspect-[5/4]`), because on a place's page the map is
        // the most identifying picture and a 340px square read as a thumbnail; half the
        // header was too dominant (reviewed 2026-10-21: about 515×412 at a 1440px window,
        // halfway between the old 380 square and a 644×429 half). Beside a `feature` key
        // art, which already claims the left half, it stays the compact square so the
        // title keeps room. On narrow screens it becomes a full-width panel below the
        // title. Zoom is header-local state, wired to the map's own scroll/pinch so the
        // two stay in sync; a compact overlaid +/- gives button control without section
        // chrome.
        <div
          data-testid="entity-view-header-map"
          data-map-size={isFeatureMedia ? 'compact' : 'wide'}
          className={clsx(
            'relative w-full shrink-0 overflow-hidden rounded-[13px] border',
            'border-[var(--surface-border)] bg-[var(--surface-bg)]',
            isFeatureMedia
              ? 'aspect-square @min-[1024px]:w-[340px] @min-[1280px]:w-[380px]'
              : 'aspect-[5/4] @min-[1024px]:w-2/5'
          )}
        >
          <MapTile
            // ONE marker, the page entity's own point (the anchor). The VIEW is the
            // extent's centre when the place has one, else the point itself — so a
            // country opens as the country while its pin stays on the stored point.
            markers={[
              {
                id: ANCHOR_MARKER_ID,
                lat: (headerMapPoint as { lat: number }).lat,
                lon: (headerMapPoint as { lon: number }).lon,
                label: model.title,
                anchor: true,
              },
            ]}
            center={{
              lat: openingView?.lat ?? (headerMapPoint as { lat: number }).lat,
              lon: openingView?.lon ?? (headerMapPoint as { lon: number }).lon,
            }}
            styleUrl={mapStyleUrl as string}
            zoom={effectiveZoom}
            onZoomChange={(next) => setZoomOverride(clampZoom(next))}
            sectionId="entity-view-header-map"
          />
          {/* Compact zoom controls, overlaid top-right so the map keeps its full
              height. Each disables at its bound so no press is a no-op. */}
          <div className="pointer-events-none absolute right-2 top-2 flex flex-col gap-1">
            <button
              type="button"
              onClick={() => setZoomOverride(clampZoom(effectiveZoom + 1))}
              disabled={effectiveZoom >= MAP_ZOOM.max}
              aria-label={t('VIEW_RENDERER.MAP_ZOOM_IN')}
              data-testid="entity-view-header-map-zoom-in"
              className="pointer-events-auto flex size-7 items-center justify-center rounded-md border border-[var(--surface-border)] bg-[var(--surface-bg)]/90 text-text shadow-sm backdrop-blur transition-colors hover:border-[var(--surface-border-hover)] disabled:opacity-40"
            >
              <Plus aria-hidden="true" className="size-3.5" />
            </button>
            <button
              type="button"
              onClick={() => setZoomOverride(clampZoom(effectiveZoom - 1))}
              disabled={effectiveZoom <= MAP_ZOOM.min}
              aria-label={t('VIEW_RENDERER.MAP_ZOOM_OUT')}
              data-testid="entity-view-header-map-zoom-out"
              className="pointer-events-auto flex size-7 items-center justify-center rounded-md border border-[var(--surface-border)] bg-[var(--surface-bg)]/90 text-text shadow-sm backdrop-blur transition-colors hover:border-[var(--surface-border-hover)] disabled:opacity-40"
            >
              <Minus aria-hidden="true" className="size-3.5" />
            </button>
          </div>
          {canEditLocation ? (
            <Button
              variant="secondary"
              size="sm"
              onPress={() => setEditingLocation(true)}
              aria-label={t('VIEW_RENDERER.MAP_EDIT_LOCATION')}
              data-testid="entity-view-header-map-edit"
              className="absolute bottom-2 left-2 h-7 gap-1 px-2 text-micro-1 shadow-sm backdrop-blur"
            >
              <Pencil aria-hidden="true" className="size-3" />
              {t('VIEW_RENDERER.MAP_EDIT_LOCATION')}
            </Button>
          ) : null}
        </div>
      ) : null}
      {/* Mounted only while open so the editor initialises from the stored value
          without a reset effect. Reachable here because the stacked view has no
          content-region map card to host it. */}
      {/* No coordinate yet, but the caller can add one: a compact panel with an
          "Add location" action, so an entity that has never had a location is not a
          dead end (there is no content-region map card to host this on the stacked
          view). When a point exists the map panel above carries the edit control. */}
      {!showHeaderMap && canEditLocation ? (
        <div
          data-testid="entity-view-header-map-empty"
          className={clsx(
            'relative flex aspect-square w-full shrink-0 flex-col items-center justify-center gap-2',
            'overflow-hidden rounded-[13px] border border-dashed border-[var(--surface-border)]',
            'bg-ev-marker-ground p-4 text-center',
            '@min-[1024px]:w-[340px] @min-[1280px]:w-[380px]'
          )}
        >
          <MapPin aria-hidden="true" className="size-6 text-ev-pin-ring" />
          <p className="text-xs text-text-secondary">{t('VIEW_RENDERER.MAP_NO_DATA_DESC')}</p>
          <Button
            variant="secondary"
            size="sm"
            onPress={() => setEditingLocation(true)}
            data-testid="entity-view-header-map-add"
            className="gap-1"
          >
            <Pencil aria-hidden="true" className="size-3" />
            {t('VIEW_RENDERER.MAP_EDIT_LOCATION')}
          </Button>
        </div>
      ) : null}
      {editingLocation && canEditLocation && entity !== undefined ? (
        <LocationEditor
          isOpen
          onClose={() => setEditingLocation(false)}
          entityId={entity.id}
          initial={storedLocation}
          primaryAssetId={entity.primaryAssetId}
          mapStyleUrl={mapStyleUrl}
          sectionId="entity-view-header"
        />
      ) : null}
    </div>
  );
}
