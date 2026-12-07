/**
 * The pure model behind a story page's two relationship renderers:
 *
 * - `parts` — the story's incoming `part-of-story` rows in time order, each with the
 *   span the "Play" link opens (at the guest's first turn for an interview);
 * - `proposals` — the `possibly-same-story` rows in both directions, one per counterpart.
 *
 * Read off the EDGE metadata the pipeline writes (`startAt`, `hourAssetId`, `startTime`,
 * `endTime`, `parts`, `guestStartTime`, `partKind` on a part; `reason`, `score`,
 * `proposedAt` on a proposal), never off the counterpart: where a part sits in the story
 * belongs to the link. No React, no i18n.
 */

import {
  edgeGuestSeconds,
  edgePartsToSeconds,
  edgeTimeToSeconds,
  type EdgePartSeconds,
} from '@/shared/utils/edgeTime';
import type { RelationshipSectionRow } from '../../api';

/** What a story part is. */
export type StoryPartKind = 'interview' | 'monologue';

/** One part of a story, ready to render. */
export interface StoryPart {
  row: RelationshipSectionRow;
  kind: StoryPartKind | null;
  /** The hour the part is in; `null` when the edge does not say (no Play link). */
  hourAssetId: string | null;
  /** The part's absolute start (ISO), the primary sort key. */
  startAt: string | null;
  startSeconds: number | null;
  endSeconds: number | null;
  /** The part's own parts (an interview an ad break cut), else its one span. */
  parts: EdgePartSeconds[];
  /** The guest's first turn, strictly inside the part; `null` otherwise. */
  guestStartSeconds: number | null;
}

function stringField(metadata: Record<string, unknown> | undefined, key: string): string | null {
  const value = metadata?.[key];
  return typeof value === 'string' && value.trim() !== '' ? value.trim() : null;
}

function partKindOf(row: RelationshipSectionRow): StoryPartKind | null {
  const raw = stringField(row.metadata, 'partKind') ?? row.counterpart.entityTypeId ?? null;
  return raw === 'interview' || raw === 'monologue' ? raw : null;
}

/** One row as a {@link StoryPart}. */
export function storyPartOf(row: RelationshipSectionRow): StoryPart {
  const metadata = row.metadata ?? {};
  const startSeconds = edgeTimeToSeconds(metadata.startTime);
  const rawEnd = edgeTimeToSeconds(metadata.endTime);
  const endSeconds =
    startSeconds !== null && rawEnd !== null && rawEnd > startSeconds ? rawEnd : null;
  const whole = startSeconds !== null && endSeconds !== null ? [{ startSeconds, endSeconds }] : [];
  return {
    row,
    kind: partKindOf(row),
    hourAssetId: stringField(metadata, 'hourAssetId') ?? row.counterpart.thumbnailAssetId ?? null,
    startAt: stringField(metadata, 'startAt'),
    startSeconds,
    endSeconds,
    parts: (endSeconds === null ? null : edgePartsToSeconds(metadata.parts)) ?? whole,
    guestStartSeconds: edgeGuestSeconds(metadata, startSeconds, endSeconds),
  };
}

/**
 * The rows as parts in story order: by `startAt`, then `hourAssetId`, then `startTime`;
 * rows without `startAt` last (in the same secondary order). Stable for equal keys.
 */
export function storyParts(rows: readonly RelationshipSectionRow[]): StoryPart[] {
  const parts = rows.map(storyPartOf);
  const text = (a: string | null, b: string | null): number => {
    if (a === b) return 0;
    if (a === null) return 1;
    if (b === null) return -1;
    return a < b ? -1 : 1;
  };
  return parts
    .map((part, index) => ({ part, index }))
    .sort((a, b) => {
      const byStartAt = text(a.part.startAt, b.part.startAt);
      if (byStartAt !== 0) return byStartAt;
      const byHour = text(a.part.hourAssetId, b.part.hourAssetId);
      if (byHour !== 0) return byHour;
      const sa = a.part.startSeconds ?? Number.POSITIVE_INFINITY;
      const sb = b.part.startSeconds ?? Number.POSITIVE_INFINITY;
      if (sa !== sb) return sa - sb;
      return a.index - b.index;
    })
    .map(({ part }) => part);
}

// Proposals

/** The proposal reasons the pipeline writes, as their translation suffixes. */
export type ProposalReason =
  'ASSIGNMENT_DISAGREEMENT' | 'POSSIBLE_CONTINUATION' | 'CROSS_SOURCE' | 'RESUMED_AFTER_IDLE';

const REASONS: Readonly<Record<string, ProposalReason>> = {
  assignment_disagreement: 'ASSIGNMENT_DISAGREEMENT',
  possible_continuation: 'POSSIBLE_CONTINUATION',
  cross_source: 'CROSS_SOURCE',
  resumed_after_idle: 'RESUMED_AFTER_IDLE',
};

/** The row's reason, or `null` for an absent or unknown one (nothing is shown). */
export function proposalReason(row: RelationshipSectionRow): ProposalReason | null {
  const raw = stringField(row.metadata, 'reason');
  return raw ? (REASONS[raw.toLowerCase()] ?? null) : null;
}

/**
 * The row's similarity as a whole percentage, or `null` without a usable score. A score
 * in `[0, 1]` is a fraction; one in `(1, 100]` is already a percentage.
 */
export function proposalScorePercent(row: RelationshipSectionRow): number | null {
  const raw = row.metadata?.score;
  const score = typeof raw === 'string' && raw.trim() !== '' ? Number(raw) : raw;
  if (typeof score !== 'number' || !Number.isFinite(score) || score < 0) return null;
  if (score <= 1) return Math.round(score * 100);
  return score <= 100 ? Math.round(score) : null;
}

function rowTime(row: RelationshipSectionRow): string {
  return stringField(row.metadata, 'proposedAt') ?? row.createdAt ?? '';
}

/**
 * One row per counterpart, the newest kept (`proposedAt`, else `createdAt`). A reverse
 * pair written in a race is two rows about the same two stories (decision S12); the
 * reader sees one. The input order of the kept rows is preserved.
 */
export function dedupeProposals(rows: readonly RelationshipSectionRow[]): RelationshipSectionRow[] {
  const newest = new Map<string, RelationshipSectionRow>();
  const order: string[] = [];
  for (const row of rows) {
    const key = row.counterpart.entityId || row.relationshipId;
    const kept = newest.get(key);
    if (!kept) {
      newest.set(key, row);
      order.push(key);
    } else if (rowTime(row) > rowTime(kept)) {
      newest.set(key, row);
    }
  }
  return order.map((key) => newest.get(key) as RelationshipSectionRow);
}

/**
 * The entity a proposal row is deleted from: the edge's SOURCE. `DELETE
 * /entities/{id}/relationships/{relationshipId}` is source-side, so an incoming row is
 * deleted from its counterpart.
 */
export function proposalSourceEntityId(row: RelationshipSectionRow, pageEntityId: string): string {
  return row.direction === 'incoming' ? row.counterpart.entityId : pageEntityId;
}
