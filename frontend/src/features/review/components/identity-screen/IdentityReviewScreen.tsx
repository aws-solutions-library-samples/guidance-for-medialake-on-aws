/**
 * IdentityReviewScreen — the screen an identity question is reviewed on.
 *
 * One screen for every identity question the entities domain raises: voice proposals,
 * face proposals, name variants and evidence conflicts. Each question is its own review.
 * The reviews are on the left (`reviews?type=identity`, by tab, family, kind and search on
 * the server, a page at a time, optionally filed by person); the picked review shows each
 * of its sides as a card, its evidence, and one bar of decisions under them. Any piece of
 * evidence plays in place. `J` and `K` move between reviews in the order the list draws.
 *
 * The picked review is the route's `item`, so a link opens the screen on it. A review
 * that is not in the loaded list (another tab, a later page) is read on its own.
 */

import { useCallback, useEffect, useState } from 'react';
import { Link } from '@tanstack/react-router';
import { ChevronLeft } from 'lucide-react';
import { useDebouncedValue } from '@/hooks/useDebouncedValue';
import { useI18n } from '@/i18n';
import { useAssetTitles } from '@/features/entities/api/assetTitles';
import { Skeleton, Surface } from '@/shared/components/ui/primitives';
import { useIdentityProposals, useIdentityQueueCounts } from '../../api';
import { useReviewDetail } from '../../hooks/useReviewDetail';
import type { IdentityProposalGroup, IdentityProposalKind, Review } from '../../types/review';
import { proposalPayload } from '../../utils/identity-logic';
import {
  DEFAULT_IDENTITY_QUEUE_TAB,
  NEXT_KEY,
  PREVIOUS_KEY,
  groupByPerson,
  groupedOrder,
  keyBelongsElsewhere,
  nextAfterDecision,
  sameMoment,
  sharedEvidence,
  sideKey,
  stepSelection,
  tabScope,
  type IdentityQueueTab,
  type PlayableMoment,
} from '../../utils/identity-screen';
import { IdentityDecisionBar } from './IdentityDecisionBar';
import { IdentityEvidenceStrip } from './IdentityEvidenceStrip';
import { IdentityMomentPlayer } from './IdentityMomentPlayer';
import { IdentityReviewQueue } from './IdentityReviewQueue';
import { IdentitySideCard } from './IdentitySideCard';

/** Where the reviewer's "By person" choice is kept between visits. */
const GROUPED_STORAGE_KEY = 'medialake.review.identity.groupByPerson';

function readGroupedPreference(): boolean {
  try {
    return window.localStorage.getItem(GROUPED_STORAGE_KEY) === '1';
  } catch {
    return false;
  }
}

function writeGroupedPreference(grouped: boolean): void {
  try {
    window.localStorage.setItem(GROUPED_STORAGE_KEY, grouped ? '1' : '0');
  } catch {
    // Storage may be off (private mode, a policy): the choice lasts this visit only.
  }
}

export interface IdentityReviewScreenProps {
  /** The picked question's review id (the route's `item`); absent picks the first. */
  itemId?: string;
  /** Pick another question, or none. */
  onItemChange: (reviewId: string | null) => void;
}

