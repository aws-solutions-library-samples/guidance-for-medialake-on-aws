/**
 * `LocationEditor` — edit an entity's location as ONE value.
 *
 * ## The ways in
 *
 * A location can be entered five ways, and every one of them ends in the same
 * draft and the same single save:
 *
 * 1. **Search a place** — the address field is a typeahead over Amazon Location
 *    Places (`useSuggestPlaces`); picking a row resolves the full place
 *    (`useResolvePlace`) and prefills EVERY field. `source` becomes `place`, so the
 *    server keeps the `placeId` provenance.
 * 2. **Type the address** — the same field accepts free text; that is a manual edit.
 * 3. **Paste or type a coordinate** — `48.85, 2.29`, a Google/Apple/OSM/Bing URL, a
 *    `geo:` URI. Reduced by the ONE server-side parser (`useParseCoordinate`), so
 *    this component never grows a regex of its own.
 * 4. **Move the pin** — drag it, or click the ground (`MapTile.onPointChange`).
 * 5. **Use the primary asset's GPS** — when the entity has a primary asset, its
 *    metadata is scanned for GPS entries (`collectGpsEntries`) and parsed the same
 *    way as pasted text.
 *
 * Ways 3–5 set a point without an address. The editor then LOOKS UP the nearest
 * address (`useReverseGeocode`) and offers it as a suggestion the user accepts —
 * never silently overwriting an address someone typed. Accepting keeps the pin
 * where the user put it (the server's reverse route returns the pin, not the
 * provider's snapped point).
 *
 * ## The save
 *
 * One `PUT entities/{id}/location` with only the fields that CHANGED (a field
 * cleared to empty is sent as `null`). The server writes them as one metadata
 * version and applies the provenance rule. Outcomes follow the write rules: saved / landed
 * as candidate / 422 with per-field messages beside their inputs / 403 with the
 * capabilities document invalidated. The editor stays open on any rejection so
 * the message sits next to the value it is about.
 *
 * ## Degradation
 *
 * If lookup is not deployed or not permitted (`GEO-001`/`GEO-002`), the search
 * field falls back to plain address entry with a one-line notice. Nothing else
 * changes — manual edit never depends on the provider.
 */

import { useCallback, useId, useMemo, useRef, useState } from 'react';
import { clsx } from 'clsx';
import { Crosshair, Image as ImageIcon, MapPin, Search } from 'lucide-react';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { useDebouncedValue } from '@/hooks/useDebouncedValue';
import {
  Button,
  Dialog,
  Input,
  ListBox,
  ListBoxItem,
  Spinner,
  toast,
} from '@/shared/components/ui/primitives';
import { surfaceClasses } from '@/config/surface';
import { useAsset } from '@/features/asset-detail/api/queries';
import {
  LOCATION_FIELDS,
  SUGGEST_MIN_CHARS,
  collectGpsEntries,
  coordinateErrorMessage,
  isLookupUnavailable,
  useLocationWriter,
  useParseCoordinate,
  useResolvePlace,
  useReverseGeocode,
  useSuggestPlaces,
  type GeoPoint,
  type LocationValue,
  type LocationWriteInput,
  type PlaceSuggestion,
} from '../../api/location';
import { MapTile } from './MapTile';
import { ANCHOR_MARKER_ID } from './mapModel';
import { MAP_ZOOM, clampZoom } from './supportSectionModel';
import { viewForPlace } from './geoExtent';

export interface LocationEditorProps {
  isOpen: boolean;
  onClose: () => void;
  entityId: string;
  /** The stored location, as the card resolved it. */
  initial: LocationValue;
  /** The primary asset, when the entity has one — enables "use its GPS". */
  primaryAssetId?: string;
  /** Same-origin basemap style URL, or `null` when no map is deployed. */
  mapStyleUrl: string | null;
  /** Namespaces the test ids. */
  sectionId: string;
  /** Called after a save landed (production or candidate). */
  onSaved?: () => void;
}

