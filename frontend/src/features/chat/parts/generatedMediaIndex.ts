/**
 * Which `media.generated` part shows each generated output.
 *
 * The runtime emits a part every time a generation tool or `get_model_job`
 * answers, so one output can arrive several times across a chat. The thread
 * shows each `jobId + storageKey` once, at its first part's place, with its
 * latest `jobStatus`. A part without `storageKey` stands for its job until a
 * keyed part for that job arrives.
 *
 * The thread computes the index once from its messages and hands it down
 * through {@link GeneratedMediaIndexContext}; a part rendered outside a thread
 * (no provider) shows as it is.
 */
import { createContext } from 'react';
import { ML_PART_EVENT_NAME } from './mlPartEvent';

export const GENERATED_MEDIA_PART = 'media.generated';

export interface GeneratedMediaEntry {
  id: string;
  jobId: string;
  jobStatus: string;
  storageKey?: string;
}

export interface GeneratedMediaIndex {
  /** Part id of the first part for each `jobId\u0000storageKey`. */
  firstKeyed: Map<string, string>;
  /** Part id of the first keyless part for each job. */
  firstKeyless: Map<string, string>;
  /** Jobs that have at least one keyed part. */
  keyedJobs: Set<string>;
  /** Latest status per output key, and per job (for the keyless part). */
  latestByKey: Map<string, string>;
  latestByJob: Map<string, string>;
}

export interface GeneratedMediaView {
  show: boolean;
  jobStatus: string;
}

const outputKey = (jobId: string, storageKey: string) => `${jobId}\u0000${storageKey}`;

export function indexGeneratedMedia(entries: readonly GeneratedMediaEntry[]): GeneratedMediaIndex {
  const index: GeneratedMediaIndex = {
    firstKeyed: new Map(),
    firstKeyless: new Map(),
    keyedJobs: new Set(),
    latestByKey: new Map(),
    latestByJob: new Map(),
  };
  for (const entry of entries) {
    index.latestByJob.set(entry.jobId, entry.jobStatus);
    if (entry.storageKey) {
      const key = outputKey(entry.jobId, entry.storageKey);
      if (!index.firstKeyed.has(key)) index.firstKeyed.set(key, entry.id);
      index.latestByKey.set(key, entry.jobStatus);
      index.keyedJobs.add(entry.jobId);
    } else if (!index.firstKeyless.has(entry.jobId)) {
      index.firstKeyless.set(entry.jobId, entry.id);
    }
  }
  return index;
}

/** Whether this part shows, and the status it shows with. */
export function viewOf(
  index: GeneratedMediaIndex | null,
  entry: GeneratedMediaEntry
): GeneratedMediaView {
  if (!index) return { show: true, jobStatus: entry.jobStatus };
  if (entry.storageKey) {
    const key = outputKey(entry.jobId, entry.storageKey);
    const first = index.firstKeyed.get(key);
    return {
      show: first === undefined || first === entry.id,
      jobStatus: index.latestByKey.get(key) ?? entry.jobStatus,
    };
  }
  const first = index.firstKeyless.get(entry.jobId);
  return {
    show: !index.keyedJobs.has(entry.jobId) && (first === undefined || first === entry.id),
    jobStatus: index.latestByJob.get(entry.jobId) ?? entry.jobStatus,
  };
}

/** The entry a part's payload names, or null when it is not a usable media.generated part. */
export function entryOf(part: unknown): GeneratedMediaEntry | null {
  if (!part || typeof part !== 'object') return null;
  const p = part as { id?: unknown; type?: unknown; payload?: unknown };
  if (p.type !== GENERATED_MEDIA_PART || !p.payload || typeof p.payload !== 'object') return null;
  const payload = p.payload as Record<string, unknown>;
  if (typeof payload.jobId !== 'string' || !payload.jobId) return null;
  return {
    id: typeof p.id === 'string' ? p.id : '',
    jobId: payload.jobId,
    jobStatus: typeof payload.jobStatus === 'string' ? payload.jobStatus : '',
    ...(typeof payload.storageKey === 'string' && payload.storageKey
      ? { storageKey: payload.storageKey }
      : {}),
  };
}

const FIELD = '\u0001';
const ROW = '\u0002';

/**
 * A stable string of every media.generated part in the thread, in order.
 *
 * A `useAuiState` selector must return an equal value for an equal state, so
 * the thread selects this string and builds the index from it.
 */
export function generatedMediaSignature(
  messages: readonly { content?: unknown }[] | undefined
): string {
  const rows: string[] = [];
  for (const message of messages ?? []) {
    if (!Array.isArray(message?.content)) continue;
    for (const item of message.content as unknown[]) {
      const dataPart = item as { type?: unknown; name?: unknown; data?: unknown };
      if (dataPart?.type !== 'data' || dataPart.name !== ML_PART_EVENT_NAME) continue;
      const entry = entryOf(dataPart.data);
      if (!entry) continue;
      rows.push([entry.id, entry.jobId, entry.jobStatus, entry.storageKey ?? ''].join(FIELD));
    }
  }
  return rows.join(ROW);
}

export function parseSignature(signature: string): GeneratedMediaEntry[] {
  if (!signature) return [];
  return signature.split(ROW).map((row) => {
    const [id, jobId, jobStatus, storageKey] = row.split(FIELD);
    return { id, jobId, jobStatus, ...(storageKey ? { storageKey } : {}) };
  });
}

export const GeneratedMediaIndexContext = createContext<GeneratedMediaIndex | null>(null);
