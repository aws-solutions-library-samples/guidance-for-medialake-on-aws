/**
 * One cover slot: what it shows now, who set it, and the three ways to change it (an asset,
 * an uploaded image, or automatic). Writes go through the cover hooks; nothing is local state
 * except the open dialog and the file problem being shown.
 */

import { useRef, useState } from 'react';
import { Image as ImageIcon, RotateCcw, Upload } from 'lucide-react';
import { Button, Input, toast } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { useHydratedItem, useHydratedItems, useResetCover, useSetCover } from '../api';
import { useOwnerNames } from '../mappers';
import type { CollectionSummary, CoverSlot, CoverSlotView } from '../types';
import { AssetSourceDialog } from './AssetSourceDialog';
import {
  COVER_ACCEPTED_TYPES,
  inspectCoverImage,
  type CoverImageProblem,
} from './inspectCoverImage';
import { hydrationInputOf } from './hydrationInput';
import { useCoverImageUrl } from './useCoverImageUrl';

export interface CoverSlotEditorProps {
  collection: CollectionSummary;
  slot: CoverSlot;
  /** False hides the controls: the caller may read the cover but not change it. */
  canEdit: boolean;
}

export function CoverSlotEditor({ collection, slot, canEdit }: CoverSlotEditorProps) {
  const { t } = useI18n('collections');
  const view = collection.cover[slot];
  const setCover = useSetCover();
  const resetCover = useResetCover();
  const fileInput = useRef<HTMLInputElement>(null);
  const [assetOpen, setAssetOpen] = useState(false);
  const [problem, setProblem] = useState<CoverImageProblem | null>(null);
  const [credit, setCredit] = useState('');
  const busy = setCover.isPending || resetCover.isPending;

  const run = async (action: () => Promise<unknown>, failure: string) => {
    try {
      await action();
      toast.success(t('COVER_PICKER.SAVED'));
      return true;
    } catch (error) {
      logger.error('[CoverSlotEditor] cover change failed', { error });
      toast.error(failure);
      return false;
    }
  };

  const pickAsset = async (choice: { assetId: string; representation?: string }) => {
    const done = await run(
      () =>
        setCover.mutateAsync({
          collectionId: collection.id,
          slot,
          data: { source: 'asset', ...choice },
        }),
      t('COVER_PICKER.SAVE_FAILED')
    );
    if (done) setAssetOpen(false);
  };

  const upload = async (file: File) => {
    setProblem(null);
    const checked = await inspectCoverImage(file);
    if (!checked.ok) {
      setProblem(checked.problem);
      return;
    }
    await run(
      () =>
        setCover.mutateAsync({
          collectionId: collection.id,
          slot,
          data: {
            source: 'upload',
            imageBase64: checked.imageBase64,
            credit: credit.trim() || undefined,
          },
        }),
      t('COVER_PICKER.SAVE_FAILED')
    );
  };

  const slotLabel = t(`COVER_PICKER.SLOTS.${slot.toUpperCase()}`);

  return (
    <section
      className="space-y-2 rounded-lg border border-border p-3"
      aria-label={slotLabel}
      data-testid={`cover-slot-${slot}`}
    >
      <h3 className="text-sm font-medium text-text">{slotLabel}</h3>
      <SlotPreview view={view} slot={slot} label={slotLabel} />
      <SlotSource view={view} />

      {canEdit && (
        <>
          <div className="flex flex-wrap gap-2">
            <Button
              variant="secondary"
              size="sm"
              isDisabled={busy}
              onPress={() => setAssetOpen(true)}
              data-testid={`cover-${slot}-asset`}
            >
              <ImageIcon className="mr-1 h-3.5 w-3.5" aria-hidden="true" />
              {t('COVER_PICKER.CHOOSE_ASSET')}
            </Button>
            <Button
              variant="secondary"
              size="sm"
              isDisabled={busy}
              onPress={() => fileInput.current?.click()}
              data-testid={`cover-${slot}-upload`}
            >
              <Upload className="mr-1 h-3.5 w-3.5" aria-hidden="true" />
              {t('COVER_PICKER.UPLOAD')}
            </Button>
            <Button
              variant="secondary"
              size="sm"
              isDisabled={busy || view.source === 'auto'}
              onPress={() =>
                void run(
                  () => resetCover.mutateAsync({ collectionId: collection.id, slot }),
                  t('COVER_PICKER.SAVE_FAILED')
                )
              }
              data-testid={`cover-${slot}-reset`}
            >
              <RotateCcw className="mr-1 h-3.5 w-3.5" aria-hidden="true" />
              {t('COVER_PICKER.RESET_TO_AUTO')}
            </Button>
            <input
              ref={fileInput}
              type="file"
              // Bitmaps only: SVG is a document that can carry script.
              accept={COVER_ACCEPTED_TYPES.join(',')}
              className="hidden"
              aria-hidden="true"
              tabIndex={-1}
              data-testid={`cover-${slot}-file`}
              onChange={(event) => {
                const file = event.target.files?.[0];
                // Reset so choosing the same file again still fires a change.
                event.target.value = '';
                if (file) void upload(file);
              }}
            />
          </div>
          <Input
            label={t('COVER_PICKER.CREDIT')}
            value={credit}
            onChange={setCredit}
            maxLength={500}
            size="sm"
            data-testid={`cover-${slot}-credit`}
          />
          {problem && (
            <p role="alert" className="text-xs text-[var(--tier-danger-ink)]">
              {t(`COVER_PICKER.PROBLEMS.${problem}`)}
            </p>
          )}
          <AssetSourceDialog
            isOpen={assetOpen}
            onClose={() => setAssetOpen(false)}
            onPick={(choice) => void pickAsset(choice)}
            isPending={setCover.isPending}
          />
        </>
      )}
    </section>
  );
}

