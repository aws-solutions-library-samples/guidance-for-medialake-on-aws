/**
 * BatchReviewPage — PARKED.
 *
 * The base-vs-variants batch workspace is out of scope for wave 1. This file is
 * intentionally kept but no route is registered for it. The full implementation
 * (asset viewers, annotations, per-segment decisions) lands later; the
 * previous mock-backed scaffold is recoverable from git history.
 */

import { Surface } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';

export function BatchReviewPage() {
  const { t } = useI18n('review');
  return (
    <Surface variant="card" className="max-w-xl mx-auto p-8 text-center">
      <p className="text-sm text-text-secondary">{t('DETAIL.WORKSPACE_PENDING')}</p>
    </Surface>
  );
}