/**
 * The suggestion panel's surface: `surfaceClasses('raised')`, the app-wide level-2
 * tier, plus the dropdown tier's layered shadow.
 *
 * `'dropdown'` alone was wrong HERE, and the reason is in its own definition: it is a
 * glass tier (`--surface-bg`, `surface-backdrop`, `surface-noise`), and this panel
 * floats inside the editor's glass DIALOG over a dense two-column form. Glass over
 * glass is the "muddy glass-on-glass" case `surfaceClasses` documents: measured
 * `rgba(18,24,34,0.5)` with `blur(12px)` did not occlude, so `-33.857236, 151.215140`,
 * `Region`, `City / locality` and their values read THROUGH the suggestions and
 * interleaved with them — worst on the dim secondary line of each row.
 *
 * `'raised'` is the tier whose docstring names this exact situation: opaque-ish fill,
 * edge-light and drop shadow, deliberately no backdrop blur, "the right tier to nest
 * inside a glass card/panel/modal". So this is still central tokens and the common
 * helper — no bespoke `bg-*` — just the correct tier for a panel that must cover
 * content rather than tint it.
 */
const suggestPanelClasses = clsx(
  surfaceClasses('raised'),
  'shadow-[var(--surface-inner-shadow),var(--surface-bottom-shadow),0_8px_32px_var(--surface-shadow)]',
  'absolute z-50 mt-1 w-full rounded-xl p-1',
  'entering:animate-in entering:fade-in entering:zoom-in-95'
);

/**
 * The editor map panel's rendered size in CSS px (`aspect-[4/3]` in a dialog column),
 * used only to pick the opening zoom for a place's extent.
 */
const EDITOR_MAP_VIEWPORT_PX = { width: 420, height: 315 };

/** A draft value, `undefined` = untouched, `null` = cleared. */
type Draft = { [K in keyof LocationValue]?: LocationValue[K] };

/**
 * The sibling fields and their label keys, STATIC so the i18n key-sync check can see
 * every key (a template-literal key is invisible to it and would let a missing
 * translation ship).
 */
const SIBLING_FIELDS = [
  ['country', 'LOCATION_EDITOR.FIELD_COUNTRY'],
  ['countryCode', 'LOCATION_EDITOR.FIELD_COUNTRYCODE'],
  ['region', 'LOCATION_EDITOR.FIELD_REGION'],
  ['locality', 'LOCATION_EDITOR.FIELD_LOCALITY'],
  ['postalCode', 'LOCATION_EDITOR.FIELD_POSTALCODE'],
  ['timezone', 'LOCATION_EDITOR.FIELD_TIMEZONE'],
] as const satisfies readonly (readonly [keyof LocationValue, string])[];

/**
 * Sibling fields whose real values do not fit half a column, so they take the whole one.
 *
 * Half-width was clipping the values the provider actually returns — `New South Wal`
 * for *New South Wales* and `Australia/Sydne` for *Australia/Sydney*. The value is
 * still reachable by scrolling inside the input, but a field you cannot read at a
 * glance is a field you cannot check, and checking is the point of this form.
 */
const WIDE_SIBLING_FIELDS: ReadonlySet<keyof LocationValue> = new Set(['region', 'timezone']);

/** `48.858370, 2.294481` — mono, the same rendering the card's coordinates line uses. */
function formatPoint(point: GeoPoint | null | undefined): string {
  if (!point) return '';
  return `${point.lat.toFixed(6)}, ${point.lon.toFixed(6)}`;
}

function samePoint(a: GeoPoint | null | undefined, b: GeoPoint | null | undefined): boolean {
  if (!a && !b) return true;
  if (!a || !b) return false;
  return a.lat === b.lat && a.lon === b.lon;
}

/** Only what changed: `undefined` for untouched, `null` for cleared. */
function diffLocation(initial: LocationValue, draft: Draft): LocationValue {
  const out: LocationValue = {};
  for (const key of LOCATION_FIELDS) {
    if (!(key in draft)) continue;
    const next = draft[key];
    const prev = initial[key];
    if (key === 'coordinates') {
      if (!samePoint(prev as GeoPoint | null | undefined, next as GeoPoint | null | undefined)) {
        out.coordinates = (next as GeoPoint | null | undefined) ?? null;
      }
      continue;
    }
    if (key === 'mapView') {
      // An extent is an array, so the string comparison below would silently drop it
      // and a country's extent would never be saved. Compared by value.
      const a = Array.isArray(prev) ? prev.join(',') : '';
      const b = Array.isArray(next) ? next.join(',') : '';
      if (a !== b) out.mapView = Array.isArray(next) && next.length ? (next as number[]) : null;
      continue;
    }
    const prevText = typeof prev === 'string' ? prev : '';
    const nextText = typeof next === 'string' ? next : '';
    if (prevText !== nextText) {
      (out as Record<string, unknown>)[key] = nextText === '' ? null : nextText;
    }
  }
  return out;
}

