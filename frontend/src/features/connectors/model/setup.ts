/**
 * A connector that waits for its customer-side setup, and the panels that follow it.
 *
 * `awaiting_setup` is a status the system sets when provisioning ends for a type that
 * declares `setup`. The customer deploys their side from the setup view, types back the
 * settings the view names as outputs and presses Check connection; a pass makes the
 * connector `active`. After that, a connector with a landing bucket shows the count panel
 * until its first copy has started.
 *
 * Nothing here knows a connector type: the panels follow the status and the fields the
 * API serves (`landingBucket`, `sourceStorage`, `firstCopyStartedAt`, the setup view).
 */
import type { Connector, ConnectorSetupView, SetupCheckRow, SyncHistoryEntry } from '../types';

/** Codes the setup routes and the status rules refuse with (HTTP 409 unless noted). */
export const SETUP_ERROR_CODES = {
  unavailable: 'SETUP_UNAVAILABLE',
  notSupported: 'SETUP_NOT_SUPPORTED',
  provisioning: 'CONNECTOR_PROVISIONING',
  awaitingSetup: 'CONNECTOR_AWAITING_SETUP',
  /** HTTP 502: the connector's worker failed to answer the check. */
  workerError: 'SETUP_CHECK_WORKER_ERROR',
  /** HTTP 502: the worker's answer was not in the expected shape. */
  answerInvalid: 'SETUP_CHECK_ANSWER_INVALID',
  /** A new setup key was made less than a minute ago. */
  secretBusy: 'SETUP_SECRET_BUSY',
} as const;

/** Message keys (`settings` namespace) for a refused setup read or check. */
const REFUSAL_KEYS: Readonly<Record<string, string>> = {
  [SETUP_ERROR_CODES.unavailable]: 'CONNECTORS.SETUP.ERRORS.UNAVAILABLE',
  [SETUP_ERROR_CODES.notSupported]: 'CONNECTORS.SETUP.ERRORS.NOT_SUPPORTED',
  [SETUP_ERROR_CODES.provisioning]: 'CONNECTORS.SETUP.ERRORS.PROVISIONING',
  [SETUP_ERROR_CODES.awaitingSetup]: 'CONNECTORS.SETUP.ERRORS.AWAITING_SETUP',
  [SETUP_ERROR_CODES.workerError]: 'CONNECTORS.SETUP.ERRORS.WORKER',
  [SETUP_ERROR_CODES.answerInvalid]: 'CONNECTORS.SETUP.ERRORS.WORKER',
  [SETUP_ERROR_CODES.secretBusy]: 'CONNECTORS.SETUP.ERRORS.SECRET_BUSY',
};

/** The error's code, when it carries one (an `ApiError` does). */
function codeOf(error: unknown): string | undefined {
  if (typeof error !== 'object' || error === null) return undefined;
  const code = (error as { code?: unknown }).code;
  return typeof code === 'string' ? code : undefined;
}

function statusOf(error: unknown): number | undefined {
  if (typeof error !== 'object' || error === null) return undefined;
  const status = (error as { status?: unknown; statusCode?: unknown }).status;
  if (typeof status === 'number') return status;
  const statusCode = (error as { statusCode?: unknown }).statusCode;
  return typeof statusCode === 'number' ? statusCode : undefined;
}

/**
 * The message key for a failed setup read or check: the code's own wording, the generic
 * "bad gateway" wording for any other 502, and `fallbackKey` for anything else.
 */
export function setupRefusalKey(error: unknown, fallbackKey: string): string {
  const code = codeOf(error);
  if (code && REFUSAL_KEYS[code]) return REFUSAL_KEYS[code];
  if (statusOf(error) === 502) return 'CONNECTORS.SETUP.ERRORS.WORKER';
  return fallbackKey;
}

/**
 * The server's own words for a `SETUP_UNAVAILABLE` refusal (what is missing, for example
 * an address the deployment does not provide yet), shown beside the translated line.
 * `undefined` for any other error, or one with no message of its own.
 */
