/**
 * logLine — turn one raw log line into something a reader can scan.
 *
 * Service logs are written one JSON object per line: a level, a location, the
 * sentence, a timestamp, then identity fields that are the same on every line of
 * an invocation, then whatever the call site attached. Printed raw, each row is
 * a long blob in which the sentence — the only part anyone reads first — sits in
 * the middle, behind text that repeats down the whole page.
 *
 * `parseLogLine` sorts a line into four kinds so a viewer can rank the parts
 * instead of concatenating them:
 *
 *   structured — a JSON object with a message: level, sentence, extra fields.
 *   platform   — a Lambda runtime line (START / END / REPORT / INIT_START …).
 *   metrics    — an embedded-metrics (EMF) object: a datapoint, not a log line.
 *   text       — anything else, shown exactly as written.
 *
 * Pure and framework-free: the parsing is the part worth testing, and a line is
 * untrusted input, so nothing here throws.
 */

export type LogLineKind = 'structured' | 'platform' | 'metrics' | 'text';

export type LogLevel = 'error' | 'warning' | 'info' | 'debug' | 'unknown';

/** Levels a viewer offers as filters, most severe first. */
export const LOG_LEVELS: readonly LogLevel[] = ['error', 'warning', 'info', 'debug'];

/**
 * Fields that identify the invocation rather than describe the event. They carry
 * the same value on every line of a step, so a row hides them by default.
 */
export const IDENTITY_FIELDS: readonly string[] = [
  'service',
  'logger',
  'correlation_id',
  'node_run_id',
  'pipeline_id',
  'execution_id',
  'tenant_id',
  'node_id',
  'instance_id',
  'step_name',
  'cold_start',
  'function_name',
  'function_memory_size',
  'function_arn',
  'function_request_id',
  'xray_trace_id',
  'sampling_rate',
];

/** Fields the row renders itself, so they are not repeated among the extras. */
const CORE_FIELDS = new Set([
  'level',
  'message',
  'timestamp',
  'location',
  'exception',
  'exception_name',
  'stack_trace',
  'stack_info',
]);

const IDENTITY_SET = new Set(IDENTITY_FIELDS);

export interface ParsedLogLine {
  kind: LogLineKind;
  level: LogLevel;
  /** The sentence to show on the row. For `text` and `platform` it is the line. */
  message: string;
  /** `function:line` the record was written from, when the line carries it. */
  location?: string;
  /** What the call site attached — everything that is not core or identity. */
  fields: Record<string, unknown>;
  /** Invocation identity, kept apart because it repeats on every line. */
  identity: Record<string, unknown>;
  /** The exception class name, when the record carried one. */
  exceptionName?: string;
  /** The traceback, one entry per line, when the record carried one. */
  stack?: string[];
  /** Lambda runtime event (`START`, `END`, `REPORT`, …) for a platform line. */
  platformEvent?: string;
  /** `Duration`, `Max Memory Used`, … from a `REPORT` line. */
  platformMetrics?: Array<{ name: string; value: string }>;
  /** The line exactly as it was written. */
  raw: string;
}

const LEVEL_ALIASES: Record<string, LogLevel> = {
  critical: 'error',
  fatal: 'error',
  error: 'error',
  err: 'error',
  exception: 'error',
  warning: 'warning',
  warn: 'warning',
  info: 'info',
  notice: 'info',
  debug: 'debug',
  trace: 'debug',
};

/** Normalise a level as written (`WARNING`, `warn`, `CRITICAL`) to a filterable one. */
export function normalizeLogLevel(value: unknown): LogLevel {
  if (typeof value !== 'string') return 'unknown';
  return LEVEL_ALIASES[value.trim().toLowerCase()] ?? 'unknown';
}

/** Lambda runtime lines: the event word, then tab- or space-separated detail. */
const PLATFORM_RE = /^(START|END|REPORT|INIT_START|INIT_REPORT|EXTENSION|TELEMETRY)\b/;

/** `Duration: 12.34 ms` pairs on a REPORT line (tab-separated by the runtime). */
function parseReportMetrics(line: string): Array<{ name: string; value: string }> {
  const metrics: Array<{ name: string; value: string }> = [];
  for (const part of line.split('\t')) {
    const cut = part.indexOf(':');
    if (cut < 0) continue;
    const name = part.slice(0, cut).trim();
    const value = part.slice(cut + 1).trim();
    // The first part is `REPORT RequestId: <id>` — identity, not a measurement.
    if (!name || !value || name.startsWith('REPORT')) continue;
    metrics.push({ name, value });
  }
  return metrics;
}

