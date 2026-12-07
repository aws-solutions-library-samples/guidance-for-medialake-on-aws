/**
 * stepInspectorModel — pure logic behind the step inspector and its renderers.
 *
 * Kept out of the components so the decisions that actually matter (which tabs a
 * step gets, how a payload is stringified, how a size reads) can be tested
 * without mounting anything.
 */

import { maskSecrets } from './NodeIoInspector';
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

export type InspectorTab =
  | { id: 'logs'; kind: 'logs' }
  | { id: 'upstream'; kind: 'upstream' }
  | { id: string; kind: 'document'; document: StepDocument };

/** Stable tab id for a document — role plus index, so N artifacts coexist. */
export function documentTabId(document: StepDocument, index: number): string {
  return `doc:${document.role}:${index}`;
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
 */
export function buildTabs({
  documents,
  upstreamCount,
  canReadLogs,
}: {
  documents: StepDocument[];
  upstreamCount: number;
  canReadLogs: boolean;
}): InspectorTab[] {
  const tabs: InspectorTab[] = documents.map((document, index) => ({
    id: documentTabId(document, index),
    kind: 'document' as const,
    document,
  }));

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
  return tabs[0]?.id;
}

// Document formatting

/** Human-readable size. Bytes stay bytes — "0.0 KB" hides a real empty file. */
export function formatBytes(bytes: number | null | undefined): string | null {
  if (bytes == null || bytes < 0) return null;
  if (bytes < 1024) return `${bytes} B`;
  const units = ['KB', 'MB', 'GB', 'TB'];
  let value = bytes / 1024;
  let unit = 0;
  while (value >= 1024 && unit < units.length - 1) {
    value /= 1024;
    unit += 1;
  }
  return `${value.toFixed(value < 10 ? 1 : 0)} ${units[unit]}`;
}

/**
 * Pretty-print an inline structured payload.
 *
 * Secret-looking keys are masked even though the backend already writes secrets
 * as `secret://NAME` references — a node that puts a credential somewhere the
 * middleware did not resolve must still never reach the DOM.
 */
export function formatStructured(value: unknown): string {
  try {
    return JSON.stringify(maskSecrets(value), null, 2);
  } catch {
    // Circular or otherwise unserializable. `String(value)` would print
    // "[object Object]", which reads like the node's real output — so say what
    // actually happened instead.
    return '<unrenderable payload>';
  }
}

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