export function LocationEditor({
  isOpen,
  onClose,
  entityId,
  initial,
  primaryAssetId,
  mapStyleUrl,
  sectionId,
  onSaved,
}: LocationEditorProps) {
  const { t } = useI18n('entities');

  // Names the dialog by its visible title, matching LinkRelationshipDialog.

  const titleId = useId();

  const [draft, setDraft] = useState<Draft>({});
  const [source, setSource] = useState<'manual' | 'place'>('manual');
  const [errors, setErrors] = useState<Record<string, string>>({});
  const [search, setSearch] = useState(initial.address ?? '');
  const [coordText, setCoordText] = useState(formatPoint(initial.coordinates));
  /** The reader's own zoom, once they touch it. `null` = follow the place's extent. */
  const [zoomOverride, setZoomOverride] = useState<number | null>(null);
  /** The reverse-geocoded address offered for the current pin, awaiting accept. */
  const [addressSuggestion, setAddressSuggestion] = useState<LocationValue | null>(null);
  /** Whether the suggestion listbox is open. Opened on input, closed on pick/blur/Escape.
   * Owned here rather than by a ComboBox because suggestions arrive ASYNC: RAC's
   * controlled ComboBox will not re-open its popover when items land after the last
   * keystroke, so an async list never showed (found in browser QA on a test deployment). */
  const [listboxOpen, setListboxOpen] = useState(false);

  const debouncedSearch = useDebouncedValue(search, 250);

  const current = useMemo<LocationValue>(() => ({ ...initial, ...draft }), [initial, draft]);
  const point = current.coordinates ?? null;

  /*
    The editor map opens on the place's EXTENT when the lookup gave one, so picking
    "United States" shows the country rather than Washington DC (the representative
    point Amazon Location returns for it). Dragging the pin or typing a coordinate sets
    a point and no extent, which correctly falls back to a point-scale view.
  */
  const editorView = viewForPlace(point, current.mapView, EDITOR_MAP_VIEWPORT_PX);
  const editorZoom = zoomOverride ?? editorView?.zoom ?? MAP_ZOOM.default;

  // Bias the typeahead towards where the map is — but FREEZE it to the point that was
  // current when typing started. Keying the query on the live pin would refetch
  // suggestions on every pin drag while the user is not typing at all (a request
  // storm on a drag, and a ranking that shifts under a list they are reading).
  const [suggestBias] = useState<GeoPoint | null>(() => initial.coordinates ?? null);
  const suggestions = useSuggestPlaces(debouncedSearch, {
    bias: suggestBias,
    enabled: isOpen && source === 'manual' && debouncedSearch !== (initial.address ?? ''),
  });
  const resolvePlace = useResolvePlace();
  const reverse = useReverseGeocode();
  const parse = useParseCoordinate();
  const writer = useLocationWriter(entityId, t('VIEW_RENDERER.METADATA_FORBIDDEN'));

  // The primary asset is read ONLY on demand (enabled: false), so opening the
  // editor never adds an asset read to the page.
  const primaryAsset = useAsset(primaryAssetId ?? '', { enabled: false });

  const lookupUnavailable =
    isLookupUnavailable(suggestions.error) || isLookupUnavailable(reverse.error);

  /**
   * The pin the user set MOST RECENTLY. Reverse lookups resolve out of order on a
   * quick drag sequence, and a stale answer must not become the suggestion for a
   * point the pin has already left — so each answer is checked against this before
   * it is offered. A ref, not state: it is read inside a mutation callback and must
   * not re-render anything.
   */
  const latestPin = useRef<GeoPoint | null>(null);

  const setField = useCallback(<K extends keyof LocationValue>(key: K, value: LocationValue[K]) => {
    setDraft((prev) => ({ ...prev, [key]: value }));
    setErrors((prev) => {
      if (!(key in prev)) return prev;
      const next = { ...prev };
      delete next[key];
      return next;
    });
  }, []);

  /** A human moved the point: manual provenance, and offer the nearest address. */
  const applyPoint = useCallback(
    (next: GeoPoint, { lookupAddress }: { lookupAddress: boolean }) => {
      setField('coordinates', next);
      setCoordText(formatPoint(next));
      setSource('manual');
      latestPin.current = next;
      // A suggestion for the PREVIOUS pin is no longer about anything on screen.
      setAddressSuggestion(null);
      if (!lookupAddress || lookupUnavailable) return;
      reverse.mutate(
        { point: next },
        {
          onSuccess: (value) => {
            if (!samePoint(latestPin.current, next)) return; // stale — the pin moved on
            if (value.address) setAddressSuggestion(value);
          },
          onError: (error) => {
            // Reverse lookup is a convenience; its failure is not the editor's.
            logger.warn('[EntityView] reverse geocode failed', {
              entityId,
              error: error instanceof Error ? error.message : String(error),
            });
          },
        }
      );
    },
    [entityId, lookupUnavailable, reverse, setField]
  );

  /** The user picked a suggestion: resolve it and prefill everything. */
  const applySuggestion = useCallback(
    (key: string | null) => {
      if (key === null) return;
      resolvePlace.mutate(
        { placeId: key },
        {
          onSuccess: (value) => {
            setDraft((prev) => ({ ...prev, ...value }));
            setSearch(value.address ?? '');
            setCoordText(formatPoint(value.coordinates));
            setAddressSuggestion(null);
            setErrors({});
            setSource('place');
            setListboxOpen(false);
          },
          onError: () => toast.error(t('LOCATION_EDITOR.LOOKUP_FAILED')),
        }
      );
    },
    [resolvePlace, t]
  );

  /** Free text in the address field is a manual address edit. */
  const onSearchChange = useCallback(
    (value: string) => {
      setSearch(value);
      setField('address', value);
      setSource('manual');
      setListboxOpen(true);
    },
    [setField]
  );

  /** Commit the coordinate text: parse it server-side (one parser for every shape). */
  const commitCoordinates = useCallback(() => {
    const text = coordText.trim();
    if (text === '') {
      setField('coordinates', null);
      return;
    }
    if (text === formatPoint(point)) return;
    parse.mutate(
      { text },
      {
        onSuccess: (parsed) => {
          if (parsed.coordinates) {
            applyPoint(parsed.coordinates, { lookupAddress: true });
          } else {
            setErrors((prev) => ({
              ...prev,
              coordinates: t('LOCATION_EDITOR.NOT_A_COORDINATE'),
            }));
          }
        },
        onError: (error) => {
          setErrors((prev) => ({
            ...prev,
            coordinates: coordinateErrorMessage(error) ?? t('LOCATION_EDITOR.NOT_A_COORDINATE'),
          }));
        },
      }
    );
  }, [applyPoint, coordText, parse, point, setField, t]);

  /** Read the primary asset and take its GPS, if it has any. */
  const takeAssetGps = useCallback(async () => {
    if (!primaryAssetId) return;
    try {
      const result = await primaryAsset.refetch();
      const exif = collectGpsEntries(result.data);
      if (!exif) {
        toast.error(t('LOCATION_EDITOR.ASSET_NO_GPS'));
        return;
      }
      const parsed = await parse.mutateAsync({ exif });
      if (!parsed.coordinates) {
        toast.error(t('LOCATION_EDITOR.ASSET_NO_GPS'));
        return;
      }
      applyPoint(parsed.coordinates, { lookupAddress: true });
    } catch (error) {
      logger.warn('[EntityView] primary asset GPS read failed', {
        entityId,
        primaryAssetId,
        error: error instanceof Error ? error.message : String(error),
      });
      toast.error(t('LOCATION_EDITOR.ASSET_GPS_FAILED'));
    }
  }, [applyPoint, entityId, parse, primaryAsset, primaryAssetId, t]);

  const acceptAddressSuggestion = useCallback(() => {
    if (!addressSuggestion) return;
    // Everything but the point: the pin stays where the user put it.
    const rest: Draft = { ...addressSuggestion };
    delete rest.coordinates;
    setDraft((prev) => ({ ...prev, ...rest }));
    setSearch(addressSuggestion.address ?? '');
    setAddressSuggestion(null);
    // An accepted reverse-geocode IS a place the provider named.
    setSource(addressSuggestion.placeId ? 'place' : 'manual');
  }, [addressSuggestion]);

  const changes = useMemo(() => diffLocation(initial, draft), [initial, draft]);
  const hasChanges = Object.keys(changes).length > 0;

  const save = useCallback(async () => {
    if (!hasChanges) {
      onClose();
      return;
    }
    const body: LocationWriteInput = { ...changes, source };
    if (source === 'place') {
      // The provenance travels with the values it describes.
      body.placeId = current.placeId ?? null;
      body.placeProvider = current.placeProvider ?? null;
    }
    const outcome = await writer.write(body);
    switch (outcome.status) {
      case 'saved':
        toast.success(t('LOCATION_EDITOR.SAVED'));
        onSaved?.();
        onClose();
        return;
      case 'candidate':
        toast.success(t('VIEW_RENDERER.METADATA_SAVED_CANDIDATE_TOAST'));
        onSaved?.();
        onClose();
        return;
      case 'invalid':
        setErrors(outcome.messages);
        if (Object.keys(outcome.messages).length === 0 && outcome.message) {
          toast.error(outcome.message);
        }
        return;
      case 'forbidden':
        toast.error(outcome.message);
        return;
      default:
        toast.error(t('LOCATION_EDITOR.SAVE_FAILED'));
    }
  }, [
    changes,
    current.placeId,
    current.placeProvider,
    hasChanges,
    onClose,
    onSaved,
    source,
    t,
    writer,
  ]);

  // No reset effect: the parent MOUNTS this editor only while it is open (see
  // `MapSection`), so every open starts from `initial` via the state initialisers
  // above. A `setState`-in-effect reset is the cascading-render shape the lint
  // gate rejects, and remounting is the state-free way to say the same thing.

  const suggestionItems: PlaceSuggestion[] = suggestions.data ?? [];
  const busy = writer.isPending || resolvePlace.isPending;

  return (
    <Dialog isOpen={isOpen} onClose={onClose} size="xl" aria-labelledby={titleId}>
      <h2 id={titleId} className="text-lg font-semibold text-text">
        {t('LOCATION_EDITOR.TITLE')}
      </h2>
      <p className="mt-1 text-sm text-text-secondary">{t('LOCATION_EDITOR.DESCRIPTION')}</p>

      <div className="mt-4 grid gap-4 md:grid-cols-[minmax(0,1fr)_minmax(0,1fr)]">
        {/* Left: the fields */}
        <div className="space-y-3" data-testid={`location-editor-fields-${sectionId}`}>
          <div>
            {/* Async search field. A plain input plus an OWNED listbox, not the RAC
                ComboBox: suggestions arrive after a network round-trip, and the
                controlled ComboBox will not re-open its popover when items land after
                the last keystroke (browser QA, a test deployment). Keeps combobox/option roles for
                a11y and the same testids. */}
            <div className="relative">
              <label
                className="text-sm font-medium text-text"
                htmlFor={`location-address-${sectionId}`}
              >
                {t('LOCATION_EDITOR.ADDRESS')}
              </label>
              <input
                id={`location-address-${sectionId}`}
                role="combobox"
                aria-expanded={listboxOpen && suggestionItems.length > 0}
                aria-controls={`location-suggest-${sectionId}`}
                aria-autocomplete="list"
                autoComplete="off"
                type="text"
                value={search}
                disabled={busy}
                onChange={(e) => onSearchChange(e.target.value)}
                onFocus={() => {
                  if (suggestionItems.length > 0) setListboxOpen(true);
                }}
                onBlur={() => window.setTimeout(() => setListboxOpen(false), 150)}
                onKeyDown={(e) => {
                  if (e.key === 'Escape') setListboxOpen(false);
                }}
                placeholder={
                  lookupUnavailable
                    ? t('LOCATION_EDITOR.ADDRESS_PLACEHOLDER_MANUAL')
                    : t('LOCATION_EDITOR.ADDRESS_PLACEHOLDER')
                }
                className={clsx(
                  'mt-1 w-full rounded-xl border border-[var(--surface-border)] bg-[var(--surface-bg)]',
                  'px-3 py-2 text-sm text-text placeholder:text-text-secondary',
                  'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]'
                )}
              />
              {listboxOpen && suggestionItems.length > 0 ? (
                <div
                  id={`location-suggest-${sectionId}`}
                  className={suggestPanelClasses}
                  // Keep the input from blurring before RAC handles the option press.
                  onMouseDown={(e) => e.preventDefault()}
                >
                  <ListBox<PlaceSuggestion>
                    aria-label={t('LOCATION_EDITOR.SUGGESTIONS_LABEL')}
                    items={suggestionItems}
                    selectionMode="none"
                    shouldFocusWrap
                    onAction={(key) => applySuggestion(String(key))}
                    className="max-h-60 overflow-auto border-0 bg-transparent p-0"
                  >
                    {(item: PlaceSuggestion) => (
                      <ListBoxItem id={item.placeId} textValue={item.title}>
                        <span className="flex min-w-0 flex-col">
                          <span className="truncate text-sm font-medium text-[var(--color-text)]">
                            {item.title}
                          </span>
                          {item.address ? (
                            <span className="truncate text-xs text-[var(--color-text-secondary)]">
                              {item.address}
                            </span>
                          ) : null}
                        </span>
                      </ListBoxItem>
                    )}
                  </ListBox>
                </div>
              ) : null}
            </div>
            <div className="mt-1 flex items-center gap-2 text-xs text-text-secondary">
              {suggestions.isFetching ? <Spinner size="sm" aria-hidden="true" /> : null}
              {lookupUnavailable ? (
                <span data-testid={`location-editor-lookup-unavailable-${sectionId}`}>
                  {t('LOCATION_EDITOR.LOOKUP_UNAVAILABLE')}
                </span>
              ) : search.trim().length > 0 && search.trim().length < SUGGEST_MIN_CHARS ? (
                <span>{t('LOCATION_EDITOR.KEEP_TYPING', { count: SUGGEST_MIN_CHARS })}</span>
              ) : null}
            </div>
            {errors.address ? (
              <p className="mt-1 text-xs text-danger" role="alert">
                {errors.address}
              </p>
            ) : null}
          </div>

          {addressSuggestion ? (
            // Stacked, NOT one flex row. On one row in this ~255px column the two
            // buttons took the width, `min-w-0 flex-1` collapsed the text span to
            // ZERO, and the result asked the user to accept an address that was not
            // rendered at all: the label wrapped to one word per line and "Use this
            // address" overlapped it. The address is the whole point of the offer, so
            // it gets the full width and the buttons go underneath.
            <div
              className="flex flex-col gap-2 rounded-lg border border-[var(--surface-border)] bg-ev-marker-ground p-2 text-xs"
              data-testid={`location-editor-address-suggestion-${sectionId}`}
            >
              <div className="flex items-start gap-2">
                <MapPin aria-hidden="true" className="mt-0.5 size-3.5 shrink-0 text-ev-pin-ring" />
                <span className="min-w-0 flex-1">
                  <span className="block text-text-secondary">
                    {t('LOCATION_EDITOR.NEAREST_ADDRESS')}
                  </span>
                  <span className="block font-medium text-text">{addressSuggestion.address}</span>
                </span>
              </div>
              <div className="flex flex-wrap justify-end gap-2">
                <Button size="sm" variant="secondary" onPress={acceptAddressSuggestion}>
                  {t('LOCATION_EDITOR.USE_ADDRESS')}
                </Button>
                <Button size="sm" variant="ghost" onPress={() => setAddressSuggestion(null)}>
                  {t('LOCATION_EDITOR.DISMISS')}
                </Button>
              </div>
            </div>
          ) : null}

          <div>
            <Input
              label={t('LOCATION_EDITOR.COORDINATES')}
              value={coordText}
              onChange={setCoordText}
              onBlur={commitCoordinates}
              onKeyDown={(event) => {
                if (event.key === 'Enter') {
                  event.preventDefault();
                  commitCoordinates();
                }
              }}
              placeholder={t('LOCATION_EDITOR.COORDINATES_PLACEHOLDER')}
              isInvalid={errors.coordinates !== undefined}
              inputMode="text"
              inputClassName="font-mono"
              data-testid={`location-editor-coordinates-${sectionId}`}
            />
            <p className="mt-1 text-xs text-text-secondary">
              {t('LOCATION_EDITOR.COORDINATES_HELP')}
            </p>
            {errors.coordinates ? (
              <p
                className="mt-1 text-xs text-danger"
                role="alert"
                data-testid={`location-editor-coordinates-error-${sectionId}`}
              >
                {errors.coordinates}
              </p>
            ) : null}
            {primaryAssetId ? (
              <Button
                size="sm"
                variant="ghost"
                className="mt-1"
                onPress={() => void takeAssetGps()}
                isDisabled={busy || parse.isPending || primaryAsset.isFetching}
                data-testid={`location-editor-asset-gps-${sectionId}`}
              >
                <ImageIcon aria-hidden="true" className="size-3.5" />
                {t('LOCATION_EDITOR.USE_ASSET_GPS')}
              </Button>
            ) : null}
          </div>

          <div className="grid grid-cols-2 gap-2">
            {SIBLING_FIELDS.map(([key, labelKey]) => (
              <div key={key} className={clsx(WIDE_SIBLING_FIELDS.has(key) && 'col-span-2')}>
                <Input
                  size="sm"
                  label={t(labelKey)}
                  value={(current[key] as string | null | undefined) ?? ''}
                  onChange={(value) => setField(key, value)}
                  isInvalid={errors[key] !== undefined}
                  maxLength={key === 'countryCode' ? 3 : undefined}
                  // On the <input>, not the wrapper: `className` here also restyled the
                  // LABEL, which is why "Country code" rendered as "COUNTRY CODE" in a
                  // different typeface from its five siblings.
                  inputClassName={clsx(key === 'countryCode' && 'font-mono uppercase')}
                  data-testid={`location-editor-${key}-${sectionId}`}
                />
                {errors[key] ? (
                  <p className="mt-1 text-xs text-danger" role="alert">
                    {errors[key]}
                  </p>
                ) : null}
              </div>
            ))}
          </div>

          {current.placeId ? (
            <p
              className="text-xs text-text-secondary"
              data-testid={`location-editor-provenance-${sectionId}`}
            >
              {source === 'place'
                ? t('LOCATION_EDITOR.PROVENANCE_PLACE', { provider: current.placeProvider ?? '' })
                : t('LOCATION_EDITOR.PROVENANCE_WILL_CLEAR')}
            </p>
          ) : null}
        </div>

        {/* Right: the map */}
        <div className="space-y-2">
          <div
            className={clsx(
              'relative aspect-[4/3] overflow-hidden rounded-xl border border-dashed border-[var(--surface-border)] bg-ev-marker-ground'
            )}
            data-testid={`location-editor-map-${sectionId}`}
          >
            {point && mapStyleUrl ? (
              <MapTile
                // The ONE marker is the anchor — the only kind the map lets a person
                // drag — at the stored point; the VIEW follows the place's extent when
                // the lookup gave one (a country opens as the country).
                markers={[
                  { id: ANCHOR_MARKER_ID, lat: point.lat, lon: point.lon, label: '', anchor: true },
                ]}
                center={{ lat: editorView?.lat ?? point.lat, lon: editorView?.lon ?? point.lon }}
                styleUrl={mapStyleUrl}
                zoom={editorZoom}
                onZoomChange={(level) => setZoomOverride(clampZoom(level))}
                sectionId={`editor-${sectionId}`}
                onPointChange={(next) => applyPoint(next, { lookupAddress: true })}
              />
            ) : (
              <div className="absolute inset-0 flex flex-col items-center justify-center gap-1 p-4 text-center">
                <Crosshair aria-hidden="true" className="size-5 text-ev-pin-ring" />
                <span className="text-xs text-text-secondary">
                  {mapStyleUrl
                    ? t('LOCATION_EDITOR.MAP_EMPTY')
                    : t('VIEW_RENDERER.MAP_PROVIDER_PENDING')}
                </span>
              </div>
            )}
          </div>
          <p className="flex items-center gap-1 text-xs text-text-secondary">
            <Search aria-hidden="true" className="size-3" />
            {t('LOCATION_EDITOR.MAP_HELP')}
          </p>
        </div>
      </div>

      <div className="mt-5 flex items-center justify-end gap-2">
        <Button variant="ghost" onPress={onClose} isDisabled={writer.isPending}>
          {t('LOCATION_EDITOR.CANCEL')}
        </Button>
        <Button
          variant="primary"
          onPress={() => void save()}
          isDisabled={busy || !hasChanges}
          data-testid={`location-editor-save-${sectionId}`}
        >
          {writer.isPending ? <Spinner size="sm" aria-hidden="true" /> : null}
          {t('LOCATION_EDITOR.SAVE')}
        </Button>
      </div>
    </Dialog>
  );
}
