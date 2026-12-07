/**
 * The live or final status of an interview analysed from a live source.
 *
 * `interview-entity-type` 2.0.0 carries `analysisStatus` (`live` while the interview is still
 * being analysed, `final` once it settled) and `closedReason` (`complete`, or `stalled` /
 * `finalize_failed` when the hour was force-closed before its interviews could settle on their
 * own). Pure and free of i18n so the card projection can import it.
 *
 * Read from three places, in this order, because three wire shapes carry it:
 *
 * - a schema-keyed sub-document the governed metadata route writes (`{schemaId: {...}}`),
 *   which is the later write: a live interview is minted flat as `live` and closed through
 *   that route, so it wins over the flat value,
 * - the flat `metadata` a pipeline mints with (`metadata.analysisStatus`), the same two
 *   reads, in the same order, the entity indexer projects from (`index_entities/logic.py`),
 * - top-level fields, which is how an entity SEARCH hit (the index document's
 *   `analysisStatus`) and a relationship-section counterpart carry it.
 *
 * `closedReason` is read from the same document the status came from, so a stale reason from
 * another sub-document can never qualify a status it was not written with.
 *
 */

export type AnalysisStatus = 'live' | 'final';
export type AnalysisClosedReason = 'complete' | 'stalled' | 'finalize_failed';

export interface AnalysisStatusInfo {
  status: AnalysisStatus;
  /** Only ever set on a `final` status. */
  closedReason: AnalysisClosedReason | null;
}

const STATUSES: readonly string[] = ['live', 'final'];
const CLOSED_REASONS: readonly string[] = ['complete', 'stalled', 'finalize_failed'];

interface AnalysisStatusSource {
  metadata?: Record<string, unknown> | null;
  analysisStatus?: unknown;
  closedReason?: unknown;
}

function fromDocument(doc: Record<string, unknown>): AnalysisStatusInfo | null {
  const status = typeof doc.analysisStatus === 'string' ? doc.analysisStatus.trim() : '';
  if (!STATUSES.includes(status)) return null;
  const reason = typeof doc.closedReason === 'string' ? doc.closedReason.trim() : '';
  return {
    status: status as AnalysisStatus,
    closedReason:
      status === 'final' && CLOSED_REASONS.includes(reason)
        ? (reason as AnalysisClosedReason)
        : null,
  };
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/** The status, or `null` for every entity that is not an interview analysed live. */
export function readAnalysisStatus(
  source: AnalysisStatusSource | null | undefined
): AnalysisStatusInfo | null {
  if (!source) return null;
  const metadata = source.metadata;
  if (isRecord(metadata)) {
    for (const value of Object.values(metadata)) {
      if (!isRecord(value)) continue;
      const nested = fromDocument(value);
      if (nested) return nested;
    }
    const flat = fromDocument(metadata);
    if (flat) return flat;
  }
  return fromDocument({
    analysisStatus: source.analysisStatus,
    closedReason: source.closedReason,
  });
}

/**
 * Whether a final interview was force-closed: the source stopped sending
 * media, or the final analysis failed three times. Its end time is the last analysed point,
 * not the hour's end, which is why the badge says so.
 */
export function isClosedEarly(info: AnalysisStatusInfo | null | undefined): boolean {
  return (
    info?.status === 'final' &&
    (info.closedReason === 'stalled' || info.closedReason === 'finalize_failed')
  );
}

/** One part of an interview, or one ad break inside it, as `hh:mm:ss.sss` offsets. */
export interface InterviewSpan {
  startTime: string;
  endTime: string;
}

/** An interview's parts with its ad breaks cut out, and the breaks. */
export interface InterviewParts {
  parts: InterviewSpan[];
  breaks: InterviewSpan[];
}

function spans(value: unknown): InterviewSpan[] {
  if (!Array.isArray(value)) return [];
  return value.flatMap((item) =>
    isRecord(item) && typeof item.startTime === 'string' && typeof item.endTime === 'string'
      ? [{ startTime: item.startTime, endTime: item.endTime }]
      : []
  );
}

/**
 * The parts and ad breaks of an interview that an ad break interrupted, or `null` for one
 * that ran without a break (and for every other entity). Read from the same documents, in
 * the same order, as {@link readAnalysisStatus}.
 */
export function readInterviewParts(
  source: AnalysisStatusSource | null | undefined
): InterviewParts | null {
  const metadata = source?.metadata;
  if (!isRecord(metadata)) return null;
  const docs = [...Object.values(metadata).filter(isRecord), metadata];
  for (const doc of docs) {
    const breaks = spans(doc.breaks);
    if (breaks.length > 0) return { parts: spans(doc.parts), breaks };
  }
  return null;
}
