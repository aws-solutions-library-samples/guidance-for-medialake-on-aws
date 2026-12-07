/**
 * `EntityAssetPickerPanel` — "✎ Change key art", as a SIDE PANEL.
 *
 * ## No platform asset picker existed, so this is a minimal one
 *
 * Searched for before building: there is no `AssetPicker`, `AssetBrowser`,
 * `AssetSelect` or asset-selection panel anywhere in `features/assets` or
 * `shared/components` — the only matches for the phrase were the key-art
 * `onChangeKeyArt` seam comments. So this is a **minimal** picker: browse or search
 * the caller-visible IMAGE assets and choose one. It composes the shared
 * `SlidePanel`, so it is a panel and not a modal by construction.
 *
 * ## What it writes (presentation-art)
 *
 * The chosen image is **cropped in the browser and stored as real bytes** through
 * `PUT /entities/{id}/key-art/{slot}`. The server puts it in the managed Display
 * bucket, records provenance, and writes the resulting `/media/display/*` path
 * into the type's key-art field through the same governed metadata path as before
 * — so validate → editability → grants → gate enforcement is unchanged; it simply
 * happens server-side, where the namespace and field are resolved from the
 * entity's own type instead of being sent by the client.
 *
 * **Uploading is now offered too**, and a picked ASSET goes through exactly the
 * same crop-and-store path as an uploaded file. Both are deliberate:
 *
 * * The panel used to write the asset's unsigned `/media/thumb/*` path into the
 *   field — a pointer into the ASSET plane. That made the key art change when the
 *   asset's thumbnail was re-derived and vanish when the asset was removed, and it
 *   left two kinds of value (an asset path, or nothing) living in one field.
 * * Storing bytes for both sources means everything downstream — supersede,
 *   attribution, the credits surface — has one case to handle instead of two.
 *
 * The `namespace` / `field` props are still required, and still gate the panel:
 * they are what the chip's eligibility check resolved, and the subtitle names the
 * governed target the write lands in. They are no longer part of the request body.
 *
 * An image asset whose thumbnail has not been derived yet has nothing to crop, so
 * its row is disabled WITH A REASON rather than opening the cropper on a blank.
 *
 * **One offered value is not a path: the entity's own MAP.** For an entity with
 * coordinates the panel leads with "Use the location map", which writes
 * `MAP_KEY_ART` into the same field. It exists because the precedence (key art →
 * primary asset → map → monogram) means a located entity with any linked asset shows
 * that asset, and clearing key art is not a way to get the map. The way BACK is the
 * star: `useSetPrimaryAsset` clears key art whenever a primary is chosen. See
 * `model/keyArt.ts`.
 *
 * **No field, no schema, or no write grant → the chip is disabled with a reason**
 * and this panel never opens. Disabled-with-reason is the platform pattern for an
 * eligibility problem; hidden is for a wholly-lacked capability. That gate lives in
 * `KeyArt`, where the chip is.
 */

import { useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { clsx } from 'clsx';
import { ImageOff, MapPin, Upload } from 'lucide-react';
import { useI18n } from '@/i18n';
import { api } from '@/shared/api';
import { buildContentSearchBody } from '@/features/search/api';
import type { SearchResponse } from '@/features/search/types';
import { SlidePanel } from '@/shared/components/SlidePanel';
import { Button, Input, Spinner, toast } from '@/shared/components/ui/primitives';
import { ArtCropDialog } from '@/shared/imaging/art-crop-dialog';
import { DEFAULT_ART_SLOT, type BakedArt } from '@/shared/imaging/art-bake';
import { useSetEntityKeyArt } from '../../api';
import { StaticMapArt } from '../../components/StaticMapArt';
import type { EntityCardCoordinates } from '../../model/entityCard';
import { MAP_KEY_ART } from '../../model/keyArt';
import { useNamespaceFieldWriter } from './useNamespaceFieldWriter';

/** How many candidates one page of the picker offers. */
const PAGE_SIZE = 24;

/** One offered candidate. `thumbnailPath` absent → not usable as key art. */
interface KeyArtCandidate {
  assetId: string;
  title: string;
  thumbnailPath: string | null;
}

/**
 * Caller-visible IMAGE assets, optionally filtered by a search term.
 *
 * Read through `POST /search`, the only asset listing, so tenant scoping and caller
 * visibility are the server's as usual. `asset.assetType` is the profile's logical field,
 * resolved through its bindings. `retry: false`: a picker that cannot list says so.
 */
function useKeyArtCandidates(search: string, enabled: boolean) {
  return useQuery<KeyArtCandidate[]>({
    queryKey: ['assets', 'key-art-candidates', search] as const,
    enabled,
    queryFn: async ({ signal }) => {
      const body = buildContentSearchBody(
        { query: search.trim(), facetValues: { 'asset.assetType': ['image'] } },
        { field: 'relevance', order: 'desc' },
        PAGE_SIZE,
        { types: ['asset'] }
      );
      const response = await api.post<{ data: SearchResponse }>('search', body, { signal });
      return response.data.items.flatMap((item) =>
        item.documentKind === 'asset' && item.assetId
          ? [
              {
                assetId: item.assetId,
                title: item.title || item.assetId,
                thumbnailPath: item.thumbnailPath ?? null,
              },
            ]
          : []
      );
    },
    retry: false,
    staleTime: 30 * 1000,
  });
}

export interface EntityAssetPickerPanelProps {
  entityId: string;
  /**
   * The type's schema namespace — the metadata route's top-level key. `null` → the
   * panel is closed.
   */
  namespace: string | null;
  /**
   * The field inside that namespace to write. `null` → the panel is closed.
   * Neither half is ever defaulted or guessed: an unset `thumbnailField`, an
   * ungoverned type, or a missing write grant disables the chip instead.
   */
  field: string | null;
  /**
   * The entity's own place (`entityCardPlace`), when it has one — offers "Use the
   * location map" as a choice beside the assets. `null` for an entity with no
   * coordinates: the option is not disabled-with-reason, it is ABSENT, because a
   * map of nowhere is not an eligibility problem a reader can fix from here.
   *
   * Chosen in the picker rather than by clearing key art: with key art clear a
   * located entity that has ANY linked asset shows that asset (the map only ever
   * replaces the monogram), so "clear it" is not a way to get the map. The
   * choice writes `MAP_KEY_ART` into the same field, through the same governed
   * write, under the same grant — see `model/keyArt.ts`.
   */
  mapArt?: { coordinates: EntityCardCoordinates; extent: number[] | null } | null;
  onClose: () => void;
}

/**
 * The controlled wrapper. Renders NOTHING while closed rather than a hidden panel
 * whose hooks still run — same reason as `EntityVersionHistoryPanel`: a page nobody
 * opened a picker on must issue no picker read.
 */
export function EntityAssetPickerPanel({ namespace, field, ...rest }: EntityAssetPickerPanelProps) {
  if (namespace === null || field === null) return null;
  return <OpenAssetPickerPanel namespace={namespace} field={field} {...rest} />;
}

function OpenAssetPickerPanel({
  entityId,
  namespace,
  field,
  mapArt = null,
  onClose,
}: EntityAssetPickerPanelProps & { namespace: string; field: string }) {
  const { t } = useI18n(['entities', 'media']);
  const [search, setSearch] = useState('');
  const candidates = useKeyArtCandidates(search, true);
  const setKeyArt = useSetEntityKeyArt(entityId);
  // Still needed for the MAP choice, which is a governed FIELD write of a sentinel
  // value rather than an image: there are no bytes to bake and nothing to store in
  // the Display bucket, so it cannot go through `setKeyArt`.
  const writer = useNamespaceFieldWriter({ entityId, origin: 'key-art' });
  const fileInputRef = useRef<HTMLInputElement>(null);
  /** What the crop dialog is framing: a file, or an asset's thumbnail. */
  const [pending, setPending] = useState<{ source: string | File; sourceAssetId?: string } | null>(
    null
  );

  // Closing unmounts, so the search box resets by construction.
  const closePanel = () => onClose();

  /**
   * Store the framed image as the entity's key art.
   *
   * Errors are surfaced by the crop dialog (it renders whatever this throws), so
   * this deliberately does not catch: swallowing here would close the dialog on a
   * failure and tell the caller the opposite of the truth — the bug an earlier
   * version of this panel had when a `candidate`-mode write was reported as saved.
   */
  const storeArt = async (baked: BakedArt) => {
    const { parked } = await setKeyArt.mutateAsync({
      baked,
      slot: DEFAULT_ART_SLOT,
      sourceAssetId: pending?.sourceAssetId,
    });
    if (parked) {
      // The art is stored, but the governed field write was parked for review, so
      // the poster has NOT moved. Saying "updated" here would be the same lie the
      // old client-side write path told — the panel stays
      // open and says what is actually true.
      toast.success(t('VIEW_RENDERER.KEY_ART_SAVED_CANDIDATE_TOAST'));
      return;
    }
    toast.success(t('VIEW_RENDERER.KEY_ART_SAVED_TOAST'));
    closePanel();
  };

  /**
   * Report one MAP write's outcome; close only when the key art really changed.
   *
   * All three rejection shapes, through the same writer the metadata card uses
   * `candidate` is not an error and not "updated" either:
   * a namespace in `review` write mode parks the write pending promotion and the
   * key art does NOT move, so the panel stays open and says what is actually true.
   */
  const report = (outcome: Awaited<ReturnType<typeof writer.write>>) => {
    switch (outcome.status) {
      case 'saved':
        toast.success(t('VIEW_RENDERER.KEY_ART_SAVED_TOAST'));
        closePanel();
        return;
      case 'candidate':
        toast.success(t('VIEW_RENDERER.KEY_ART_SAVED_CANDIDATE_TOAST'));
        return;
      case 'invalid':
        toast.error(outcome.message);
        return;
      case 'forbidden':
        toast.error(outcome.message);
        return;
      default:
        toast.error(t('VIEW_RENDERER.KEY_ART_SAVE_FAILED'));
    }
  };

  /** The map choice: a governed field write of a value that is not a path. */
  const chooseMap = async () => {
    report(
      await writer.write({
        namespace,
        field,
        value: MAP_KEY_ART,
        forbiddenFallback: t('VIEW_RENDERER.KEY_ART_SAVE_FAILED'),
      })
    );
  };

  return (
    <SlidePanel
      isOpen
      onClose={closePanel}
      title={t('VIEW_RENDERER.KEY_ART_PICKER_TITLE')}
      // The FULLY QUALIFIED target, not the bare field: the namespace is half of
      // where this writes and half of the grant it needs, so a subtitle naming only
      // the field would hide the thing the write is actually addressed by.
      subtitle={`${namespace}.${field}`}
      ariaLabel={t('VIEW_RENDERER.KEY_ART_PICKER_TITLE')}
    >
      <div className="flex flex-col gap-3 p-4" data-testid="entity-view-asset-picker">
        {mapArt !== null ? (
          // The entity's OWN map, ahead of the library: it is the one choice that is
          // not an asset, and for a place it is usually the thing being looked for.
          // The tile previews the same render the card and header will draw.
          <Button
            variant="unstyled"
            isDisabled={writer.isPending}
            onPress={() => void chooseMap()}
            data-testid="asset-picker-option-map"
            aria-label={t('VIEW_RENDERER.KEY_ART_PICKER_USE_MAP')}
            className={clsx(
              'flex w-full flex-col gap-1 rounded-lg border p-1.5 text-left',
              'border-[var(--surface-border)] bg-[var(--surface-bg)] hover:border-primary'
            )}
          >
            <span className="relative block aspect-[16/10] w-full overflow-hidden rounded">
              <StaticMapArt
                lat={mapArt.coordinates.lat}
                lon={mapArt.coordinates.lon}
                extent={mapArt.extent}
                title={t('VIEW_RENDERER.KEY_ART_PICKER_USE_MAP')}
                fallback={
                  <span className="flex size-full items-center justify-center bg-[var(--surface-bg)]">
                    <MapPin aria-hidden="true" className="size-4 text-ev-micro-muted" />
                  </span>
                }
                data-testid="asset-picker-map-preview"
              />
            </span>
            <span className="truncate text-[11px] text-text">
              {t('VIEW_RENDERER.KEY_ART_PICKER_USE_MAP')}
            </span>
            <span className="text-micro-1 text-ev-micro-muted">
              {t('VIEW_RENDERER.KEY_ART_PICKER_USE_MAP_HINT')}
            </span>
          </Button>
        ) : null}

        <div>
          <Button
            variant="secondary"
            size="sm"
            onPress={() => fileInputRef.current?.click()}
            data-testid="key-art-upload"
          >
            <Upload aria-hidden="true" className="mr-1 size-3.5" />
            {t('media:ART.UPLOAD')}
          </Button>
          <input
            ref={fileInputRef}
            type="file"
            // The formats the backend stores. SVG is excluded deliberately: it is
            // a document that can carry script, served from the app's own origin.
            accept="image/jpeg,image/png,image/webp,image/avif"
            className="hidden"
            aria-hidden="true"
            tabIndex={-1}
            onChange={(event) => {
              const file = event.target.files?.[0];
              // Reset so re-choosing the SAME file still fires a change.
              event.target.value = '';
              if (file) setPending({ source: file });
            }}
            data-testid="key-art-file-input"
          />
        </div>

        <Input
          size="sm"
          aria-label={t('VIEW_RENDERER.KEY_ART_PICKER_SEARCH')}
          placeholder={t('VIEW_RENDERER.KEY_ART_PICKER_SEARCH')}
          value={search}
          onChange={setSearch}
        />

        {candidates.isLoading ? (
          <div className="flex justify-center py-6">
            <Spinner size="md" label={t('VIEW_RENDERER.LOADING')} />
          </div>
        ) : null}

        {/* A FAILED list read is not an empty library. Both reach here with no
            items, so without this branch a picker that could not read told the
            caller there is nothing to choose from (review). Ahead of the empty
            branch, with a retry. */}
        {!candidates.isLoading && candidates.isError ? (
          <div className="flex flex-col items-start gap-2" data-testid="asset-picker-error">
            <p className="text-[12px] text-danger">
              {t('VIEW_RENDERER.KEY_ART_PICKER_LOAD_FAILED')}
            </p>
            <Button
              variant="ghost"
              size="sm"
              onPress={() => void candidates.refetch()}
              data-testid="asset-picker-retry"
              className="h-6 min-w-0 px-2 text-micro-1"
            >
              {t('common:ACTIONS.RETRY')}
            </Button>
          </div>
        ) : null}

        {!candidates.isLoading && !candidates.isError && (candidates.data?.length ?? 0) === 0 ? (
          <p className="text-[12px] text-text-secondary" data-testid="asset-picker-empty">
            {t('VIEW_RENDERER.KEY_ART_PICKER_EMPTY')}
          </p>
        ) : null}

        <ul className="grid grid-cols-2 gap-2" data-testid="asset-picker-grid">
          {(candidates.data ?? []).map((candidate) => {
            const usable = candidate.thumbnailPath !== null;
            return (
              <li key={candidate.assetId}>
                {/* Disabled WITH a reason, never silently unselectable: an image
                    with no derived thumbnail has no durable value to write. */}
                <Button
                  variant="unstyled"
                  isDisabled={!usable || setKeyArt.isPending}
                  onPress={() =>
                    setPending({
                      source: candidate.thumbnailPath as string,
                      sourceAssetId: candidate.assetId,
                    })
                  }
                  data-testid={`asset-picker-option-${candidate.assetId}`}
                  aria-label={t('VIEW_RENDERER.KEY_ART_PICKER_SELECT', { name: candidate.title })}
                  className={clsx(
                    'flex w-full flex-col gap-1 rounded-lg border p-1.5 text-left',
                    'border-[var(--surface-border)] bg-[var(--surface-bg)]',
                    usable ? 'hover:border-primary' : 'opacity-60'
                  )}
                >
                  {usable ? (
                    <img
                      src={candidate.thumbnailPath as string}
                      alt={candidate.title}
                      className="aspect-[16/10] w-full rounded object-cover"
                    />
                  ) : (
                    <span className="flex aspect-[16/10] w-full items-center justify-center rounded bg-[var(--surface-bg)]">
                      <ImageOff aria-hidden="true" className="size-4 text-ev-micro-muted" />
                    </span>
                  )}
                  <span className="truncate text-[11px] text-text">{candidate.title}</span>
                  {!usable ? (
                    <span
                      className="text-micro-1 text-ev-micro-muted"
                      data-testid={`asset-picker-unusable-${candidate.assetId}`}
                    >
                      {t('VIEW_RENDERER.KEY_ART_ASSET_NO_THUMBNAIL')}
                    </span>
                  ) : null}
                </Button>
              </li>
            );
          })}
        </ul>

        <ArtCropDialog
          isOpen={Boolean(pending)}
          onClose={() => setPending(null)}
          source={pending?.source ?? null}
          slot={DEFAULT_ART_SLOT}
          onConfirm={storeArt}
          title={t('VIEW_RENDERER.KEY_ART_PICKER_TITLE')}
        />
      </div>
    </SlidePanel>
  );
}
