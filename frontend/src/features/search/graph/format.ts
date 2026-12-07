import type { GraphSearchResult, GraphSegment } from './types';

/** `m:ss` (or `h:mm:ss`) for a millisecond offset. */
export function formatTimecode(ms: number | null | undefined): string {
  if (ms == null || !Number.isFinite(ms) || ms < 0) return '';
  const total = Math.floor(ms / 1000);
  const h = Math.floor(total / 3600);
  const m = Math.floor((total % 3600) / 60);
  const s = total % 60;
  const ss = String(s).padStart(2, '0');
  return h > 0 ? `${h}:${String(m).padStart(2, '0')}:${ss}` : `${m}:${ss}`;
}

/** The asset page's `?t=`/`?te=` deep link for a moment, in seconds. */
export function momentSearch(
  startMs: number | null | undefined,
  endMs: number | null | undefined
): { t?: number; te?: number } {
  if (startMs == null || startMs < 0) return {};
  const t = startMs / 1000;
  return endMs != null && endMs > startMs ? { t, te: endMs / 1000 } : { t };
}

function isResult(value: unknown): value is GraphSearchResult {
  return (
    typeof value === 'object' &&
    value !== null &&
    typeof (value as { status?: unknown }).status === 'string' &&
    Array.isArray((value as { explain?: unknown }).explain)
  );
}

/**
 * Read a graph search result out of whatever a tool call returned: the result itself,
 * the API envelope (`{data: …}`), its JSON text, or an MCP content block holding that text.
 * `null` when it is none of these, so the caller falls back to the plain tool card.
 */
export function graphResultFrom(value: unknown, depth = 0): GraphSearchResult | null {
  if (depth > 4 || value == null) return null;
  if (typeof value === 'string') {
    try {
      return graphResultFrom(JSON.parse(value), depth + 1);
    } catch {
      return null;
    }
  }
  if (isResult(value)) return value;
  if (typeof value !== 'object') return null;
  const record = value as Record<string, unknown>;
  if ('data' in record) return graphResultFrom(record.data, depth + 1);
  if (Array.isArray(record.content)) {
    for (const block of record.content) {
      const text = (block as { text?: unknown } | null)?.text;
      const found = graphResultFrom(text, depth + 1);
      if (found) return found;
    }
  }
  return null;
}

/** One moment: the most precise segment of an overlapping run, and how many it stands for. */
export interface Moment {
  segment: GraphSegment;
  overlapping: number;
  /** Indexes into the result's `segments` that this moment stands for. */
  indexes: number[];
}

/**
 * Collapse segments that describe the same stretch of one asset (an interview, its story,
 * its chapter, a turn inside it) into one moment, so the list reads as places in time
 * rather than as every lane that covers them. Two segments are the same moment when they
 * share at least half of the longer one, so a short turn inside an interview stays its own
 * moment. The shortest segment of a run represents it.
 */
export function momentsOf(segments: readonly GraphSegment[]): Moment[] {
  const moments: { members: GraphSegment[]; indexes: number[]; start: number; end: number }[] = [];
  const timed = (x: GraphSegment) => x.startMs != null && x.endMs != null && x.endMs >= x.startMs;
  segments.forEach((segment, index) => {
    if (!timed(segment)) {
      moments.push({ members: [segment], indexes: [index], start: -1, end: -1 });
      return;
    }
    const start = segment.startMs as number;
    const end = segment.endMs as number;
    const run = moments.find((m) => {
      const first = m.members[0];
      if (m.start < 0 || first.assetId !== segment.assetId) return false;
      const overlap = Math.min(end, m.end) - Math.max(start, m.start);
      const longer = Math.max(end - start, m.end - m.start);
      return overlap >= 0 && overlap >= longer / 2;
    });
    if (run) {
      run.members.push(segment);
      run.indexes.push(index);
    } else {
      moments.push({ members: [segment], indexes: [index], start, end });
    }
  });
  return moments.map((m) => ({
    segment: m.members.reduce((best, x) =>
      timed(x) &&
      timed(best) &&
      (x.endMs as number) - (x.startMs as number) <
        (best.endMs as number) - (best.startMs as number)
        ? x
        : best
    ),
    overlapping: m.members.length - 1,
    indexes: m.indexes,
  }));
}

/** A name shortened for a one-line row; the full name goes in a title. */
export function shortName(name: string, max = 48): string {
  return name.length > max ? `${name.slice(0, max - 1).trimEnd()}…` : name;
}
