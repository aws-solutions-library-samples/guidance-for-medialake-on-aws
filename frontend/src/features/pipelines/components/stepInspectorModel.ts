/**
 * stepInspectorModel — pure logic behind the step inspector and its renderers.
 *
 * Kept out of the components so the decisions that actually matter (which tabs a
 * step gets, how a payload is stringified, how a size reads) can be tested
 * without mounting anything.
 */

import { formatBytes, formatStructured } from '@/shared/components/structured';
import type { StepDocument } from '../api/executions';
import type { MediaKind } from '../types';

// Tabs

/** i18n key per known document role. Unknown roles fall back to their label. */
const ROLE_KEY: Record<string, string> = {
  input: 'INPUT',
  output: 'OUTPUT',
  config: 'CONFIG',
  calls: 'CALLS',
  error: 'ERROR',
  metadata: 'METADATA',
  step_manifest: 'STEP_MANIFEST',
  artifact: 'ARTIFACT',
};

/** One file of the Files tab, with the id a deep link names it by. */
export interface InspectorFile {
  /** `doc:artifact:<index>` — the same id the file had when it was its own tab. */
  id: string;
  document: StepDocument;
}

export type InspectorTab =
  | { id: 'overview'; kind: 'overview' }
  | { id: 'logs'; kind: 'logs' }
  | { id: 'upstream'; kind: 'upstream' }
  | { id: 'files'; kind: 'files'; files: InspectorFile[] }
  | { id: string; kind: 'document'; document: StepDocument };

/** The role of a document a step can produce any number of. */
const FILE_ROLE = 'artifact';

/** The one tab every produced file lives under. */
export const FILES_TAB_ID = 'files';

/** The host's summary of the step, when it supplies one. */
export const OVERVIEW_TAB_ID = 'overview';

/** Stable tab id for a document — role plus index, so N artifacts coexist. */
export function documentTabId(document: StepDocument, index: number): string {
  return `doc:${document.role}:${index}`;
}

/** True when a tab id names one produced file rather than a tab of its own. */
export function isFileId(id: string | undefined): boolean {
  return id !== undefined && id.startsWith(`doc:${FILE_ROLE}:`);
}