export function setupUnavailableDetail(error: unknown): string | undefined {
  if (codeOf(error) !== SETUP_ERROR_CODES.unavailable) return undefined;
  const message = (error as { message?: unknown }).message;
  if (typeof message !== 'string') return undefined;
  const text = message.trim();
  return text && !/^HTTP \d+ error$/.test(text) ? text : undefined;
}

// Setup secrets: a new key, shown once

/**
 * The message key for a refused "Make a new key": its own wording when a key was made less
 * than a minute ago, a key-specific wording when the worker could not make one, and the
 * setup refusals' wording for the rest.
 */
export function setupSecretRefusalKey(error: unknown): string {
  const code = codeOf(error);
  if (code === SETUP_ERROR_CODES.secretBusy) return 'CONNECTORS.SETUP.ERRORS.SECRET_BUSY';
  if (
    code === SETUP_ERROR_CODES.workerError ||
    code === SETUP_ERROR_CODES.answerInvalid ||
    (statusOf(error) === 502 && !(code && REFUSAL_KEYS[code]))
  ) {
    return 'CONNECTORS.SETUP.SECRET.WORKER';
  }
  return setupRefusalKey(error, 'CONNECTORS.SETUP.SECRET.FAILED');
}

/**
 * The body of a made key, read strictly. `null` when it is not `{name, value,
 * previousValidUntil?}` for the asked name: a text value, and a time that parses or none.
 * The answer itself is never put in an error or a log by the caller.
 */
export function parseSetupSecretAnswer(
  body: unknown,
  askedName: string
): { name: string; value: string; previousValidUntil: string | null } | null {
  if (typeof body !== 'object' || body === null || Array.isArray(body)) return null;
  const { name, value, previousValidUntil } = body as Record<string, unknown>;
  if (name !== askedName) return null;
  if (typeof value !== 'string' || value.length === 0) return null;
  if (previousValidUntil === undefined || previousValidUntil === null) {
    return { name, value, previousValidUntil: null };
  }
  if (typeof previousValidUntil !== 'string' || Number.isNaN(Date.parse(previousValidUntil))) {
    return null;
  }
  return { name, value, previousValidUntil };
}

/** The status a `setup` type ends provisioning in (`AWAITING_SETUP_STATUS` on the server). */
export const AWAITING_SETUP_STATUS = 'awaiting_setup' as const;

/** The connector waits for the customer to set up their side. */
export function isAwaitingSetup(connector: Pick<Connector, 'status'> | null | undefined): boolean {
  return connector?.status === AWAITING_SETUP_STATUS;
}

/** The connector's type declares a customer-side setup, so its page can show the setup details. */
export function hasSetup(
  connector: Pick<Partial<Connector>, 'declaration'> | null | undefined
): boolean {
  return !!connector?.declaration?.setup;
}

/**
 * Pause, resume and sync are refused with 409 while a connector is being created or waits
 * for its setup. Edit and delete still work.
 */
export function blocksLifecycleActions(
  connector: Pick<Connector, 'status'> | null | undefined
): boolean {
  return connector?.status === 'provisioning' || isAwaitingSetup(connector);
}

/** Whether a check row is a failure that keeps the connector waiting. */
export function failedChecks(checks: readonly SetupCheckRow[]): SetupCheckRow[] {
  return checks.filter((c) => c.status === 'fail');
}

/** The setup view's template as one of the two forms it can take. */
export type SetupTemplate =
  | { kind: 'git'; repo: string; path: string; ref: string }
  | { kind: 'download' }
  | { kind: 'none' };

/**
 * The view's template. A `file` template shows a download only when the view says one
 * exists (`download: true`); a `git` template needs all three of repo, path and ref.
 */
export function setupTemplate(view: Pick<ConnectorSetupView, 'kind' | 'template'>): SetupTemplate {
  const { template } = view;
  if (view.kind === 'git' && template.repo && template.path && template.ref) {
    return { kind: 'git', repo: template.repo, path: template.path, ref: template.ref };
  }
  if (view.kind === 'file' && template.download === true) return { kind: 'download' };
  return { kind: 'none' };
}

/** The name a downloaded template is saved under when the answer names none. */
export const SETUP_TEMPLATE_FALLBACK_FILENAME = 'medialake-setup.json';

