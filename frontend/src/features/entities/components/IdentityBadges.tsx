/**
 * Identity badges — kind, verification and lifecycle.
 *
 * One component, because the same three values render in the detail header, on a
 * card and (later) in an identity review panel, and the colour of
 * `verificationState` in particular is a claim about how much a name is trusted.
 * Three copies of that mapping would eventually disagree — so the mapping itself
 * lives in `identity-labels.ts`, which the card projection can import without
 * pulling in a component.
 *
 * Renders `null` when the entity carries no identity model at all — a location,
 * or any type that has none — so callers can mount it unconditionally.
 */

import { Badge } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import type { IdentityKind, IdentityLifecycleState, IdentityVerificationState } from '../types';
import {
  LIFECYCLE_BADGE_VARIANT,
  VERIFICATION_BADGE_VARIANT,
  identityKindLabelKey,
  identityLifecycleLabelKey,
  identityVerificationLabelKey,
} from './identity-labels';

export interface IdentityBadgesProps {
  identityKind?: IdentityKind;
  verificationState?: IdentityVerificationState;
  lifecycleState?: IdentityLifecycleState;
  /**
   * Lifecycle is noise in a list where it is nearly always `active` — the default
   * view already excludes `draft` and `merged`. Shown on the detail page, where
   * the state is part of what the reader came for.
   */
  showLifecycle?: boolean;
  className?: string;
}

export function IdentityBadges({
  identityKind,
  verificationState,
  lifecycleState,
  showLifecycle = false,
  className,
}: IdentityBadgesProps) {
  const { t } = useI18n('entities');

  if (!identityKind && !verificationState && !(showLifecycle && lifecycleState)) {
    return null;
  }

  return (
    <div className={className ?? 'flex flex-wrap items-center gap-1.5'}>
      {identityKind && <Badge variant="primary">{t(identityKindLabelKey(identityKind))}</Badge>}
      {verificationState && (
        <Badge variant={VERIFICATION_BADGE_VARIANT[verificationState]}>
          {t(identityVerificationLabelKey(verificationState))}
        </Badge>
      )}
      {showLifecycle && lifecycleState && (
        <Badge variant={LIFECYCLE_BADGE_VARIANT[lifecycleState]}>
          {t(identityLifecycleLabelKey(lifecycleState))}
        </Badge>
      )}
    </div>
  );
}
