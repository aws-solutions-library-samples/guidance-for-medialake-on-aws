/**
 * `InterviewTiming` — where an interview sits in its programme hour: start, end and
 * duration, then one chip per part for an interview an ad break interrupted, and
 * the breaks as plain text.
 *
 * Every time is a link to the hour at that time, with the interview's range (or the
 * part's) marked in the player's scrubber. A part opens at its own start and marks its
 * own span. Renders nothing for an entity that is not a timed interview (or monologue).
 * A story renders nothing here either: its header is the title, status and start,
 * and its hero (`KeyArt`, cue kind `story`) already shows the
 * story's range labelled as a story; the asset route carries no range kind, so a link
 * from here would label the story's range "Interview" in the player.
 *
 * An interview that knows its guest's first turn opens there: the title link and
 * "Open in player" start at the guest, the range still covers the lead-in, and the row
 * offers both "From the guest" and "From the start".
 */

import type { ReactNode } from 'react';
import { Link } from '@/shared/components/navigation/spaceLinks';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { formatTimecode } from '@/shared/utils/format';
import type { Entity } from '../types';
import { interviewLinkSearch, interviewSpanOf, spanLinkSearch } from '../model/interviewSpan';

/** Seconds as `hh:mm:ss`, the way the entity's own start and end read. */
function clock(seconds: number): string {
  const total = Math.max(0, Math.floor(seconds));
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${pad(Math.floor(total / 3600))}:${pad(Math.floor((total % 3600) / 60))}:${pad(total % 60)}`;
}

const TIME_LINK =
  'rounded font-mono text-text hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]';
const CHIP =
  'inline-flex items-center rounded-md px-2 py-[3.5px] text-[10px] font-bold ring-1 ring-[var(--surface-border)]';

export function InterviewTiming({
  entity,
  className,
  'data-testid': testId = 'entity-view-interview-timing',
}: {
  entity: Entity | null | undefined;
  className?: string;
  'data-testid'?: string;
}) {
  const { t } = useI18n('entities');
  const span = entity ? interviewSpanOf(entity) : null;
  if (!span || span.kind === 'story') return null;
  const { assetId, startSeconds, endSeconds, parts, breaks, guestStartSeconds } = span;
  const search = spanLinkSearch(span, 'guest');
  const fromStart = spanLinkSearch(span, 'start');
  const start = clock(startSeconds);
  const guest = guestStartSeconds === null ? null : clock(guestStartSeconds);
  const end = endSeconds === null ? null : clock(endSeconds);
  const joined = parts.length > 1;

  return (
    <div
      data-testid={testId}
      aria-label={t('INTERVIEW_TIMING.TITLE')}
      role="group"
      className={clsx('space-y-1.5 text-[12px] text-text-secondary', className)}
    >
      <p className="flex flex-wrap items-center gap-x-2 gap-y-1">
        {guest !== null ? (
          <>
            <Link
              to="/assets/$assetId"
              params={{ assetId }}
              search={search}
              aria-label={t('INTERVIEW_TIMING.OPEN_AT', { time: guest })}
              className={TIME_LINK}
              data-testid={`${testId}-from-guest`}
            >
              {t('INTERVIEW_TIMING.FROM_GUEST', { time: guest })}
            </Link>
            <span aria-hidden="true">·</span>
            <Link
              to="/assets/$assetId"
              params={{ assetId }}
              search={fromStart}
              aria-label={t('INTERVIEW_TIMING.OPEN_AT', { time: start })}
              className={TIME_LINK}
              data-testid={`${testId}-start`}
            >
              {t('INTERVIEW_TIMING.FROM_START', { time: start })}
            </Link>
          </>
        ) : (
          <Link
            to="/assets/$assetId"
            params={{ assetId }}
            search={search}
            aria-label={t('INTERVIEW_TIMING.OPEN_AT', { time: start })}
            className={TIME_LINK}
            data-testid={`${testId}-start`}
          >
            {t('INTERVIEW_TIMING.START', { time: start })}
          </Link>
        )}
        {end !== null && endSeconds !== null ? (
          <>
            <span aria-hidden="true">·</span>
            <Link
              to="/assets/$assetId"
              params={{ assetId }}
              // The end itself: a range cannot start where it ends, so none is marked.
              search={{ t: endSeconds }}
              aria-label={t('INTERVIEW_TIMING.OPEN_AT', { time: end })}
              className={TIME_LINK}
              data-testid={`${testId}-end`}
            >
              {t('INTERVIEW_TIMING.END', { time: end })}
            </Link>
            <span aria-hidden="true">·</span>
            <span data-testid={`${testId}-duration`}>
              {t('INTERVIEW_TIMING.DURATION', {
                duration: formatTimecode((endSeconds - startSeconds) * 1000),
              })}
            </span>
          </>
        ) : null}
        <span aria-hidden="true">·</span>
        <Link
          to="/assets/$assetId"
          params={{ assetId }}
          search={search}
          className={clsx(TIME_LINK, 'font-sans font-semibold text-accent')}
          data-testid={`${testId}-open`}
        >
          {t('INTERVIEW_TIMING.OPEN_IN_PLAYER')}
        </Link>
      </p>
      {joined || breaks.length > 0 ? (
        <p className="flex flex-wrap items-center gap-1.5">
          {joined
            ? parts.map((part, index) => {
                const partStart = clock(part.startSeconds);
                return (
                  <Link
                    key={`part-${part.startSeconds}`}
                    to="/assets/$assetId"
                    params={{ assetId }}
                    search={{
                      ...interviewLinkSearch(part.startSeconds, part.endSeconds, [part]),
                      // The guest mark only on the part the guest joins in.
                      ...(guestStartSeconds !== null &&
                      guestStartSeconds >= part.startSeconds &&
                      guestStartSeconds < part.endSeconds
                        ? { gj: guestStartSeconds }
                        : {}),
                    }}
                    aria-label={t('INTERVIEW_TIMING.OPEN_AT', { time: partStart })}
                    className={clsx(
                      CHIP,
                      'bg-[var(--surface-bg)] text-text-secondary hover:text-text hover:underline',
                      'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]'
                    )}
                    data-testid={`${testId}-part-${index + 1}`}
                  >
                    {t('INTERVIEW_PARTS.PART', {
                      number: index + 1,
                      start: partStart,
                      end: clock(part.endSeconds),
                    })}
                  </Link>
                );
              })
            : null}
          {breaks.map((gap) => (
            <span
              key={`break-${gap.startSeconds}`}
              className={clsx(CHIP, 'bg-status-warning-bg text-status-warning-text')}
              data-testid={`${testId}-break`}
            >
              {t('INTERVIEW_PARTS.BREAK', {
                start: clock(gap.startSeconds),
                end: clock(gap.endSeconds),
              })}
            </span>
          ))}
        </p>
      ) : null}
    </div>
  );
}

/**
 * The header title's text, as a link to the interview in its programme hour (at the
 * guest's first turn when known) when the entity is a timed interview or monologue; the
 * plain text otherwise, a story included (see `InterviewTiming`).
 */
export function InterviewTitleLink({
  entity,
  children,
}: {
  entity: Entity | null | undefined;
  children: ReactNode;
}) {
  const span = entity ? interviewSpanOf(entity) : null;
  if (!span || span.kind === 'story') return <>{children}</>;
  return (
    <Link
      to="/assets/$assetId"
      params={{ assetId: span.assetId }}
      search={spanLinkSearch(span, 'guest')}
      className="rounded text-text hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
      data-testid="entity-view-title-link"
    >
      {children}
    </Link>
  );
}
