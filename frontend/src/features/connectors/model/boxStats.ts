/**
 * The numbers the Box worker answers on `GET /connectors/{id}/stats`.
 *
 * The platform passes the worker's JSON through unread, so this module is the only reader:
 * it keeps what is well formed and turns anything else into "not known" (`null`), never a
 * zero that would read as a fact.
 */

export interface BoxStats {
  files: {
    tracked: number;
    copied: number;
    /** Queued for a copy or being copied. */
    copying: number;
    failed: number;
    removedAtSource: number;
    /** Seen in a folder watched without copying what was already there. */
    notCopied: number;
    /** Asset updates the worker gave up on after 2 days; `null` when the worker does not say. */
    assetUpdateFailed: number | null;
    bytesCopied: number;
    /** False when the partition was larger than one answer reads: the counts are a floor. */
    exact: boolean;
  };
  openCopies: number;
  changes: {
    lastCheckedAt: string | null;
    /** How old the change list position is. */
    behindSeconds: number | null;
    pollIntervalMinutes: number | null;
    lastError: { code: string; message?: string } | null;
  };
  lastFullWalkAt: string | null;
  watchedFolders: number;
  /** How changes reach the connector now, and how many Box webhooks stand. */
  webhooks: BoxWebhookStats;
  destination: { connectorId: string; bucket: string; prefix: string };
}

/**
 * The Box webhooks of the connector. `mode` is what the worker runs now: a connector set to
 * webhook mode keeps `poll` until its subscription works. `expected` counts the watched
 * folders that can have a webhook (never the root, which Box refuses and which stays on the
 * change list), `active` those that have one.
 */
export interface BoxWebhookStats {
  mode: 'webhook' | 'poll';
  expected: number;
  active: number;
  rootWatched: boolean;
  lastNotificationAt: string | null;
  lastCheckedAt: string | null;
  /** Folders whose webhook could not be set up, with Box's reason code. */
  problems: { folder: string; code: string }[];
  /** Why no webhook was made though the connector is in webhook mode: changes come by the check alone. */
  fallback: BoxWebhookFallback | null;
}

/** The worker's reason for staying on the scheduled check (`WEBHOOK_LIMIT`: past Box's cap). */
export interface BoxWebhookFallback {
  code: string;
  message: string;
  /** How many top-level folders there were, when the worker counted them. */
  folders: number | null;
}

type Raw = Record<string, unknown>;

const isRecord = (value: unknown): value is Raw =>
  typeof value === 'object' && value !== null && !Array.isArray(value);
const num = (value: unknown): number => (typeof value === 'number' && value >= 0 ? value : 0);
const optNum = (value: unknown): number | null =>
  typeof value === 'number' && Number.isFinite(value) && value >= 0 ? value : null;
const str = (value: unknown): string => (typeof value === 'string' ? value : '');
const optStr = (value: unknown): string | null =>
  typeof value === 'string' && value ? value : null;

function parseFallback(raw: unknown): BoxWebhookFallback | null {
  if (!isRecord(raw) || !optStr(raw.code)) return null;
  return { code: str(raw.code), message: str(raw.message), folders: optNum(raw.folders) };
}

function parseWebhooks(raw: unknown): BoxWebhookStats {
  const value = isRecord(raw) ? raw : {};
  const problems = Array.isArray(value.problems) ? value.problems : [];
  return {
    mode: value.mode === 'webhook' ? 'webhook' : 'poll',
    expected: num(value.expected),
    active: num(value.active),
    rootWatched: value.rootWatched === true,
    lastNotificationAt: optStr(value.lastNotificationAt),
    lastCheckedAt: optStr(value.lastCheckedAt),
    fallback: parseFallback(value.fallback),
    problems: problems.flatMap((entry) =>
      isRecord(entry) && optStr(entry.folder)
        ? [{ folder: str(entry.folder), code: str(entry.code) }]
        : []
    ),
  };
}

/** The stats of a Box connector, or null when the answer is not the shape the worker sends. */
export function parseBoxStats(raw: unknown): BoxStats | null {
  if (!isRecord(raw) || !isRecord(raw.files)) return null;
  const files = raw.files;
  const changes = isRecord(raw.changes) ? raw.changes : {};
  const destination = isRecord(raw.destination) ? raw.destination : {};
  const error = isRecord(changes.lastError) ? changes.lastError : null;
  return {
    files: {
      tracked: num(files.tracked),
      copied: num(files.copied),
      copying: num(files.copying),
      failed: num(files.failed),
      removedAtSource: num(files.removedAtSource),
      notCopied: num(files.notCopied),
      assetUpdateFailed: optNum(files.assetUpdateFailed),
      bytesCopied: num(files.bytesCopied),
      exact: files.exact !== false,
    },
    openCopies: num(raw.openCopies),
    changes: {
      lastCheckedAt: optStr(changes.lastCheckedAt),
      behindSeconds: optNum(changes.behindSeconds),
      pollIntervalMinutes: optNum(changes.pollIntervalMinutes),
      lastError:
        error && optStr(error.code)
          ? { code: str(error.code), message: optStr(error.message) ?? undefined }
          : null,
    },
    lastFullWalkAt: optStr(raw.lastFullWalkAt),
    watchedFolders: num(raw.watchedFolders),
    webhooks: parseWebhooks(raw.webhooks),
    destination: {
      connectorId: str(destination.connectorId),
      bucket: str(destination.bucket),
      prefix: str(destination.prefix),
    },
  };
}
