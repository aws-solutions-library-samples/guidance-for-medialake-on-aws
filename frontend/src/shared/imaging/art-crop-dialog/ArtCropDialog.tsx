/**
 * ArtCropDialog — frame an image, then hand the caller the bytes to store.
 *
 * One dialog for every presentation-art surface (an entity's key art, a
 * collection's cover) because the interaction is identical and the shape of the
 * result must not drift between them: crop at the slot's aspect, encode, return
 * {@link BakedArt}. The caller owns the request; this owns the framing.
 *
 * Two sources, one path
 * ---------------------
 * A user either uploads a file or picks an image already in the library. Both end
 * here and both produce a stored object, which is a deliberate change from the
 * older model where picking an asset stored a *reference* to it. The reference
 * approach meant a cover could silently disappear when the asset moved, and it
 * left two kinds of value in one field forever. The cost is one stored object per
 * pick; the gain is that everything downstream — supersede, attribution, the
 * credits page — has exactly one case to handle.
 */

import { useCallback, useId, useMemo, useState, useSyncExternalStore } from 'react';
import { Heading } from 'react-aria-components';
import { Button, Dialog } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { CropSelect } from '../crop-select';
import type { PixelRect } from '../crop-select/rect';
import { ArtBakeError, bakeArt, SLOT_ASPECT, type ArtSlot, type BakedArt } from '../art-bake';

interface ObjectUrlStore {
  subscribe: (onChange: () => void) => () => void;
  getSnapshot: () => string | null;
}

const NO_FILE_STORE: ObjectUrlStore = { subscribe: () => () => {}, getSnapshot: () => null };

/**
 * An object URL for `blob` that exists only while something is subscribed to it: minted on
 * the first subscription, revoked when the last one leaves.
 */
function createObjectUrlStore(blob: Blob): ObjectUrlStore {
  let url: string | null = null;
  let subscribers = 0;
  return {
    subscribe: () => {
      if (subscribers++ === 0) url = URL.createObjectURL(blob);
      return () => {
        if (--subscribers === 0 && url) {
          URL.revokeObjectURL(url);
          url = null;
        }
      };
    },
    getSnapshot: () => url,
  };
}

export interface ArtCropDialogProps {
  isOpen: boolean;
  onClose: () => void;
  /**
   * What to crop: a same-origin image URL (a `/media/*` path) or a File the user
   * just chose. `null` while no source has been selected yet.
   */
  source: string | File | null;
  /** Which shape to crop to. Drives the crop box and the frame the art fills. */
  slot: ArtSlot;
  /**
   * Master pixel dimensions of the source, when known. Absent means the loaded
   * image's own pixels ARE master space, which is correct for a File and for a
   * `/media/display/*` object.
   */
  masterWidthPx?: number;
  masterHeightPx?: number;
  /** Receives the bytes. Throwing here surfaces as the dialog's error state. */
  onConfirm: (baked: BakedArt) => Promise<void>;
  /** Heading; defaults to a generic "Frame the image". */
  title?: string;
}

export function ArtCropDialog({
  isOpen,
  onClose,
  source,
  slot,
  masterWidthPx,
  masterHeightPx,
  onConfirm,
  title,
}: ArtCropDialogProps) {
  const { t } = useI18n(['common', 'media']);
  const titleId = useId();
  const [rect, setRect] = useState<PixelRect | null>(null);
  const [isSaving, setIsSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);

  // A File source needs an object URL to preview. It is minted when the dialog
  // subscribes to it — not in render or useMemo — so it can be revoked when the
  // source changes or the dialog unmounts; minting it in render leaked one Blob
  // per pick for the document lifetime. Each File gets its own store, so a newly
  // picked File never renders against the previous (revoked) URL.
  const fileStore = useMemo(
    () => (source && typeof source !== 'string' ? createObjectUrlStore(source) : NO_FILE_STORE),
    [source]
  );
  const fileUrl = useSyncExternalStore(fileStore.subscribe, fileStore.getSnapshot);

  const previewUrl = typeof source === 'string' ? source : source ? fileUrl : null;

  const handleConfirm = useCallback(async () => {
    if (!source || !rect) return;
    setError(null);
    setIsSaving(true);
    try {
      // Bake from the ORIGINAL source, not the preview object URL: for a File the
      // preview URL is revoked when the source changes or this dialog unmounts,
      // and re-reading the File is what keeps the bytes valid if the user reopens.
      const baked = await bakeArt(source, rect);
      await onConfirm(baked);
      onClose();
    } catch (err) {
      // An ArtBakeError carries an i18n key so the message stays translatable; a
      // failure from onConfirm is the caller's (usually an API error) and is shown
      // as a generic save failure, with the detail logged rather than rendered.
      if (err instanceof ArtBakeError) {
        setError(t(`media:${err.i18nKey}`));
      } else {
        logger.error('[ArtCropDialog] could not save presentation art', { error: err });
        setError(t('media:ART.ERRORS.SAVE_FAILED'));
      }
    } finally {
      setIsSaving(false);
    }
  }, [source, rect, onConfirm, onClose, t]);

  return (
    <Dialog isOpen={isOpen} onClose={onClose} size="xl" aria-labelledby={titleId}>
      <div className="flex flex-col gap-4 p-5">
        <Heading slot="title" id={titleId} className="text-lg font-medium text-text">
          {title ?? t('media:ART.CROP_TITLE')}
        </Heading>

        <p className="text-sm text-text-secondary">{t('media:ART.CROP_HELP')}</p>

        <div
          className="relative h-[420px] w-full overflow-hidden rounded bg-surface-bg"
          data-testid="art-crop-surface"
        >
          {previewUrl ? (
            <CropSelect
              imageUrl={previewUrl}
              aspect={SLOT_ASPECT[slot]}
              masterWidthPx={masterWidthPx}
              masterHeightPx={masterHeightPx}
              onRectChange={setRect}
            />
          ) : source ? null : (
            <p className="flex h-full items-center justify-center text-sm text-text-secondary">
              {t('media:ART.NO_SOURCE')}
            </p>
          )}
        </div>

        {error && (
          <p role="alert" className="text-sm text-danger" data-testid="art-crop-error">
            {error}
          </p>
        )}

        <div className="flex justify-end gap-2">
          <Button variant="secondary" onPress={onClose} isDisabled={isSaving}>
            {t('common:ACTIONS.CANCEL')}
          </Button>
          <Button
            variant="primary"
            onPress={handleConfirm}
            // Disabled until the cropper has settled on a region: confirming with
            // no rect would bake the whole image at the wrong aspect.
            isDisabled={!rect || isSaving}
            data-testid="art-crop-confirm"
          >
            {isSaving ? t('common:ACTIONS.SAVING') : t('common:ACTIONS.SAVE')}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}
