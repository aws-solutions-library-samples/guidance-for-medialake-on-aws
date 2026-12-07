/**
 * CoverArtPicker — choose what a collection looks like on a card.
 *
 * Two sources, one outcome: upload a file, or pick an image already in the
 * collection. Either way the browser crops it and the cropped bytes are stored as
 * the collection's cover art. Picking an asset no longer stores a *reference* to
 * it — that model meant a cover vanished when the asset left the collection, and
 * it needed a presigned URL per card that expired.
 *
 * The colour swatch is unchanged and still matters: it is the accent used when
 * there is no cover at all.
 *
 * Requires a saved collection. The write is `PUT /collections/{id}/cover-art/...`,
 * so there is no id to write to while creating — the control says so rather than
 * silently accepting a choice it would drop.
 */

import { useMemo, useRef, useState } from 'react';
import { Check, ImageOff, Upload } from 'lucide-react';
import { clsx } from 'clsx';
import { Button, Spinner, toast } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { ArtCropDialog } from '@/shared/imaging/art-crop-dialog';
import { ArtCredit } from '@/shared/imaging/art-credit';
import { DEFAULT_ART_SLOT, type BakedArt } from '@/shared/imaging/art-bake';
import { useAssetDisplayEnrichment } from '@/features/dashboard/hooks/useFavoriteEnrichment';
import { useClearCollectionCoverArt, useCollectionItems, useSetCollectionCoverArt } from '../api';
import type { Collection } from '../types';
import { COVER_COLORS } from './cover-art';

export interface CoverArtPickerProps {
  /** Null while creating — cover art needs a collection id to write to. */
  collectionId: string | null;
  /** The saved collection, for the current cover. Absent while creating. */
  collection?: Collection | null;
  color: string | null;
  onChange: (next: { color?: string | null }) => void;
}

/** What the crop dialog is currently framing. */
interface PendingSource {
  source: string | File;
  /** Set when the source is an asset, so provenance records where it came from. */
  sourceAssetId?: string;
}

