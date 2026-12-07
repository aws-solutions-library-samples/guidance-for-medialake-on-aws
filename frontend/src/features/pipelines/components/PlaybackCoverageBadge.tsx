/**
 * PlaybackCoverageBadge — the reconciler's coverage verdict, rendered honestly.
 *
 * Coverage answers ONE question: is the recorded event history complete
 * enough to trust deterministic Playback for this run? The verdict is
 * written only by the coverage reconciler, so this badge never invents it:
 *
 * - `complete`  — recording verified through the terminal time; scrub/play
 *   is trustworthy.
 * - `partial`   — some expected ownership is missing; a finished run still
 *   plays back, labeled as partial.
 * - `pending` / absent on a non-terminal run — recording is still catching
 *   up (a normal state, not a defect).
 * - absent on a TERMINAL run — not yet verified; shown as "unverified",
 *   never silently as complete.
 *
 * Icon + text always (WCAG 2.1 AA — never color-only), matching StatusPill.
 */

import { ShieldCheck, ShieldAlert, ShieldQuestion, Clock } from 'lucide-react';
import { Badge, type BadgeVariant } from '@/shared/components/ui/primitives';
import { formatDateTime } from '@/shared/utils/format';
import { useI18n } from '@/i18n';
import { coverageRenderState } from './playbackCoverageModel';
import type { PlaybackCoverageSummary } from '../types';

type IconComp = typeof ShieldCheck;

const COVERAGE_STYLE: Record<string, { variant: BadgeVariant; Icon: IconComp }> = {
  complete: { variant: 'success', Icon: ShieldCheck },
  partial: { variant: 'warning', Icon: ShieldAlert },
  // Still inside the repair-sweep window — neutral, not a warning.
  verifying: { variant: 'default', Icon: Clock },
  pending: { variant: 'default', Icon: Clock },
  unverified: { variant: 'default', Icon: ShieldQuestion },
};

export interface PlaybackCoverageBadgeProps {
  /** The reconciler-owned coverage object; absent = not yet verified. */
  playback?: PlaybackCoverageSummary | null;
  /**
   * Whether the run is terminal. Coverage absent on an ACTIVE run renders as
   * "pending" (recording catches up); absent on a TERMINAL run renders as
   * "unverified" — two different truths that must not collapse.
   */
  terminal: boolean;
  /**
   * When the run ended. A `partial` verdict inside the repair-sweep window is
   * rendered as "verifying" rather than as a defect — see coverageRenderState.
   */
  endedAt?: string | null;
  className?: string;
}

export function PlaybackCoverageBadge({
  playback,
  terminal,
  endedAt,
  className,
}: PlaybackCoverageBadgeProps) {
  const { t } = useI18n('workflows');
  const state = coverageRenderState(playback, terminal, { endedAt });
  const { variant, Icon } = COVERAGE_STYLE[state];
  const label = t(`PIPELINES.PLAYBACK.COVERAGE.${state.toUpperCase()}`);
  // "Verifying" must explain itself — otherwise it is just another opaque
  // state. Every other state keeps the verified-through time when it has one,
  // rendered in the viewer's locale/timezone rather than as a raw ISO string.
  const verifiedThrough = formatDateTime(playback?.verifiedThroughAt);
  const title =
    state === 'verifying'
      ? t('PIPELINES.PLAYBACK.COVERAGE.VERIFYING_HINT')
      : verifiedThrough
        ? t('PIPELINES.PLAYBACK.COVERAGE.VERIFIED_THROUGH', {
            time: verifiedThrough,
          })
        : label;

  return (
    <Badge
      variant={variant}
      className={['inline-flex items-center gap-1.5 whitespace-nowrap', className ?? '']
        .filter(Boolean)
        .join(' ')}
      aria-label={label}
      title={title}
    >
      <Icon className="w-3 h-3 shrink-0" aria-hidden="true" />
      <span>{label}</span>
    </Badge>
  );
}