export function IdentityReviewScreen({ itemId, onItemChange }: IdentityReviewScreenProps) {
  const { t } = useI18n('review');
  const [tab, setTab] = useState<IdentityQueueTab>(DEFAULT_IDENTITY_QUEUE_TAB);
  const [group, setGroup] = useState<IdentityProposalGroup | null>(null);
  const [kind, setKind] = useState<IdentityProposalKind | null>(null);
  const [search, setSearch] = useState('');
  const debouncedSearch = useDebouncedValue(search.trim());
  const [grouped, setGrouped] = useState<boolean>(readGroupedPreference);
  // The moment playing in place, and the review it belongs to: a moment of another
  // review is not shown, so moving on closes the player without an effect.
  const [played, setPlayed] = useState<{ reviewId: string; moment: PlayableMoment } | null>(null);

  const query = useIdentityProposals({
    ...tabScope(tab),
    proposalGroup: group,
    proposalKind: kind,
    q: debouncedSearch || null,
  });
  const counts = useIdentityQueueCounts();
  const { fetchNextPage } = query;
  const loadMore = useCallback(() => void fetchNextPage(), [fetchNextPage]);
  // The `identity` type also carries naming reviews, which open in the asset workspace.
  const items: Review[] = (query.data?.pages.flatMap((page) => page.data.items) ?? []).filter(
    (review) => proposalPayload(review) !== null
  );
  const groups = grouped ? groupByPerson(items) : null;
  // J / K walk the list in the order it is drawn.
  const ids = groups ? groupedOrder(groups) : items.map((review) => review.reviewId);

  // A linked review outside the loaded list is read on its own.
  const listed = itemId ? items.find((review) => review.reviewId === itemId) : undefined;
  const linked = useReviewDetail(itemId && !listed ? itemId : undefined);
  const linkedReview = linked.data && proposalPayload(linked.data) ? linked.data : null;

  const first = ids[0] ? (items.find((review) => review.reviewId === ids[0]) ?? null) : null;
  const selected: Review | null = itemId ? (listed ?? linkedReview) : first;
  const selectedId = selected?.reviewId ?? null;
  const payload = selected ? proposalPayload(selected) : null;
  const selectedLoading = Boolean(itemId) && !listed && linked.isLoading;

  const playing = played && played.reviewId === selectedId ? played.moment : null;
  const playingTitles = useAssetTitles(playing ? [playing.assetId] : []);
  const play = (moment: PlayableMoment) => {
    if (!selectedId) return;
    // Pressing the moment that is playing closes it.
    setPlayed(sameMoment(playing, moment) ? null : { reviewId: selectedId, moment });
  };

  const previousId = stepSelection(ids, selectedId, -1);
  const nextId = stepSelection(ids, selectedId, 1);
  const hasPrevious = previousId !== null && previousId !== selectedId;
  const hasNext = nextId !== null && nextId !== selectedId;

  // J / K move between questions, unless the key belongs to a field or to the player.
  useEffect(() => {
    const handler = (event: KeyboardEvent) => {
      if (event.ctrlKey || event.metaKey || event.altKey) return;
      if (keyBelongsElsewhere(event.target)) return;
      const key = event.key.toLowerCase();
      const target = key === NEXT_KEY ? nextId : key === PREVIOUS_KEY ? previousId : null;
      if (!target || target === selectedId) return;
      event.preventDefault();
      onItemChange(target);
    };
    window.addEventListener('keydown', handler);
    return () => window.removeEventListener('keydown', handler);
  }, [nextId, previousId, selectedId, onItemChange]);

  const rest = payload ? sharedEvidence(payload.subjects, payload.evidence) : [];

  return (
    <div className="flex h-[calc(100vh-6rem)] min-h-[36rem] w-full flex-col gap-4">
      <header className="shrink-0 space-y-1">
        <Link
          to="/review"
          className="inline-flex items-center gap-1 text-xs text-text-secondary hover:text-[var(--color-primary)]"
        >
          <ChevronLeft size={14} aria-hidden="true" />
          {t('DETAIL.BACK_TO_LIST')}
        </Link>
        <h1 className="text-3xl font-bold text-text">{t('IDENTITY_SCREEN.TITLE')}</h1>
        <p className="text-sm text-text-secondary">{t('IDENTITY_SCREEN.SUBTITLE')}</p>
      </header>

      <div className="grid min-h-0 flex-1 grid-cols-1 gap-4 lg:grid-cols-[20rem_minmax(0,1fr)]">
        <div className="flex min-h-0 flex-col max-lg:max-h-80">
          <IdentityReviewQueue
            items={items}
            selectedId={selectedId}
            onSelect={onItemChange}
            tab={tab}
            onTabChange={(next) => {
              setTab(next);
              onItemChange(null);
            }}
            counts={counts}
            group={group}
            kind={kind}
            onFilterChange={(nextGroup, nextKind) => {
              setGroup(nextGroup);
              setKind(nextKind);
              onItemChange(null);
            }}
            search={search}
            onSearchChange={(next) => {
              setSearch(next);
              onItemChange(null);
            }}
            groups={groups}
            onGroupedChange={(next) => {
              setGrouped(next);
              writeGroupedPreference(next);
            }}
            isLoading={query.isLoading}
            isError={query.isError}
            hasNextPage={Boolean(query.hasNextPage)}
            isFetchingNextPage={query.isFetchingNextPage}
            onLoadMore={loadMore}
          />
        </div>

        <section className="flex min-h-0 flex-col gap-3">
          {selected && payload ? (
            <>
              <div className="min-h-0 flex-1 space-y-3 overflow-y-auto">
                <div
                  role="group"
                  aria-label={t('IDENTITY_SCREEN.SIDES_LABEL')}
                  className={
                    payload.subjects.length > 2
                      ? 'grid gap-3 md:grid-cols-2 xl:grid-cols-3'
                      : 'grid gap-3 md:grid-cols-2'
                  }
                >
                  {payload.subjects.map((subject, index) => (
                    <IdentitySideCard
                      key={sideKey(subject, index)}
                      subject={subject}
                      evidence={payload.evidence}
                      kind={payload.proposalKind}
                      playing={playing}
                      onPlay={play}
                    />
                  ))}
                </div>

                <IdentityEvidenceStrip
                  evidence={rest}
                  kind={payload.proposalKind}
                  showHeading
                  playing={playing}
                  onPlay={play}
                />

                {playing ? (
                  <IdentityMomentPlayer
                    moment={playing}
                    title={playingTitles[playing.assetId] ?? playing.assetId}
                    onClose={() => setPlayed(null)}
                  />
                ) : null}
                {/* No "in N and M assets" line: the counts in a proposal are a snapshot
                    from when it was raised (often 0), and each person card shows the
                    person's assets as they are now. */}
              </div>

              <IdentityDecisionBar
                // A new question starts with no decision picked.
                key={selected.reviewId}
                review={selected}
                payload={payload}
                onDecided={() => onItemChange(nextAfterDecision(ids, selected.reviewId))}
                onPrevious={() => onItemChange(previousId)}
                onNext={() => onItemChange(nextId)}
                hasPrevious={hasPrevious}
                hasNext={hasNext}
              />
            </>
          ) : selectedLoading || query.isLoading ? (
            <div className="grid gap-3 md:grid-cols-2" aria-hidden="true">
              <Skeleton className="h-64 w-full rounded-xl" />
              <Skeleton className="h-64 w-full rounded-xl" />
            </div>
          ) : (
            <Surface variant="card" className="p-8 text-center text-sm text-text-secondary">
              <p role="status">
                {items.length === 0 ? t('IDENTITY_QUEUE.EMPTY') : t('IDENTITY_SCREEN.NO_SELECTION')}
              </p>
            </Surface>
          )}
        </section>
      </div>
    </div>
  );
}
