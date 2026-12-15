/** Pick an image asset (and optionally one of its representations) as a cover. */

import { useState } from 'react';
import { clsx } from 'clsx';
import { Button, Dialog, Input, Spinner } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useImageAssetCandidates } from './useImageAssetCandidates';

/** Mirrors the server's pattern for a representation name. */
export const REPRESENTATION_PATTERN = /^[A-Za-z0-9][A-Za-z0-9_./-]{0,63}$/;

export interface AssetSourceDialogProps {
  isOpen: boolean;
  onClose: () => void;
  onPick: (choice: { assetId: string; representation?: string }) => void;
  isPending?: boolean;
}

export function AssetSourceDialog(props: AssetSourceDialogProps) {
  // Remount on open so the search and the choice start empty.
  return <AssetSourceBody key={String(props.isOpen)} {...props} />;
}

function AssetSourceBody({ isOpen, onClose, onPick, isPending = false }: AssetSourceDialogProps) {
  const { t } = useI18n('collections');
  const [search, setSearch] = useState('');
  const [selected, setSelected] = useState<string | null>(null);
  const [representation, setRepresentation] = useState('');
  const candidates = useImageAssetCandidates(search, isOpen);

  const trimmed = representation.trim();
  const representationInvalid = trimmed !== '' && !REPRESENTATION_PATTERN.test(trimmed);
  const title = t('COVER_PICKER.ASSET_DIALOG_TITLE');

  return (
    <Dialog isOpen={isOpen} onClose={onClose} size="lg" aria-label={title}>
      <h2 className="text-lg font-semibold text-[var(--color-text)]">{title}</h2>
      <div className="mt-4 space-y-3">
        <Input
          label={t('COVER_PICKER.ASSET_SEARCH')}
          value={search}
          onChange={setSearch}
          data-testid="cover-asset-search"
        />
        {candidates.isLoading && <Spinner />}
        {candidates.isError && (
          <p role="alert" className="text-xs text-[var(--tier-danger-ink)]">
            {t('COVER_PICKER.ASSET_LOAD_ERROR')}
          </p>
        )}
        {candidates.data && candidates.data.length === 0 && (
          <p className="text-xs text-text-secondary" data-testid="cover-asset-empty">
            {t('COVER_PICKER.ASSET_EMPTY')}
          </p>
        )}
        <ul
          className="grid max-h-72 grid-cols-3 gap-2 overflow-y-auto"
          aria-label={t('COVER_PICKER.ASSET_LIST')}
        >
          {(candidates.data ?? []).map((candidate) => (
            <li key={candidate.assetId}>
              <Button
                variant="unstyled"
                aria-pressed={selected === candidate.assetId}
                onPress={() => setSelected(candidate.assetId)}
                className={clsx(
                  'flex w-full flex-col gap-1 rounded-lg border p-1.5 text-left',
                  selected === candidate.assetId
                    ? 'border-primary'
                    : 'border-[var(--surface-border)] hover:border-primary'
                )}
                data-testid="cover-asset-option"
              >
                {candidate.thumbnailPath ? (
                  <img
                    src={candidate.thumbnailPath}
                    alt=""
                    className="aspect-video w-full rounded object-cover"
                  />
                ) : null}
                <span className="truncate text-xs text-text">{candidate.title}</span>
              </Button>
            </li>
          ))}
        </ul>
        <Input
          label={t('COVER_PICKER.REPRESENTATION')}
          value={representation}
          onChange={setRepresentation}
          isInvalid={representationInvalid}
          aria-describedby="cover-representation-hint"
          maxLength={64}
          data-testid="cover-representation"
        />
        <p
          id="cover-representation-hint"
          className={clsx(
            'text-xs',
            representationInvalid ? 'text-[var(--tier-danger-ink)]' : 'text-text-secondary'
          )}
        >
          {representationInvalid
            ? t('COVER_PICKER.REPRESENTATION_INVALID')
            : t('COVER_PICKER.REPRESENTATION_HINT')}
        </p>
      </div>
      <div className="flex justify-end gap-2 pt-6">
        <Button variant="ghost" onPress={onClose} isDisabled={isPending}>
          {t('COVER_PICKER.CANCEL')}
        </Button>
        <Button
          variant="primary"
          isDisabled={!selected || representationInvalid || isPending}
          isPending={isPending}
          onPress={() =>
            selected && onPick({ assetId: selected, representation: trimmed || undefined })
          }
          data-testid="cover-asset-confirm"
        >
          {t('COVER_PICKER.USE_ASSET')}
        </Button>
      </div>
    </Dialog>
  );
}