export function CoverArtPicker({ collectionId, collection, color, onChange }: CoverArtPickerProps) {
  const { t } = useI18n(['collections', 'common', 'media']);
  const { data: memberships, isLoading } = useCollectionItems(collectionId);
  const setCoverArt = useSetCollectionCoverArt();
  const clearCoverArt = useClearCollectionCoverArt();
  const fileInputRef = useRef<HTMLInputElement>(null);
  const [pending, setPending] = useState<PendingSource | null>(null);

  const currentCover = collection?.coverArt?.[DEFAULT_ART_SLOT];

  // Cover art is cut from an OWNING asset's poster; a segment item offers its asset.
  const assetIds = useMemo(
    () =>
      Array.from(
        new Set(
          (memberships ?? []).flatMap((m) => (m.ref.kind === 'entity' ? [] : [m.ref.assetId]))
        )
      ),
    [memberships]
  );
  const { byItemId, unavailableIds } = useAssetDisplayEnrichment(assetIds);

  // Only assets that actually resolve can be cropped; an unresolvable one would
  // open the crop dialog on a broken image.
  const candidates = useMemo(
    () =>
      assetIds
        .filter((id) => !unavailableIds?.has(id))
        .map((id) => ({ id, info: byItemId?.get(id) }))
        .filter((c) => Boolean(c.info?.thumbnailUrl)),
    [assetIds, byItemId, unavailableIds]
  );

  const handleConfirm = async (baked: BakedArt) => {
    if (!collectionId) return;
    await setCoverArt.mutateAsync({
      collectionId,
      slot: DEFAULT_ART_SLOT,
      baked,
      sourceAssetId: pending?.sourceAssetId,
    });
    toast.success(t('media:ART.SAVED'));
  };

  const handleClear = async () => {
    if (!collectionId) return;
    try {
      await clearCoverArt.mutateAsync({ collectionId, slot: DEFAULT_ART_SLOT });
      toast.success(t('media:ART.REMOVED'));
    } catch (error) {
      logger.error('[CoverArtPicker] could not clear cover art', { error });
      toast.error(t('media:ART.ERRORS.SAVE_FAILED'));
    }
  };

  return (
    <div className="space-y-3">
      {/* Colour */}
      <div>
        <p className="mb-1 text-sm text-text">{t('COVER.COLOR')}</p>
        <div className="flex flex-wrap items-center gap-1.5">
          {COVER_COLORS.map((swatch) => (
            <button
              key={swatch}
              type="button"
              aria-label={t('COVER.USE_COLOR', { color: swatch })}
              aria-pressed={color === swatch}
              onClick={() => onChange({ color: swatch })}
              className={clsx(
                'flex h-6 w-6 items-center justify-center rounded-full border',
                color === swatch ? 'border-text' : 'border-transparent'
              )}
              style={{ backgroundColor: swatch }}
              data-testid="cover-color"
            >
              {color === swatch && <Check className="h-3.5 w-3.5 text-white" />}
            </button>
          ))}
          <button
            type="button"
            aria-label={t('COVER.CLEAR_COLOR')}
            onClick={() => onChange({ color: null })}
            className="ml-1 rounded px-2 py-1 text-xs text-text-secondary hover:text-text"
            data-testid="cover-color-clear"
          >
            {t('common:ACTIONS.CLEAR')}
          </button>
        </div>
      </div>

      {/* Cover art */}
      <div>
        <p className="mb-1 text-sm text-text">{t('COVER.ART')}</p>

        {!collectionId ? (
          <p className="text-xs text-text-secondary">{t('COVER.SAVE_FIRST')}</p>
        ) : (
          <div className="space-y-2">
            {currentCover && (
              <div className="flex items-center gap-2">
                <span className="relative inline-block">
                  <img
                    src={currentCover.mediaPath}
                    alt={t('COVER.CURRENT')}
                    className="h-20 w-[53px] rounded border border-border object-cover"
                    data-testid="cover-current"
                  />
                  {/* The credit a licensed image obliges us to show, reachable from
                      the image itself. Renders nothing for an unattributed upload. */}
                  <ArtCredit attribution={currentCover.attribution} />
                </span>
                <Button
                  variant="secondary"
                  size="sm"
                  onPress={handleClear}
                  isDisabled={clearCoverArt.isPending}
                  data-testid="cover-clear-art"
                >
                  <ImageOff className="mr-1 h-3.5 w-3.5" />
                  {t('media:ART.REMOVE')}
                </Button>
              </div>
            )}

            <div className="flex items-center gap-2">
              <Button
                variant="secondary"
                size="sm"
                onPress={() => fileInputRef.current?.click()}
                data-testid="cover-upload"
              >
                <Upload className="mr-1 h-3.5 w-3.5" />
                {t('media:ART.UPLOAD')}
              </Button>
              <input
                ref={fileInputRef}
                type="file"
                // Formats the backend accepts. SVG is excluded on purpose: it is a
                // document that can carry script, and it is served from the app's
                // own origin.
                accept="image/jpeg,image/png,image/webp,image/avif"
                className="hidden"
                aria-hidden="true"
                tabIndex={-1}
                onChange={(event) => {
                  const file = event.target.files?.[0];
                  // Reset so choosing the SAME file again still fires a change.
                  event.target.value = '';
                  if (file) setPending({ source: file });
                }}
                data-testid="cover-file-input"
              />
            </div>

            <p className="text-xs text-text-secondary">{t('COVER.FROM_ASSET')}</p>
            {isLoading ? (
              <div className="flex justify-center py-3">
                <Spinner />
              </div>
            ) : candidates.length === 0 ? (
              <p className="text-xs text-text-secondary" data-testid="cover-no-assets">
                {t('COVER.NO_USABLE_ASSETS')}
              </p>
            ) : (
              <div className="flex flex-wrap gap-2">
                {candidates.slice(0, 12).map(({ id, info }) => (
                  <button
                    key={id}
                    type="button"
                    aria-label={t('COVER.USE_ASSET', { name: info?.displayName ?? id })}
                    onClick={() =>
                      setPending({ source: info?.thumbnailUrl ?? '', sourceAssetId: id })
                    }
                    className="relative h-14 w-20 overflow-hidden rounded border border-border"
                    data-testid="cover-asset"
                  >
                    <img
                      src={info?.thumbnailUrl}
                      alt={info?.displayName ?? id}
                      className="h-full w-full object-cover"
                    />
                  </button>
                ))}
              </div>
            )}
          </div>
        )}
      </div>

      <ArtCropDialog
        isOpen={Boolean(pending)}
        onClose={() => setPending(null)}
        source={pending?.source ?? null}
        slot={DEFAULT_ART_SLOT}
        onConfirm={handleConfirm}
        title={t('COVER.CROP_TITLE')}
      />
    </div>
  );
}
