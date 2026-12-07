/**
 * The evidence side of an identity naming review.
 *
 * Replaces the generic checklist for `identity.naming`, and everything it shows comes from
 * the review's own typed payload — which is a **copy** taken at review-creation time, not a
 * pointer into the run that produced it. A review can sit in a queue for weeks; the
 * run's scratch space cannot be a dependency, and the 90-day pipeline-data lifecycle would
 * otherwise quietly empty this gallery.
 *
 * Three things a reviewer needs, in the order they need them:
 *
 * 1. **The crops.** Ranked best-frame first, because rank 1 is the frontal, well-lit frame
 *    the quality ranking put there — asking somebody to identify a person from an
 *    arbitrary profile shot is a worse question.
 * 2. **What the machine already thinks.** The celebrity vote and the ranked collection
 *    matches, each with its similarity and the face model version that produced it. A
 *    suppressed match is shown *marked*, never omitted: a reviewer who cannot see that a
 *    keep-distinct constraint fired is left wondering why an obvious match is missing, and
 *    is liable to recreate the pairing somebody already rejected.
 * 3. **Where it came from.** Selecting an occurrence seeks the existing player to its moment
 *    and the existing overlay draws its box. No new player, no second overlay engine.
 */

import { clsx } from 'clsx';
import { EyeOff, Sparkles } from 'lucide-react';
import { useSignedMediaKey } from '@/features/asset-detail/api/playback';
import { useI18n } from '@/i18n';
import { Badge } from '@/shared/components/ui/primitives';
import { formatDuration } from '@/shared/utils';
import type { IdentityNamingPayload, RankedMatch, SubjectOccurrence } from '../../types/review';
import { bestOccurrence, rankMatches, seekTargetMs } from '../../utils/identity-logic';
import type { AssetViewerHandle } from '../viewers/types';

export interface IdentityCandidatePanelProps {
  payload: IdentityNamingPayload;
  /** The live viewer handle. Null until it mounts, which disables seeking rather than
   *  queueing it — a seek that fires later would move the player under the reviewer. */
  viewer: AssetViewerHandle | null;
  selectedOccurrenceId: string | null;
  onSelectOccurrence: (occurrenceId: string) => void;
  /** Pre-fill the decision form from a ranked match the reviewer clicked. */
  onUseMatch?: (match: RankedMatch) => void;
}

/** A crop thumbnail, signed on demand. */
function OccurrenceThumbnail({
  occurrence,
  isSelected,
  onSelect,
  label,
}: {
  occurrence: SubjectOccurrence;
  isSelected: boolean;
  onSelect: () => void;
  label: string;
}) {
  const { data: cropUrl } = useSignedMediaKey(occurrence.cropKey);

  return (
    <button
      type="button"
      onClick={onSelect}
      aria-pressed={isSelected}
      aria-label={label}
      className={clsx(
        'relative h-20 w-20 shrink-0 overflow-hidden rounded-lg border',
        'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary',
        isSelected ? 'border-primary' : 'border-border hover:border-primary/60'
      )}
    >
      {/*
        Empty alt. The crop is of somebody who is not named yet — that is the whole question
        being asked — so inventing a description would put a claim about who they are into
        the accessibility tree. The button's own aria-label carries the position and time.
      */}
      {cropUrl ? (
        <img src={cropUrl} alt="" className="h-full w-full object-cover" loading="lazy" />
      ) : (
        <span className="flex h-full w-full items-center justify-center text-[10px] text-text-secondary">
          {/* A crop past its retention window is retention working, not a failure to report. */}
          <EyeOff className="h-4 w-4" aria-hidden />
        </span>
      )}
    </button>
  );
}

/** One ranked collection match. */
function MatchRow({
  match,
  onUse,
  labels,
}: {
  match: RankedMatch;
  onUse?: () => void;
  labels: { use: string; suppressed: string; model: string };
}) {
  const suppressed = Boolean(match.suppressed);

  return (
    <li
      className={clsx(
        'flex items-center gap-2 rounded-lg border px-2 py-1.5 text-xs',
        suppressed ? 'border-border/60 bg-surface/40 opacity-70' : 'border-border bg-surface/60'
      )}
      data-testid={`match-${match.entityId}`}
    >
      <span className="min-w-0 flex-1 truncate text-text" title={match.name || match.entityId}>
        {match.name || match.entityId}
      </span>
      <span className="shrink-0 tabular-nums text-text-secondary">
        {match.similarity.toFixed(1)}
      </span>
      {match.faceModelVersion ? (
        <span className="shrink-0 text-[10px] text-text-secondary" title={labels.model}>
          {match.faceModelVersion}
        </span>
      ) : null}
      {suppressed ? (
        // Marked, not hidden. The reason is the useful part: it tells the reviewer that a
        // person already decided these are different people.
        <Badge variant="warning" title={match.suppressionReason}>
          {labels.suppressed}
        </Badge>
      ) : onUse ? (
        <button
          type="button"
          onClick={onUse}
          className="shrink-0 rounded px-1.5 py-0.5 text-[10px] text-primary hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
        >
          {labels.use}
        </button>
      ) : null}
    </li>
  );
}

