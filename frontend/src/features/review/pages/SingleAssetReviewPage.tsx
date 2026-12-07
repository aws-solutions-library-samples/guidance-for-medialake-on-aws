/**
 * SingleAssetReviewPage — PARKED.
 *
 * The single-asset review workspace (asset viewer, annotation drawing,
 * conversation panel, per-segment decision panel) comes later and is not built in
 * wave 1. This file is intentionally kept but unwired; the wave-1 detail route
 * renders a minimal shell via `ReviewDetailRoute`. The previous mock-backed
 * scaffold is recoverable from git history.
 */

import { Surface } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';

export function SingleAssetReviewPage() {
  const { t } = useI18n('review');
  return (
    <Surface variant="card" className="max-w-xl mx-auto p-8 text-center">
      <p className="text-sm text-text-secondary">{t('DETAIL.WORKSPACE_PENDING')}</p>
    </Surface>
  );
}