function stackLines(value: unknown): string[] | undefined {
  if (typeof value === 'string') {
    const lines = value.split('\n').filter((line) => line.length > 0);
    return lines.length > 0 ? lines : undefined;
  }
  if (Array.isArray(value)) {
    const lines = value.map((line) => String(line));
    return lines.length > 0 ? lines : undefined;
  }
  return undefined;
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function textLine(raw: string): ParsedLogLine {
  return {
    kind: 'text',
    level: 'unknown',
    message: raw.trimEnd(),
    fields: {},
    identity: {},
    raw,
  };
}

/**
 * Where each top-level `{…}` in `text` ends, scanning brace depth outside JSON
 * strings. Returns the slices, or `null` when the text is not a run of objects
 * separated only by whitespace (so it is not split at all).
 */
function topLevelObjects(text: string): string[] | null {
  const pieces: string[] = [];
  let depth = 0;
  let start = -1;
  let inString = false;
  let escaped = false;
  for (let i = 0; i < text.length; i += 1) {
    const c = text[i];
    if (inString) {
      if (escaped) escaped = false;
      else if (c === '\\') escaped = true;
      else if (c === '"') inString = false;
      continue;
    }
    if (depth === 0) {
      // Between records only whitespace may appear.
      if (c === '{') {
        start = i;
        depth = 1;
      } else if (!/\s/.test(c)) {
        return null;
      }
      continue;
    }
    if (c === '"') inString = true;
    else if (c === '{') depth += 1;
    else if (c === '}') {
      depth -= 1;
      if (depth === 0) pieces.push(text.slice(start, i + 1));
    }
  }
  return depth === 0 ? pieces : null;
}

/**
 * Split one log EVENT into the records it holds.
 *
 * A log store event is not always one record. A handler that writes two records
 * in one call (a warning, then the error that follows it) can reach the store as
 * one event holding both, glued together with no separator (`…}{…`) or one per
 * line. Parsed whole, that is not JSON, and the reader got one long raw row (seen
 * on a deployed stack: a 2,704-character event, two records, nothing between).
 *
 * Splits only when the event is NOTHING BUT JSON objects with whitespace between
 * them, and every piece parses as an object. A plain-text traceback, a mixed line,
 * or a single pretty-printed object stays one row. Never throws.
 */
export function splitLogEvent(message: string): string[] {
  const text = message ?? '';
  if (!text.trimStart().startsWith('{')) return [text];
  const pieces = topLevelObjects(text);
  if (!pieces || pieces.length < 2) return [text];
  for (const piece of pieces) {
    try {
      if (!isPlainObject(JSON.parse(piece))) return [text];
    } catch {
      return [text];
    }
  }
  return pieces;
}

/** Parse one raw log line. Never throws; an unrecognised line comes back as `text`. */
export function parseLogLine(rawLine: string): ParsedLogLine {
  const raw = rawLine ?? '';
  const trimmed = raw.trim();

  const platform = PLATFORM_RE.exec(trimmed);
  if (platform) {
    const event = platform[1];
    return {
      kind: 'platform',
      level: 'unknown',
      message: trimmed,
      fields: {},
      identity: {},
      platformEvent: event,
      platformMetrics: event === 'REPORT' ? parseReportMetrics(trimmed) : undefined,
      raw,
    };
  }

  if (!trimmed.startsWith('{')) return textLine(raw);

  let parsed: unknown;
  try {
    parsed = JSON.parse(trimmed);
  } catch {
    return textLine(raw);
  }
  if (!isPlainObject(parsed)) return textLine(raw);

  // Embedded metrics format: a datapoint the platform extracts, not a sentence.
  if ('_aws' in parsed) {
    const fields = { ...parsed };
    delete fields._aws;
    return { kind: 'metrics', level: 'unknown', message: '', fields, identity: {}, raw };
  }

  // Lambda's own JSON log format wraps runtime events as `platform.*` records.
  if (typeof parsed.type === 'string' && parsed.type.startsWith('platform.')) {
    return {
      kind: 'platform',
      level: 'unknown',
      message: parsed.type,
      fields: isPlainObject(parsed.record) ? parsed.record : {},
      identity: {},
      platformEvent: parsed.type.slice('platform.'.length).toUpperCase(),
      raw,
    };
  }

  const fields: Record<string, unknown> = {};
  const identity: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(parsed)) {
    if (CORE_FIELDS.has(key)) continue;
    if (IDENTITY_SET.has(key)) identity[key] = value;
    else fields[key] = value;
  }

  // A structured `stack_trace` object (Powertools) stays among the fields: it is
  // already structure, and flattening it would lose its frames.
  if (parsed.stack_trace !== undefined) fields.stack_trace = parsed.stack_trace;

  const message = parsed.message;
  return {
    kind: 'structured',
    level: normalizeLogLevel(parsed.level),
    // A non-string message (a logged dict) is still the sentence of the row.
    message:
      typeof message === 'string' ? message : message === undefined ? '' : JSON.stringify(message),
    location: typeof parsed.location === 'string' ? parsed.location : undefined,
    fields,
    identity,
    exceptionName: typeof parsed.exception_name === 'string' ? parsed.exception_name : undefined,
    stack: stackLines(parsed.exception) ?? stackLines(parsed.stack_info),
    raw,
  };
}

/** Count parsed lines per level, for filter chips that say how many they hold. */
export function countLogLevels(lines: readonly ParsedLogLine[]): Record<LogLevel, number> {
  const counts: Record<LogLevel, number> = { error: 0, warning: 0, info: 0, debug: 0, unknown: 0 };
  for (const line of lines) counts[line.level] += 1;
  return counts;
}

/** Which clock a log time is written in. */
export type LogTimeZone = 'local' | 'utc';

const pad = (value: number, width = 2) => String(value).padStart(width, '0');

/**
 * A log line's time as `HH:MM:SS.mmm`, in the reader's zone or in UTC.
 *
 * Time only, because the lines of one step share a date and the date is in the
 * step's header; the full instant is available from {@link formatLogInstant}.
 * A missing or unreadable timestamp is a dash, never an invented time.
 */
export function formatLogTime(timestamp: number | null | undefined, zone: LogTimeZone): string {
  if (timestamp == null) return '—';
  const date = new Date(timestamp);
  if (Number.isNaN(date.getTime())) return '—';
  if (zone === 'utc') return date.toISOString().slice(11, 23);
  const clock = [date.getHours(), date.getMinutes(), date.getSeconds()].map((n) => pad(n));
  return `${clock.join(':')}.${pad(date.getMilliseconds(), 3)}`;
}

/** The full instant of a log line, ISO-8601 in UTC, or `null` when it has none. */
export function formatLogInstant(timestamp: number | null | undefined): string | null {
  if (timestamp == null) return null;
  const date = new Date(timestamp);
  return Number.isNaN(date.getTime()) ? null : date.toISOString();
}
