/**
 * CoverPicker: the three cover slots (poster, banner, square) of a saved collection, each with
 * its own source, plus the credits view. A collection that does not exist yet has no cover to
 * write to, so the picker says to save first.
 */

import { useI18n } from '@/i18n';
import { COVER_SLOTS, type CollectionSummary } from '../types';
import { CoverCredits } from './CoverCredits';
import { CoverSlotEditor } from './CoverSlotEditor';

export interface CoverPickerProps {
  /** Null while creating. */
  collection: CollectionSummary | null;
}

export function CoverPicker({ collection }: CoverPickerProps) {
  const { t } = useI18n('collections');
  return (
    <div className="space-y-3" data-testid="cover-picker">
      <p className="text-sm text-text">{t('COVER_PICKER.TITLE')}</p>
      {!collection ? (
        <p className="text-xs text-text-secondary">{t('COVER_PICKER.SAVE_FIRST')}</p>
      ) : (
        <>
          {COVER_SLOTS.map((slot) => (
            <CoverSlotEditor
              key={slot}
              collection={collection}
              slot={slot}
              canEdit={collection.canEdit}
            />
          ))}
          <CoverCredits collectionId={collection.id} />
        </>
      )}
    </div>
  );
}
