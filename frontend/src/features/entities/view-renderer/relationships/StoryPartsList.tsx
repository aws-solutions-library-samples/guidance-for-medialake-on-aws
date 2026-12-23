/**
 * `relationship-list` with `renderer: 'parts'` — a story's parts in time order.
 *
 * One row per incoming `part-of-story` edge, sorted by the part's absolute start
 * (`storyParts`): a kind badge (interview or monologue), the part's time range in its
 * hour, the part's name linking to its own page, its description clamped to two lines,
 * and "Play", which opens the hour at the part (at the guest's first turn for an
 * interview, with the whole part marked). The section's first read is
 * `RelationshipListSection`'s; this draws its rows.
 *
 * ## Every part, not the first page
 *
 * The section route answers one page (at most 100 rows) in `createdAt` order, and a
 * story holds up to {@link MAX_STORY_PARTS} parts. Sorting one page by start would show
 * the newest parts "in time order" and drop the earliest without a word, so when the
 * section's total is larger than the first page this walks the route's cursor to the end
 * (bounded by the per-story cap) and draws the whole set. While the walk runs, or if a
 * later page fails, the first page stays on screen with "N of M" under it.
 */

import { Link } from '@/shared/components/navigation/spaceLinks';
import { clsx } from 'clsx';
import { Play } from 'lucide-react';
import { useI18n } from '@/i18n';
import { useCursorPages } from '@/shared/api/useCursorPages';
import { Chip } from '@/shared/components/ui/primitives';
import { formatTimecode } from '@/shared/utils/format';
import type { RelationshipSectionRow } from '../../api';
import { spanLinkSearch } from '../../model/interviewSpan';
import { CounterpartLink } from './RelationshipChrome';
import { counterpartTitle, type EdgeDirection } from './relationshipSectionModel';
import { storyParts, type StoryPart } from './storySectionModel';

/** The pipeline's per-story part cap (`MAX_PARTS_PER_STORY` in reconcile-live-partition). */
export const MAX_STORY_PARTS = 200;

/** The section route's page ceiling (`section_common.MAX_PAGE_SIZE`). */
const SECTION_MAX_PAGE_SIZE = 100;

/**
 * The rows to draw: the first page when it is the whole section, else every page of the
 * section read through its cursor (held until the first page shows there is more).
 */
function useAllStoryPartRows({
  entityId,
  relationshipType,
  direction,
  counterpartTypes,
  firstPage,
  total,
}: {
  entityId: string;
  relationshipType: string;
  direction: EdgeDirection;
  counterpartTypes: readonly string[] | undefined;
  firstPage: readonly RelationshipSectionRow[];
  total: number;
}): { rows: readonly RelationshipSectionRow[]; complete: boolean } {
  const needsWalk = total > firstPage.length;
  const counterparts =
    counterpartTypes && counterpartTypes.length > 0 ? counterpartTypes.join(',') : null;
  const walk = useCursorPages<RelationshipSectionRow>({
    queryKey: [
      'entities',
      entityId,
      'sections',
      'relationships',
      'story-parts',
      relationshipType,
      direction,
      counterparts,
    ],
    path: `entities/${entityId}/sections/relationships`,
    params: {
      relationshipType,
      direction,
      sort: 'createdAt',
      order: 'asc',
      ...(counterparts === null ? {} : { counterpartTypes: counterparts }),
    },
    pageSize: SECTION_MAX_PAGE_SIZE,
    maxPages: Math.ceil(MAX_STORY_PARTS / SECTION_MAX_PAGE_SIZE),
    enabled: needsWalk && entityId !== '' && relationshipType !== '',
  });
  if (!needsWalk) return { rows: firstPage, complete: true };
  const walked = !walk.isLoading && !walk.isFetchingNextPage && !walk.hasMore && !walk.isError;
  if (walked && walk.rows.length >= firstPage.length) {
    return { rows: walk.rows, complete: !walk.truncated && walk.rows.length >= total };
  }
  return { rows: firstPage, complete: false };
}

function PartKindBadge({ part }: { part: StoryPart }) {
  const { t } = useI18n('entities');
  if (part.kind === null) return null;
  return (
    <Chip size="sm" variant="soft" data-testid={`story-part-kind-${part.row.relationshipId}`}>
      {part.kind === 'interview' ? t('STORY.PART_KIND.INTERVIEW') : t('STORY.PART_KIND.MONOLOGUE')}
    </Chip>
  );
}

