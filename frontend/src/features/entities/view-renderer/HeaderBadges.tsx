/**
 * `HeaderBadges` — the `stchip` row, which is deliberately TWO things.
 *
 * The contract's `header` carries only field bindings (`badgeBindings`), while
 * The design system's status / origin / confidence chips are top-level `Entity` fields with no
 * binding channel at all. So this row renders the resolved bindings **plus** the
 * state chips, and the split is visible in the DOM (`data-badge-kind`) rather than
 * only in a comment — a later story reading the header as fully data-driven would
 * otherwise delete the chips as "unbound".
 *
 * Bound badge text is author/metadata-sourced and therefore untrusted:
 * plain text children only, escaped at the component boundary,
 * rendered as entered. State chip text is i18n.
 *
 * The row renders nothing when there is nothing to render — an empty chip row would
 * be exactly the dead chrome the header must not draw.
 */

import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { IdentityBadges } from '../components/IdentityBadges';
import { AnalysisStatusBadge } from '../components/AnalysisStatusBadge';
import type { AnalysisStatusInfo, InterviewParts } from '../model/analysisStatus';
import type { EntityStateChips, HeaderBadge } from './headerBindings';
import type { Entity } from '../types';

interface HeaderBadgesProps {
  boundBadges: readonly HeaderBadge[];
  stateChips: EntityStateChips;
  /**
   * The identity model's three values, when the entity has them.
   *
   * A SEPARATE vocabulary from `stateChips`, which is why it is a separate prop rather
   * than three more chips: `status` (`active`/`inactive`/`deprecated`) and `lifecycleState`
   * (`draft`/`active`/`merged`/`archived`) both contain the word "active" and mean
   * different things, so they are rendered side by side rather than merged.
   *
   * Rendered through `IdentityBadges` rather than reimplemented as chips here, because the
   * colour of `verificationState` is a claim about how much a name is trusted and a second
   * copy of that mapping would eventually disagree with `identity-labels.ts`.
   */
  identity?: Pick<Entity, 'identityKind' | 'verificationState' | 'lifecycleState'>;
  /**
   * Live or final, for an interview analysed from a live source. A state of
   * the entity's CONTENT rather than of its record, so it is its own prop; `null` for every
   * other entity. While live the end is not known yet, which the row says beside the badge.
   */
  analysisStatus?: AnalysisStatusInfo | null;
  /**
   * The parts of an interview an ad break interrupted, and the breaks: the
   * interview covers its overall start to end, and the row lists what was spoken with the
   * breaks cut out. `null` for an interview without a break and every other entity.
   */
  interviewParts?: InterviewParts | null;
  className?: string;
  'data-testid'?: string;
}

const CHIP_BASE =
  'inline-flex items-center gap-1.5 rounded-md px-2 py-[3.5px] text-[10px] font-bold ring-1';

/** Tone per state chip. Semantic status tokens only — never a palette colour. */
const STATE_TONE = {
  status: 'bg-status-warning-bg text-status-warning-text ring-[var(--surface-border)]',
  origin: 'bg-[var(--surface-bg)] text-text-secondary ring-[var(--surface-border)]',
  confidence: 'bg-[var(--surface-bg)] text-text-secondary ring-[var(--surface-border)]',
} as const;

/**
 * i18n keys per state value, spelled out rather than built from the value.
 *
 * A computed `` t(`STATUS.${value.toUpperCase()}`) `` is invisible to the
 * `i18n-key-sync` hook and to grep, so a missing FR translation would ship as a
 * raw key on screen. `Entity['status']` and `Entity['origin']` are closed unions,
 * so an exhaustive record also makes a new member a type error rather than a
 * silent fallthrough.
 */
const STATUS_KEY = {
  active: 'VIEW_RENDERER.STATUS_ACTIVE',
  inactive: 'VIEW_RENDERER.STATUS_INACTIVE',
  deprecated: 'VIEW_RENDERER.STATUS_DEPRECATED',
  deleted: 'VIEW_RENDERER.STATUS_DELETED',
  purging: 'VIEW_RENDERER.STATUS_PURGING',
} as const;

const ORIGIN_KEY = {
  manual: 'VIEW_RENDERER.ORIGIN_MANUAL',
  workflow: 'VIEW_RENDERER.ORIGIN_WORKFLOW',
  // `system` is what the Entity Service stores for a record a pipeline minted, and it was
  // missing here: the response model types `origin` as an open string, so nothing made the
  // frontend union agree with it. `ORIGIN_KEY['system']` was `undefined`, `t(undefined)`
  // rendered as empty, and every pipeline-minted identity carried a blank chip — dead
  // chrome that also silently dropped the one fact the chip exists to state. Found on a
  // face-pipeline identity, whose origin is always `system`.
  system: 'VIEW_RENDERER.ORIGIN_SYSTEM',
} as const;

