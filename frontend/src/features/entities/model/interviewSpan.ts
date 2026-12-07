/**
 * Where an interview sits in its programme hour: the asset, the start and end, and, for
 * an interview an ad break interrupted, its parts and breaks. Also the
 * guest's first turn (decision U7: an interview's links open there, while the range still
 * covers the lead-in), and the same reading for a monologue and for a story's range in
 * its first hour (its parts inside).
 *
 * One reading for every surface that links to the interview's time (the entity page's
 * title, timing row and part chips, the hero player), so they cannot disagree about where
 * it starts. Pure: no React, no i18n.
 */

import {
  edgePartsToSeconds,
  edgeTimeToSeconds,
  type EdgePartSeconds,
} from '@/shared/utils/edgeTime';
import { serializeRangeParts } from '@/shared/player/searchMatchBar';
import type { Entity } from '../types';
import { readInterviewParts, type InterviewSpan as InterviewSpanText } from './analysisStatus';

/** The edge type that ties an interview to the programme it was found in. */
const INTERVIEW_EDGE_TYPE = 'contains-interview';
/** The edge types (and entity types) of the other timed ranges in an hour. */
const MONOLOGUE_EDGE_TYPE = 'contains-monologue';
const STORY_EDGE_TYPE = 'contains-story';

/** What kind of range a span is: it decides the label and whether a guest start exists. */
export type TimedSpanKind = 'interview' | 'monologue' | 'story';

export interface InterviewSpan {
  /** The programme hour the interview is in. */
  assetId: string;
  startSeconds: number;
  /** `null` when the entity does not say where the interview ends. */
  endSeconds: number | null;
  /** The parts that played, in order; the interview's one span when no break cut it. */
  parts: EdgePartSeconds[];
  /** The ad breaks inside the interview (the gaps between parts). */
  breaks: EdgePartSeconds[];
  /**
   * The guest's first turn: the first cue of the first non-anchor participant. Only an
   * interview has one, and only strictly inside the span; `null` otherwise.
   */
  guestStartSeconds: number | null;
  kind: TimedSpanKind;
}