/** A file's display name: its label, else the last segment of where it is stored. */
export function fileName(document: StepDocument): string {
  if (document.label) return document.label;
  const segment = document.uri.split(/[?#]/)[0].split('/').pop();
  return segment || document.uri;
}

/**
 * The i18n key for a document tab's label, or `null` when the role is unknown —
 * in which case the caller shows the server's own label rather than rendering a
 * raw i18n key at the user.
 */
export function documentLabelKey(role: string): string | null {
  const key = ROLE_KEY[role];
  return key ? `PIPELINES.EXECUTIONS.DETAIL.DOCUMENT_ROLES.${key}` : null;
}

/**
 * Build the tab list from what the step actually has.
 *
 * Documents come first because they answer "what did this step do"; logs answer
 * "why", which is the follow-up question. The logs tab is omitted entirely
 * without `pipelines:read_logs` — showing a tab that always 403s teaches an
 * operator to distrust the UI.
 *
 * Every produced file (`artifact`) goes under ONE Files tab. The singular roles
 * (output, config, calls, …) appear at most once per step, so a tab each is
 * fine; a step can produce dozens of files — a proxy, a carrier, every extracted
 * frame — and a tab each wrapped the strip over several rows and pushed Logs
 * behind all of them. Ids keep the document's position in the server's list, so
 * a link made before this change (`doc:output:0`, `doc:artifact:5`) still lands.
 */
export function buildTabs({
  documents,
  upstreamCount,
  canReadLogs,
  hasOverview = false,
}: {
  documents: StepDocument[];
  upstreamCount: number;
  canReadLogs: boolean;
  /**
   * The host supplied a summary of the step (when it ran, which attempt) to sit
   * in the same strip as its evidence. It goes first: it is what the step IS,
   * before what it produced.
   */
  hasOverview?: boolean;
}): InspectorTab[] {
  const tabs: InspectorTab[] = [];
  if (hasOverview) tabs.push({ id: OVERVIEW_TAB_ID, kind: 'overview' });
  const files: InspectorFile[] = [];
  documents.forEach((document, index) => {
    const id = documentTabId(document, index);
    if (document.role === FILE_ROLE) files.push({ id, document });
    else tabs.push({ id, kind: 'document', document });
  });

  if (files.length > 0) {
    tabs.push({ id: FILES_TAB_ID, kind: 'files', files });
  }

  if (canReadLogs) {
    tabs.push({ id: 'logs', kind: 'logs' });
  }

  if (upstreamCount > 0) {
    tabs.push({ id: 'upstream', kind: 'upstream' });
  }

  return tabs;
}

/**
 * Resolve which tab to show: the deep-linked one when this step actually has it,
 * otherwise the first real tab. A deep link naming an absent tab must land on
 * something rather than rendering an empty panel.
 */
export function resolveActiveTab(
  tabs: InspectorTab[],
  requested: string | undefined
): string | undefined {
  if (requested && tabs.some((tab) => tab.id === requested)) return requested;
  // A link to one file opens the Files tab; which file is `resolveActiveFile`.
  if (isFileId(requested) && tabs.some((tab) => tab.id === FILES_TAB_ID)) return FILES_TAB_ID;
  // Opens on the step's evidence, not on the summary: the overview is a tab to
  // go to, and the first thing a reader wants is what the step produced.
  return (tabs.find((tab) => tab.kind !== 'overview') ?? tabs[0])?.id;
}

/**
 * Which file the Files tab shows: the one a link named when this step has it,
 * otherwise the first. Never nothing — an empty preview under a list of files
 * reads as "these files are broken".
 */
export function resolveActiveFile(
  files: InspectorFile[],
  requested: string | undefined
): InspectorFile | undefined {
  return files.find((file) => file.id === requested) ?? files[0];
}

// Document formatting

// `formatBytes` and `formatStructured` live in the shared structured module; they are
// re-exported so the inspector's renderers and tests keep one import site.
export { formatBytes, formatStructured };

/**
 * Extension → media kind. Mirrors the extension-fallback half of the backend
 * classifier (`pipelines/domain/media_kinds.py`); the content-type half is not
 * reproducible client-side because a presigned URL carries no type until it is
 * fetched.
 */
const EXTENSION_KIND: Record<string, MediaKind> = {
  jpg: 'image',
  jpeg: 'image',
  png: 'image',
  gif: 'image',
  webp: 'image',
  bmp: 'image',
  tif: 'image',
  tiff: 'image',
  svg: 'image',
  avif: 'image',
  heic: 'image',
  mp4: 'video',
  mov: 'video',
  m4v: 'video',
  webm: 'video',
  mkv: 'video',
  avi: 'video',
  mpg: 'video',
  mpeg: 'video',
  mxf: 'video',
  mp3: 'audio',
  wav: 'audio',
  flac: 'audio',
  aac: 'audio',
  m4a: 'audio',
  ogg: 'audio',
  oga: 'audio',
  aiff: 'audio',
  aif: 'audio',
  json: 'structured',
  txt: 'text',
  log: 'text',
  csv: 'text',
  md: 'text',
};

/**
 * Best-effort media kind for a URL whose type is otherwise unknown.
 *
 * Returns `'other'` when the extension says nothing, which the viewer turns into
 * an "open in a new tab" handoff. Guessing a specific kind instead would put a
 * still image into a video element — an empty player that reads as a broken
 * asset rather than as an unknown type.
 */
export function mediaKindFromUrl(url: string | null | undefined): MediaKind {
  if (!url) return 'other';
  // Strip the query string first: a presigned URL's signature parameters
  // routinely contain dots and would otherwise be read as the extension.
  const path = url.split(/[?#]/)[0];
  const filename = path.split('/').pop() ?? '';
  const dot = filename.lastIndexOf('.');
  if (dot < 0) return 'other';
  return EXTENSION_KIND[filename.slice(dot + 1).toLowerCase()] ?? 'other';
}

/**
 * Format a USD amount with enough precision to stay useful at pipeline scale.
 *
 * A single step usually costs a fraction of a cent, so the conventional
 * two-decimal currency format would render most of a per-step breakdown as a
 * column of "$0.00" — technically rounded, practically useless. Small amounts
 * therefore get more decimals rather than being rounded into apparent nothing.
 */
export function formatUsd(amount: number): string {
  if (amount === 0) return '$0.00';
  if (amount < 0.01) return `$${amount.toFixed(6)}`;
  if (amount < 1) return `$${amount.toFixed(4)}`;
  return `$${amount.toFixed(2)}`;
}

/** Render a CloudWatch epoch-ms timestamp, or a placeholder when absent. */
export function formatLogTimestamp(timestamp: number | null): string {
  if (timestamp == null) return '—';
  const date = new Date(timestamp);
  if (Number.isNaN(date.getTime())) return '—';
  return date.toISOString().slice(11, 23); // HH:MM:SS.mmm
}