/** `hh:mm:ss.sss` as `hh:mm:ss`: a chip has no room for milliseconds. */
function clock(value: string): string {
  return value.replace(/\.\d+$/, '');
}

export function HeaderBadges({
  boundBadges,
  stateChips,
  identity,
  analysisStatus = null,
  interviewParts = null,
  className,
  'data-testid': testId = 'entity-view-header-badges',
}: HeaderBadgesProps) {
  const { t } = useI18n('entities');

  // An origin the label map does not know renders NO chip rather than an empty one. The
  // response model types `origin` as an open string, so a value this build has never heard
  // of is a real possibility, and a blank chip is worse than an absent one.
  const originKey = stateChips.origin !== null ? ORIGIN_KEY[stateChips.origin] : undefined;

  const hasIdentity = Boolean(
    identity?.identityKind || identity?.verificationState || identity?.lifecycleState
  );
  const hasState =
    stateChips.status !== null || originKey !== undefined || stateChips.confidence !== null;
  if (
    boundBadges.length === 0 &&
    !hasState &&
    !hasIdentity &&
    analysisStatus === null &&
    interviewParts === null
  ) {
    return null;
  }

  return (
    <div data-testid={testId} className={clsx('flex flex-wrap items-center gap-1.5', className)}>
      {boundBadges.map((badge) => (
        <span
          key={badge.id}
          data-testid={`header-badge-${badge.id}`}
          data-badge-kind="bound"
          className={clsx(
            CHIP_BASE,
            'bg-[var(--surface-bg)] text-text ring-[var(--surface-border)]'
          )}
        >
          {badge.text}
        </span>
      ))}
      {analysisStatus !== null ? (
        <>
          <AnalysisStatusBadge info={analysisStatus} data-testid="header-badge-analysis-status" />
          {analysisStatus.status === 'live' ? (
            <span
              data-testid="header-badge-end-ongoing"
              data-badge-kind="state"
              className={clsx(CHIP_BASE, STATE_TONE.origin)}
            >
              {t('ANALYSIS_STATUS.END_ONGOING')}
            </span>
          ) : null}
        </>
      ) : null}
      {interviewParts !== null ? (
        <>
          {interviewParts.parts.map((part, index) => (
            <span
              key={`part-${part.startTime}`}
              data-testid={`header-badge-interview-part-${index + 1}`}
              data-badge-kind="state"
              className={clsx(CHIP_BASE, STATE_TONE.origin)}
            >
              {t('INTERVIEW_PARTS.PART', {
                number: index + 1,
                start: clock(part.startTime),
                end: clock(part.endTime),
              })}
            </span>
          ))}
          {interviewParts.breaks.map((gap) => (
            <span
              key={`break-${gap.startTime}`}
              data-testid="header-badge-interview-break"
              data-badge-kind="state"
              className={clsx(CHIP_BASE, STATE_TONE.status)}
            >
              {t('INTERVIEW_PARTS.BREAK', { start: clock(gap.startTime), end: clock(gap.endTime) })}
            </span>
          ))}
        </>
      ) : null}
      {stateChips.status !== null ? (
        <span
          data-testid="header-badge-status"
          data-badge-kind="state"
          className={clsx(CHIP_BASE, STATE_TONE.status)}
        >
          {t(STATUS_KEY[stateChips.status])}
        </span>
      ) : null}
      {stateChips.origin !== null && originKey !== undefined ? (
        <span
          data-testid="header-badge-origin"
          data-badge-kind="state"
          className={clsx(CHIP_BASE, STATE_TONE.origin)}
        >
          {t(originKey)}
        </span>
      ) : null}
      {stateChips.confidence !== null ? (
        <span
          data-testid="header-badge-confidence"
          data-badge-kind="state"
          className={clsx(CHIP_BASE, STATE_TONE.confidence, 'font-mono')}
        >
          {t('VIEW_RENDERER.CONFIDENCE', {
            percent: Math.round(stateChips.confidence * 100),
          })}
        </span>
      ) : null}
      {/*
        The identity triple, last in the row. `showLifecycle` because this IS the detail
        page — the list deliberately hides lifecycle, where it is nearly always `active`,
        but "draft" on a machine-named identity is a large part of what the reader came for.

        Mounted here rather than in the governance panels because these three values belong
        to the "what is this thing" line, and because they are props off the entity the
        header already has — no extra read on any page.
      */}
      {hasIdentity ? (
        <IdentityBadges
          identityKind={identity?.identityKind}
          verificationState={identity?.verificationState}
          lifecycleState={identity?.lifecycleState}
          showLifecycle
          className="flex flex-wrap items-center gap-1.5"
        />
      ) : null}
    </div>
  );
}
