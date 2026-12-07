/**
 * InvocationTierNotice — the Models surface's tier notice.
 *
 * Thin wrapper. The behaviour moved to
 * `@/shared/components/observability/InvocationTierNotice` when a second surface needed
 * it, because the rule it enforces is platform-wide: a cold read must SAY it came from
 * cold storage. A copy per surface is how one of them quietly stops saying it, and the
 * surface that stops is the one whose users are then misled with nothing failing to
 * reveal it.
 *
 * What stays here is this surface's i18n prefix. Kept as a named component rather than a
 * re-export so the models feature still has an obvious place to add model-specific
 * behaviour if it ever needs to.
 */

import {
  InvocationTierNotice as SharedInvocationTierNotice,
  type InvocationTierMeta,
} from '@/shared/components/observability/InvocationTierNotice';

export interface InvocationTierNoticeProps {
  meta: InvocationTierMeta;
  /** Whether any rows are on screen. Drives which message is the honest one. */
  hasRows: boolean;
  /** Invoked when the user chooses to search long-term storage. */
  onSearchArchive?: () => void;
  /** True while the archive query is running. */
  isSearchingArchive?: boolean;
}

export function InvocationTierNotice({
  meta,
  hasRows,
  onSearchArchive,
  isSearchingArchive = false,
}: InvocationTierNoticeProps) {
  return (
    <SharedInvocationTierNotice
      meta={meta}
      hasRows={hasRows}
      keyPrefix="AI_MODELS.INVOCATIONS.TIER"
      onSearchArchive={onSearchArchive}
      isSearching={isSearchingArchive}
    />
  );
}
