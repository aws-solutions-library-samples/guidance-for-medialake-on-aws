/** Credits for the slots that need one: an upload's credit line, an asset's reference. */

import { useI18n } from '@/i18n';
import { useCoverCredits } from '../api';
import type { CoverCredit } from '../types';

export function CoverCredits({ collectionId }: { collectionId: string }) {
  const { t } = useI18n('collections');
  const { data, isError } = useCoverCredits(collectionId);
  if (isError) {
    return (
      <p role="alert" className="text-xs text-[var(--tier-danger-ink)]">
        {t('COVER_PICKER.CREDITS_ERROR')}
      </p>
    );
  }
  if (!data || data.length === 0) return null;
  return (
    <section aria-label={t('COVER_PICKER.CREDITS')} data-testid="cover-credits">
      <h3 className="text-sm font-medium text-text">{t('COVER_PICKER.CREDITS')}</h3>
      <ul className="mt-1 space-y-1 text-xs text-text-secondary">
        {data.map((credit) => (
          <li key={credit.slot} data-testid="cover-credit">
            {describe(credit, t)}
          </li>
        ))}
      </ul>
    </section>
  );
}

function describe(
  credit: CoverCredit,
  t: (key: string, params?: Record<string, unknown>) => string
) {
  const slot = t(`COVER_PICKER.SLOTS.${credit.slot.toUpperCase()}`);
  if (credit.source === 'upload') {
    return t('COVER_PICKER.CREDIT_UPLOAD', { slot, credit: credit.credit ?? '' });
  }
  return t('COVER_PICKER.CREDIT_ASSET', {
    slot,
    assetId: credit.assetId ?? '',
    representation: credit.representation ? ` (${credit.representation})` : '',
  });
}
