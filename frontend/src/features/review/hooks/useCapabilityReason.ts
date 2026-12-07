/**
 * useCapabilityReason — the translated reason a server capability is denied.
 *
 * `review.viewer` carries stable reason codes (domain/capabilities.py); this maps them to
 * the copy shown on disabled controls. Null when allowed, or when no capability was sent.
 */

import { useCallback } from 'react';
import { useI18n } from '@/i18n';
import type { Capability } from '../types/review';

export function useCapabilityReason() {
  const { t } = useI18n('review');
  return useCallback(
    (c: Capability | undefined): string | null =>
      c && !c.allowed && c.reason ? t(`WORKSPACE.CAPABILITY.${c.reason.toUpperCase()}`) : null,
    [t]
  );
}