function PartPlayLink({ part }: { part: StoryPart }) {
  const { t } = useI18n('entities');
  if (part.hourAssetId === null || part.startSeconds === null) return null;
  const search = spanLinkSearch(
    {
      startSeconds: part.startSeconds,
      endSeconds: part.endSeconds,
      parts: part.parts,
      guestStartSeconds: part.guestStartSeconds,
    },
    'guest'
  );
  return (
    <Link
      to="/assets/$assetId"
      params={{ assetId: part.hourAssetId }}
      search={search}
      data-testid={`story-part-play-${part.row.relationshipId}`}
      className={clsx(
        'inline-flex shrink-0 items-center gap-1 rounded px-1.5 py-0.5 text-micro-1 font-semibold text-accent',
        'hover:underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]'
      )}
    >
      <Play aria-hidden="true" className="size-3" />
      {t('STORY.PLAY')}
    </Link>
  );
}

export function StoryPartsList({
  sectionId,
  entityId,
  relationshipType,
  direction,
  counterpartTypes,
  rows: firstPage,
  total,
}: {
  sectionId: string;
  /** The page (story) entity id, for the pivot telemetry and the full read. */
  entityId: string;
  relationshipType: string;
  direction: EdgeDirection;
  counterpartTypes?: readonly string[];
  /** The section's first page. */
  rows: readonly RelationshipSectionRow[];
  /** The section's whole-section total. */
  total: number;
}) {
  const { t } = useI18n('entities');
  const untitled = t('VIEW_RENDERER.UNTITLED_ENTITY');
  const { rows, complete } = useAllStoryPartRows({
    entityId,
    relationshipType,
    direction,
    counterpartTypes,
    firstPage,
    total,
  });
  const parts = storyParts(rows);
  if (parts.length === 0) {
    return (
      <p
        className="text-[11.5px] text-text-secondary"
        data-testid={`story-parts-empty-${sectionId}`}
      >
        {t('STORY.PARTS_EMPTY')}
      </p>
    );
  }
  return (
    <>
      <ol
        className="divide-y divide-[var(--surface-border)]"
        data-testid={`story-parts-${sectionId}`}
      >
        {parts.map((part) => {
          const { row } = part;
          const range =
            part.startSeconds === null
              ? null
              : part.endSeconds === null
                ? formatTimecode(part.startSeconds * 1000)
                : t('INTERVIEW_TIMING.RANGE', {
                    start: formatTimecode(part.startSeconds * 1000),
                    end: formatTimecode(part.endSeconds * 1000),
                  });
          const description = row.counterpart.description?.trim() || null;
          return (
            <li
              key={row.relationshipId}
              className="flex min-w-0 items-start gap-2 px-1 py-2"
              data-testid={`story-part-${row.relationshipId}`}
            >
              <div className="min-w-0 flex-1 space-y-0.5">
                <div className="flex min-w-0 flex-wrap items-center gap-1.5">
                  <PartKindBadge part={part} />
                  {range !== null ? (
                    <span className="shrink-0 font-mono text-micro-1 text-text-secondary">
                      {range}
                    </span>
                  ) : null}
                  <CounterpartLink
                    entityId={entityId}
                    row={row}
                    via="story-part"
                    testId={`story-part-link-${row.relationshipId}`}
                    className="min-w-0 truncate text-[12.5px] font-semibold text-text hover:underline"
                  >
                    {counterpartTitle(row, untitled)}
                  </CounterpartLink>
                </div>
                {description !== null ? (
                  <p className="line-clamp-2 text-[11.5px] text-text-secondary">{description}</p>
                ) : null}
              </div>
              <PartPlayLink part={part} />
            </li>
          );
        })}
      </ol>
      {complete ? null : (
        <p
          className="mt-2 border-t border-[var(--surface-border)] pt-1.5 text-micro-1 text-ev-micro-muted"
          data-testid={`story-parts-partial-${sectionId}`}
        >
          {t('VIEW_RENDERER.RELATIONSHIP_SHOWING', { shown: rows.length, total })}
        </p>
      )}
    </>
  );
}