function SlotSource({ view }: { view: CoverSlotView }) {
  const { t } = useI18n('collections');
  const names = useOwnerNames();
  const setBy = view.setBy;
  let who: string | null = null;
  if (setBy) {
    const [kind, id = ''] = setBy.split(':');
    if (kind === 'user') who = names({ kind: 'user', id }) ?? t('COVER_PICKER.SET_BY_USER');
    else if (kind === 'service') who = t('COVER_PICKER.SET_BY_SERVICE');
    else if (kind === 'api_key') who = t('COVER_PICKER.SET_BY_API_KEY');
  }
  return (
    <p className="text-xs text-text-secondary" data-testid="cover-source">
      {t(`COVER_PICKER.SOURCES.${view.source.toUpperCase()}`)}
      {who ? ` · ${t('COVER_PICKER.SET_BY', { name: who })}` : ''}
    </p>
  );
}

function SlotPreview({
  view,
  slot,
  label,
}: {
  view: CoverSlotView;
  slot: CoverSlot;
  label: string;
}) {
  if (view.source === 'upload') return <UploadPreview view={view} slot={slot} label={label} />;
  if (view.source === 'asset') return <AssetPreview view={view} label={label} />;
  return <AutoPreview refs={view.refs} />;
}

const frame = 'flex h-24 items-center justify-center overflow-hidden rounded bg-surface-variant';

function UploadPreview({
  view,
  slot,
  label,
}: {
  view: Extract<CoverSlotView, { source: 'upload' }>;
  slot: CoverSlot;
  label: string;
}) {
  const { t } = useI18n('collections');
  const { url, isLoading, isError } = useCoverImageUrl(view.imagePath, view.setAt);
  return (
    <div className={frame} data-testid={`cover-${slot}-preview`}>
      {url ? (
        <img
          src={url}
          alt={t('COVER_PICKER.PREVIEW_ALT', { slot: label })}
          className="h-full object-contain"
        />
      ) : (
        <span className="text-xs text-text-secondary">
          {isLoading ? t('COVER_PICKER.LOADING') : isError ? t('COVER_PICKER.IMAGE_ERROR') : ''}
        </span>
      )}
    </div>
  );
}

function AssetPreview({
  view,
  label,
}: {
  view: Extract<CoverSlotView, { source: 'asset' }>;
  label: string;
}) {
  const { t } = useI18n('collections');
  const { item } = useHydratedItem({
    refKey: `ASSET#${view.assetId}`,
    kind: 'asset',
    refId: view.assetId,
  });
  const summary = item?.state === 'found' && item.summary?.kind === 'asset' ? item.summary : null;
  return (
    <div className="space-y-1">
      <div className={frame}>
        {summary?.thumbnailPath ? (
          <img
            src={summary.thumbnailPath}
            alt={t('COVER_PICKER.PREVIEW_ALT', { slot: label })}
            className="h-full object-contain"
          />
        ) : (
          <span className="text-xs text-text-secondary">
            {item && item.state !== 'found' ? t('COVER_PICKER.ASSET_UNAVAILABLE') : ''}
          </span>
        )}
      </div>
      <p className="text-xs text-text-secondary">
        {summary?.title ?? view.assetId}
        {view.representation ? ` (${view.representation})` : ''}
      </p>
    </div>
  );
}

function AutoPreview({ refs }: { refs: { refKey: string }[] }) {
  const { t } = useI18n('collections');
  const inputs = refs.flatMap((ref) => {
    const input = hydrationInputOf(ref.refKey);
    return input ? [input] : [];
  });
  const { map } = useHydratedItems(inputs);
  if (inputs.length === 0) {
    return (
      <div className={frame} data-testid="cover-auto-empty">
        <span className="text-xs text-text-secondary">{t('COVER_PICKER.AUTO_EMPTY')}</span>
      </div>
    );
  }
  return (
    <div className="flex gap-1" data-testid="cover-auto-preview">
      {inputs.map((input) => {
        const entry = map[input.refKey];
        const summary = entry?.state === 'found' ? entry.summary : undefined;
        const src = summary?.kind === 'asset' ? summary.thumbnailPath : summary?.thumbnail;
        return (
          <div key={input.refKey} className="h-16 w-16 overflow-hidden rounded bg-surface-variant">
            {src ? <img src={src} alt="" className="h-full w-full object-cover" /> : null}
          </div>
        );
      })}
    </div>
  );
}
