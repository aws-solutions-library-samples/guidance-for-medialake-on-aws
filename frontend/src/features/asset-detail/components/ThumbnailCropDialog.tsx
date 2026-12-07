/**
 * ThumbnailCropDialog — thumbnail art direction for an image asset.
 *
 * Hosts the crop-select RECT adapter over the
 * asset's viewing proxy, emits the selected MASTER-px rect to the
 * thumbnail-crop endpoint (PUT), or clears it (DELETE — back to the
 * 'auto' ladder). Regeneration runs asynchronously through the pipeline;
 * the toast reflects the accepted request, not completion.
 */

import { useState } from 'react';
import { clsx } from 'clsx';
import { Dialog, Button } from '@/shared/components/ui/primitives';
import { CropSelect, type PixelRect } from '@/shared/imaging/crop-select';
import {
  useSetThumbnailCrop,
  useClearThumbnailCrop,
  type ThumbnailCropRect,
} from '@/features/assets/api';
import { toast } from '@/shared/toast';
import { useI18n } from '@/i18n';
import type { Asset } from '../types';

export interface ThumbnailCropDialogProps {
  isOpen: boolean;
  onClose: () => void;
  asset: Asset;
}

/** Crop-box aspect presets (the rect's own aspect is preserved end-to-end). */
const ASPECTS = [
  { id: 'square', value: 1 },
  { id: 'landscape', value: 16 / 9 },
  { id: 'portrait', value: 3 / 4 },
] as const;

export function ThumbnailCropDialog({ isOpen, onClose, asset }: ThumbnailCropDialogProps) {
  const { t } = useI18n(['assets', 'common']);
  const [aspectId, setAspectId] = useState<(typeof ASPECTS)[number]['id']>('square');
  const [rect, setRect] = useState<PixelRect | null>(null);

  const setCrop = useSetThumbnailCrop();
  const clearCrop = useClearThumbnailCrop();
  const isBusy = setCrop.isPending || clearCrop.isPending;

  const typeMetadata = asset.type === 'image' ? asset.typeMetadata : undefined;
  const aspect = ASPECTS.find((a) => a.id === aspectId)?.value ?? 1;

  const handleSave = async () => {
    if (!rect) return;
    try {
      await setCrop.mutateAsync({ assetId: asset.assetId, rect: rect as ThumbnailCropRect });
      toast.success(t('THUMBNAIL_CROP.SAVED'));
      onClose();
    } catch {
      toast.error(t('THUMBNAIL_CROP.FAILED'));
    }
  };

  const handleClear = async () => {
    try {
      await clearCrop.mutateAsync(asset.assetId);
      toast.success(t('THUMBNAIL_CROP.CLEARED'));
      onClose();
    } catch {
      toast.error(t('THUMBNAIL_CROP.FAILED'));
    }
  };

  return (
    <Dialog isOpen={isOpen} onClose={onClose} size="lg" aria-label={t('THUMBNAIL_CROP.TITLE')}>
      <div className="flex flex-col gap-4">
        <div>
          <h2 className="text-base font-semibold text-text">{t('THUMBNAIL_CROP.TITLE')}</h2>
          <p className="mt-1 text-sm text-text-secondary">{t('THUMBNAIL_CROP.DESCRIPTION')}</p>
        </div>

        {/* Aspect presets — art direction only; nothing is distorted. */}
        <div
          className="flex items-center gap-2"
          role="radiogroup"
          aria-label={t('THUMBNAIL_CROP.ASPECT')}
        >
          {ASPECTS.map(({ id }) => (
            <button
              key={id}
              type="button"
              role="radio"
              aria-checked={aspectId === id}
              onClick={() => setAspectId(id)}
              className={clsx(
                'rounded-lg border px-3 py-1.5 text-sm transition-colors duration-150',
                aspectId === id
                  ? 'border-[var(--color-primary)] text-[var(--color-primary)]'
                  : 'border-[var(--surface-border)] text-text-secondary hover:text-text'
              )}
            >
              {t(`THUMBNAIL_CROP.ASPECT_${id.toUpperCase()}`)}
            </button>
          ))}
        </div>

        {/* Crop surface over the viewing proxy. */}
        <div className="relative h-[420px] w-full overflow-hidden rounded-xl bg-surface">
          {asset.url ? (
            <CropSelect
              imageUrl={asset.url}
              aspect={aspect}
              masterWidthPx={typeMetadata?.width}
              masterHeightPx={typeMetadata?.height}
              onRectChange={setRect}
            />
          ) : (
            <div className="flex h-full items-center justify-center text-sm text-text-secondary">
              {t('PLAYER.FAILED_TO_LOAD_IMAGE')}
            </div>
          )}
        </div>

        <div className="flex items-center justify-between gap-2">
          <Button variant="ghost" onPress={() => void handleClear()} isDisabled={isBusy}>
            {t('THUMBNAIL_CROP.CLEAR')}
          </Button>
          <div className="flex items-center gap-2">
            <Button variant="ghost" onPress={onClose} isDisabled={isBusy}>
              {t('common:ACTIONS.CANCEL')}
            </Button>
            <Button
              variant="primary"
              onPress={() => void handleSave()}
              isDisabled={!rect || !asset.url || isBusy}
            >
              {t('THUMBNAIL_CROP.SAVE')}
            </Button>
          </div>
        </div>
      </div>
    </Dialog>
  );
}