function spanKind(entity: Pick<Entity, 'entityTypeId' | 'primaryAssetEdge'>): TimedSpanKind | null {
  const edgeType = entity.primaryAssetEdge?.relationshipType;
  if (edgeType === INTERVIEW_EDGE_TYPE) return 'interview';
  if (edgeType === MONOLOGUE_EDGE_TYPE) return 'monologue';
  if (edgeType === STORY_EDGE_TYPE) return 'story';
  if (entity.entityTypeId === 'interview') return 'interview';
  if (entity.entityTypeId === 'monologue') return 'monologue';
  if (entity.entityTypeId === 'story') return 'story';
  return null;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/** The first string `key` in the metadata or any of its namespace documents. */
function metadataString(metadata: Record<string, unknown> | undefined, key: string): string | null {
  if (!metadata) return null;
  const docs = [metadata, ...Object.values(metadata).filter(isRecord)];
  for (const doc of docs) {
    const value = doc[key];
    if (typeof value === 'string' && value.trim() !== '') return value;
  }
  return null;
}

function metadataTime(metadata: Record<string, unknown> | undefined, key: string): number | null {
  if (!metadata) return null;
  const docs = [metadata, ...Object.values(metadata).filter(isRecord)];
  for (const doc of docs) {
    const seconds = edgeTimeToSeconds(doc[key]);
    if (seconds !== null) return seconds;
  }
  return null;
}

function toSeconds(spans: InterviewSpanText[]): EdgePartSeconds[] {
  return spans.flatMap((span) => {
    const startSeconds = edgeTimeToSeconds(span.startTime);
    const endSeconds = edgeTimeToSeconds(span.endTime);
    return startSeconds !== null && endSeconds !== null && endSeconds > startSeconds
      ? [{ startSeconds, endSeconds }]
      : [];
  });
}

/**
 * The interview's (or monologue's, or story's) span, or `null` for an entity that is none
 * of those with a known start in a known asset.
 *
 * A story's span is its range in its primary hour (the `contains-story` edge: first part
 * start to last part end in that hour) with the story's parts there as the parts; a story
 * has no metadata start of its own in hour time, so without the edge it has no span.
 */
export function interviewSpanOf(
  entity: Pick<Entity, 'entityTypeId' | 'metadata' | 'primaryAssetId' | 'primaryAssetEdge'>
): InterviewSpan | null {
  const kind = spanKind(entity);
  if (kind === null) return null;
  const edge = entity.primaryAssetEdge;
  const metadata = isRecord(entity.metadata) ? entity.metadata : undefined;
  const assetId =
    (kind === 'story' ? null : metadataString(metadata, 'hourAssetId')) ??
    entity.primaryAssetId ??
    null;
  if (!assetId) return null;

  const edgeStart = edgeTimeToSeconds(edge?.startTime);
  const startSeconds = edgeStart ?? (kind === 'story' ? null : metadataTime(metadata, 'startTime'));
  if (startSeconds === null) return null;
  const rawEnd =
    edgeStart !== null ? edgeTimeToSeconds(edge?.endTime) : metadataTime(metadata, 'endTime');
  const endSeconds = rawEnd !== null && rawEnd > startSeconds ? rawEnd : null;
  const whole = endSeconds !== null ? [{ startSeconds, endSeconds }] : [];

  if (kind !== 'interview') {
    // A story's parts come from its edge; a monologue is one span.
    const edgeParts =
      kind === 'story' && endSeconds !== null ? edgePartsToSeconds(edge?.parts) : null;
    return {
      assetId,
      startSeconds,
      endSeconds,
      parts: edgeParts ?? whole,
      breaks: [],
      guestStartSeconds: null,
      kind,
    };
  }

  const joined = readInterviewParts(entity);
  const parts = joined ? toSeconds(joined.parts) : [];
  const edgeParts =
    parts.length === 0 && endSeconds !== null ? edgePartsToSeconds(edge?.parts) : null;
  // The edge's guest start first (it is the containment's own), then the entity's.
  const guestRaw =
    edgeTimeToSeconds(edge?.guestStartTime) ?? metadataTime(metadata, 'guestStartTime');
  const guestStartSeconds =
    guestRaw !== null && guestRaw > startSeconds && (endSeconds === null || guestRaw < endSeconds)
      ? guestRaw
      : null;
  return {
    assetId,
    startSeconds,
    endSeconds,
    parts: parts.length > 0 ? parts : (edgeParts ?? whole),
    breaks: joined ? toSeconds(joined.breaks) : [],
    guestStartSeconds,
    kind,
  };
}

/** The asset route's search that opens `[start, end]` with `parts` marked. */
export function interviewLinkSearch(
  startSeconds: number,
  endSeconds: number | null,
  parts: readonly EdgePartSeconds[]
): { t: number; te?: number; parts?: string } {
  const serialized = endSeconds === null ? undefined : serializeRangeParts(parts);
  return {
    t: startSeconds,
    ...(endSeconds === null ? {} : { te: endSeconds }),
    ...(serialized === undefined ? {} : { parts: serialized }),
  };
}

/** The asset route's search for a span: where to open, the range, its parts, the guest. */
export interface SpanLinkSearch {
  t: number;
  ts?: number;
  te?: number;
  parts?: string;
  gj?: number;
}

/**
 * The asset route's search that opens `span` at the guest's first turn (`'guest'`, when it
 * has one) or at its start (`'start'`), with the whole range marked from its start.
 *
 * `t` is where the player opens; `ts` (the range start) is written only when `t` is later;
 * `gj` (the "guest joins" mark) whenever the span has a guest start, so both links mark it.
 */
export function spanLinkSearch(
  span: Pick<InterviewSpan, 'startSeconds' | 'endSeconds' | 'parts' | 'guestStartSeconds'>,
  from: 'guest' | 'start'
): SpanLinkSearch {
  const base = interviewLinkSearch(span.startSeconds, span.endSeconds, span.parts);
  const guest = span.guestStartSeconds;
  if (guest === null) return base;
  const t = from === 'guest' ? guest : span.startSeconds;
  return {
    ...base,
    t,
    ...(t !== span.startSeconds ? { ts: span.startSeconds } : {}),
    gj: guest,
  };
}