/** A file name safe to save under: no folder part, no control characters, not `.` or `..`. */
function safeFilename(raw: string): string | null {
  // eslint-disable-next-line no-control-regex
  const name = (raw.split(/[/\\]/).pop() ?? '').replace(/[\u0000-\u001f\u007f]/g, '').trim();
  if (!name || name === '.' || name === '..') return null;
  return name;
}

/**
 * The file name a `Content-Disposition` header gives (`attachment; filename="x.json"`, or
 * the RFC 6266 `filename*=UTF-8''x.json`, which wins when both are present). Any folder part
 * is dropped. The fallback is used when the header is absent or names nothing usable.
 */
export function attachmentFilename(header: string | null | undefined): string {
  if (header) {
    const extended = /filename\*\s*=\s*([^']*)'[^']*'([^;]+)/i.exec(header);
    if (extended) {
      try {
        const name = safeFilename(decodeURIComponent(extended[2].trim()));
        if (name) return name;
      } catch {
        // A malformed escape: fall through to the plain parameter.
      }
    }
    const plain = /filename\s*=\s*(?:"((?:[^"\\]|\\.)*)"|([^;\s]+))/i.exec(header);
    const value = plain ? (plain[1]?.replace(/\\(.)/g, '$1') ?? plain[2]) : undefined;
    const name = value ? safeFilename(value) : null;
    if (name) return name;
  }
  return SETUP_TEMPLATE_FALLBACK_FILENAME;
}

/** Whether a text is one JSON document (an object or an array). */
export function isJsonDocument(text: string): boolean {
  try {
    const value: unknown = JSON.parse(text);
    return typeof value === 'object' && value !== null;
  } catch {
    return false;
  }
}

/** The setup values to copy, in order: the packed value alone when the type declares one. */
export function setupValueRows(
  view: Pick<ConnectorSetupView, 'values' | 'pack'>
): Array<{ name: string; value: string; packed: boolean }> {
  if (view.pack) return [{ name: view.pack.name, value: view.pack.value, packed: true }];
  return view.values.map((v) => ({ ...v, packed: false }));
}

// Count and first copy

/**
 * The count panel shows on an active connector that has a landing bucket and whose first
 * copy has not started. A `count` sync never starts the first copy.
 */
export function showsCountPanel(
  connector: Pick<Connector, 'status' | 'landingBucket' | 'firstCopyStartedAt'> | null | undefined
): boolean {
  if (!connector) return false;
  const live = connector.status === 'active' || connector.status === 'syncing';
  return live && !!connector.landingBucket && !connector.firstCopyStartedAt;
}

/** The newest sync of a mode (history is newest first; the API's order is trusted only after sorting). */
export function latestSyncOfMode(
  history: readonly SyncHistoryEntry[] | undefined,
  mode: 'count' | 'copy'
): SyncHistoryEntry | undefined {
  return [...(history ?? [])]
    .filter((h) => h.mode === mode)
    .sort((a, b) => Date.parse(b.startedAt) - Date.parse(a.startedAt))[0];
}

export interface CountTotals {
  /** `null` when the sync did not report it. */
  objects: number | null;
  /** `null` when the sync did not report it. */
  bytes: number | null;
}

function numberOrNull(value: unknown): number | null {
  return typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : null;
}

/**
 * What a finished count reports: objects listed and their total size. A sync history
 * entry's `stats` carry them as `totalObjectsScanned` and `totalBytesScanned`, each absent
 * when the worker reported none. `objectsTotal` is not read: it is the number of objects a
 * copy will process, always present and 0 for a count, so it would make an empty count look
 * like a finished one.
 */
export function countTotals(entry: Pick<SyncHistoryEntry, 'stats'> | undefined): CountTotals {
  const stats = entry?.stats ?? {};
  return {
    objects: numberOrNull(stats.totalObjectsScanned),
    bytes: numberOrNull(stats.totalBytesScanned),
  };
}

/** A count that ended and can be trusted: completed, with an object total. */
export function isUsableCount(entry: SyncHistoryEntry | undefined): boolean {
  return entry?.status === 'completed' && countTotals(entry).objects !== null;
}