export function IdentityCandidatePanel({
  payload,
  viewer,
  selectedOccurrenceId,
  onSelectOccurrence,
  onUseMatch,
}: IdentityCandidatePanelProps) {
  const { t } = useI18n(['review', 'common']);

  const occurrences = payload.subjectOccurrences ?? [];
  const ranked = rankMatches(payload.rankedMatches ?? []);
  const best = bestOccurrence(occurrences);
  const activeId = selectedOccurrenceId ?? best?.occurrenceId ?? null;

  const select = (occurrence: SubjectOccurrence) => {
    onSelectOccurrence(occurrence.occurrenceId);
    // Seek only on explicit user intent, never reactively from state — the workspace's
    // one-way playback rule. A null viewer simply does not seek.
    const target = seekTargetMs(occurrence);
    if (viewer && target != null) viewer.seekTo(target);
  };

  return (
    <div className="space-y-4 p-3" data-testid="identity-candidate-panel">
      <section className="space-y-2">
        <h3 className="text-sm font-semibold text-text">{t('IDENTITY.EVIDENCE.TITLE')}</h3>
        {occurrences.length === 0 ? (
          <p className="text-sm text-text-secondary">{t('IDENTITY.EVIDENCE.EMPTY')}</p>
        ) : (
          <>
            <div className="flex flex-wrap gap-2">
              {occurrences.map((occurrence) => (
                <OccurrenceThumbnail
                  key={occurrence.occurrenceId}
                  occurrence={occurrence}
                  isSelected={occurrence.occurrenceId === activeId}
                  onSelect={() => select(occurrence)}
                  label={t('IDENTITY.EVIDENCE.OCCURRENCE_LABEL', {
                    at: formatDuration((seekTargetMs(occurrence) ?? 0) / 1000) || '0s',
                  })}
                />
              ))}
            </div>
            <p className="text-xs text-text-secondary">
              {t('IDENTITY.EVIDENCE.COUNT', { count: occurrences.length })}
            </p>
          </>
        )}
      </section>

      {payload.celebrityVote ? (
        <section className="space-y-1">
          <h3 className="flex items-center gap-1 text-sm font-semibold text-text">
            <Sparkles className="h-3.5 w-3.5" aria-hidden />
            {t('IDENTITY.VOTE.TITLE')}
          </h3>
          <p className="text-sm text-text">{payload.celebrityVote.name}</p>
          {/*
            The datapoint count is not decoration: a vote decided on two frames and one
            decided on ten are different levels of evidence, and the reviewer is the one who
            should weigh that rather than the threshold alone.
          */}
          <p className="text-xs text-text-secondary">
            {t('IDENTITY.VOTE.DETAIL', {
              score: payload.celebrityVote.score.toFixed(1),
              datapoints: payload.celebrityVote.datapoints,
            })}
          </p>
        </section>
      ) : null}

      <section className="space-y-2">
        <h3 className="text-sm font-semibold text-text">{t('IDENTITY.MATCHES.TITLE')}</h3>
        {ranked.length === 0 ? (
          <p className="text-sm text-text-secondary">{t('IDENTITY.MATCHES.EMPTY')}</p>
        ) : (
          <ul className="space-y-1">
            {ranked.map((match) => (
              <MatchRow
                key={`${match.entityId}-${match.similarity}`}
                match={match}
                onUse={onUseMatch && !match.suppressed ? () => onUseMatch(match) : undefined}
                labels={{
                  use: t('IDENTITY.MATCHES.USE'),
                  suppressed: t('IDENTITY.MATCHES.SUPPRESSED'),
                  model: t('IDENTITY.MATCHES.MODEL_VERSION'),
                }}
              />
            ))}
          </ul>
        )}
      </section>

      {/*
        Provenance, not a link. `candidateRef` says "this decision came from that cluster in
        that run" for audit; nothing dereferences it, and the artifact it names may well have
        expired by the time somebody reads this.
      */}
      <section className="space-y-1">
        <h3 className="text-sm font-semibold text-text">{t('IDENTITY.PROVENANCE.TITLE')}</h3>
        <p className="break-all text-xs text-text-secondary">
          {t('IDENTITY.PROVENANCE.DETAIL', {
            runId: payload.candidateRef?.runId ?? '—',
            clusterId: payload.candidateRef?.clusterId ?? '—',
          })}
        </p>
      </section>
    </div>
  );
}
