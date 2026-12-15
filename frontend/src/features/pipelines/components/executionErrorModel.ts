/**
 * executionErrorModel — turn a Step Functions failure `cause` into something a
 * human can read at a glance.
 *
 * Both the execution-level and the step-level error fields carry the SFN `cause`
 * verbatim, and for a Lambda task failure that cause is the *JSON-serialized
 * Lambda error payload* — one long line in which the only sentence anybody wants
 * ("no list at sourcePath='analysis'") is wedged between an error type, a request
 * id and a stack trace whose newlines arrive escaped as `\n`. Rendering that
 * string as-is is what made the panel a blob.
 *
 * Two problems, two transforms:
 *
 *   1. **Extraction** — pull out the fields that answer distinct questions
 *      (what went wrong / which class / which invocation / where in the code) so
 *      the component can rank them instead of concatenating them.
 *   2. **Normalization** — a cause routinely nests another JSON-encoded cause
 *      (`States.TaskFailed` wrapping the node's real error), and stack frames
 *      arrive as strings with embedded newlines. Pretty-printing the payload
 *      without first decoding those leaves escaped JSON inside the JSON, which
 *      is no more readable than the original blob. So embedded JSON strings are
 *      parsed into real structure and multi-line strings become arrays of lines.
 *
 * Framework-free on purpose: the parsing is the part worth testing, and it should
 * be testable without mounting an editor.
 */

import { maskSecrets } from '@/shared/components/structured';

/**
 * How deep to follow a cause-inside-a-cause, and how deep to decode embedded
 * JSON. A ceiling rather than unbounded recursion: the payload is untrusted
 * input, and a deeply self-similar one must not be able to stall a render.
 */
const MAX_DEPTH = 6;

/** Keys that carry a nested, JSON-encoded cause. SFN uses both spellings. */
const NESTED_CAUSE_KEYS = ['cause', 'Cause'] as const;

/** Keys that carry a stack trace. `stackTrace` is Python, `trace` is Node.js. */
const STACK_KEYS = ['stackTrace', 'trace', 'stack'] as const;

/** Keys that carry the human sentence. */
const MESSAGE_KEYS = ['errorMessage', 'ErrorMessage', 'message', 'Message'] as const;

/** Keys that carry the error class name. */
const TYPE_KEYS = ['errorType', 'ErrorType', 'error', 'Error'] as const;

/** Keys that carry the Lambda invocation id — the handle for a log search. */
const REQUEST_ID_KEYS = ['requestId', 'RequestId', 'request_id'] as const;

/** One row of a node's entity-operation outcome table (`EntityBatchFailed.table`). */
export interface OutcomeRow {
  ref: string;
  operation: string;
  entity: string;
  status: string;
  code: string;
  cause: string;
}

/** Keys under which a failure may carry its structured context. */
const CONTEXT_KEYS = ['context', 'errorContext', 'error_context', 'details'] as const;

const OUTCOME_FIELDS = ['ref', 'operation', 'entity', 'status', 'code', 'cause'] as const;

function cellText(value: unknown): string {
  if (typeof value === 'string') return value;
  if (typeof value === 'number' || typeof value === 'boolean') return String(value);
  return '';
}

/**
 * The outcome table of a failure: a list of `{ref, operation, entity, status, code, cause}`
 * under `table`, at the top of a payload or inside its error context. Rows that are not
 * objects are dropped and missing cells read as empty; anything else is not a table.
 */
function outcomeTableOf(source: Record<string, unknown>): OutcomeRow[] | undefined {
  const holders = [
    source,
    ...CONTEXT_KEYS.map((key) => {
      const raw = source[key];
      if (typeof raw === 'string') return parseJsonContainer(raw);
      return raw;
    }).filter(isRecord),
  ];
  for (const holder of holders) {
    const table = holder.table;
    if (!Array.isArray(table)) continue;
    const rows = table
      .filter(isRecord)
      .map(
        (row) =>
          Object.fromEntries(
            OUTCOME_FIELDS.map((field) => [field, cellText(row[field])])
          ) as unknown as OutcomeRow
      );
    if (rows.length > 0) return rows;
  }
  return undefined;
}

export interface ParsedExecutionError {
  /**
   * The human sentence, when the payload carried one. Undefined for a cause
   * that is neither structured nor a sentence, in which case the caller falls
   * back to {@link raw}.
   */
  message?: string;
  /**
   * The innermost error class name. Preferred over the outer one on purpose: an
   * outer `States.TaskFailed` names the *mechanism*, while the nested
   * `NodePermanentError` names the actual failure.
   */
  errorType?: string;
  /** Lambda request id, when present. */
  requestId?: string;
  /** Stack trace, one source line per entry, embedded newlines already split. */
  stackFrames: string[];
  /**
   * The whole payload, normalized and pretty-printed for a JSON viewer.
   * Undefined when the cause was not structured — there is nothing to format,
   * and offering an empty JSON view would imply there was.
   */
  payload?: string;
  /** Per-operation outcomes, when the failing node reported them. Innermost link wins. */
  outcomeTable?: OutcomeRow[];
  /** The original string, unmodified. */
  raw: string;
}

// Parsing

/**
 * Parse `text` when it is a JSON object or array, else null.
 *
 * The prefix check is not an optimization — it is the whole point. Without it,
 * `JSON.parse` happily accepts a bare number or a quoted word, so a cause of
 * `"42"` or a message that happens to be `"null"` would be "decoded" into a
 * value the caller then renders instead of the text the user wrote.
 */
function parseJsonContainer(text: string): unknown {
  const trimmed = text.trim();
  if (!trimmed.startsWith('{') && !trimmed.startsWith('[')) return null;
  try {
    const parsed: unknown = JSON.parse(trimmed);
    return parsed !== null && typeof parsed === 'object' ? parsed : null;
  } catch {
    return null;
  }
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return value !== null && typeof value === 'object' && !Array.isArray(value);
}

/** First key present as a non-empty string, searching `keys` in order. */
function pickString(source: Record<string, unknown>, keys: readonly string[]): string | undefined {
  for (const key of keys) {
    const value = source[key];
    if (typeof value === 'string' && value.trim() !== '') return value;
  }
  return undefined;
}

/**
 * The chain of payloads from outermost to innermost, following nested causes.
 *
 * A `States.TaskFailed` cause wraps the Lambda payload, which for a sub-pipeline
 * step may itself wrap the child run's cause. The innermost link is the one that
 * actually says what broke, which is why the chain is kept rather than flattened.
 */
function causeChain(root: Record<string, unknown>): Record<string, unknown>[] {
  const chain = [root];
  let current = root;
  while (chain.length < MAX_DEPTH) {
    const nested = pickString(current, NESTED_CAUSE_KEYS);
    if (nested === undefined) break;
    const parsed = parseJsonContainer(nested);
    if (!isRecord(parsed)) break;
    chain.push(parsed);
    current = parsed;
  }
  return chain;
}

/**
 * Search the chain innermost-first for a field.
 *
 * Innermost-first because every field here describes the failure, and the
 * innermost payload is the closest to it. The outer links are transport.
 */
function fromChain(chain: Record<string, unknown>[], keys: readonly string[]): string | undefined {
  for (let i = chain.length - 1; i >= 0; i -= 1) {
    const found = pickString(chain[i], keys);
    if (found !== undefined) return found;
  }
  return undefined;
}

function outcomeTableFromChain(chain: Record<string, unknown>[]): OutcomeRow[] | undefined {
  for (let i = chain.length - 1; i >= 0; i -= 1) {
    const found = outcomeTableOf(chain[i]);
    if (found) return found;
  }
  return undefined;
}

/** Split a possibly multi-line string into trimmed, non-empty lines. */
function toLines(text: string): string[] {
  return text
    .split('\n')
    .map((line) => line.trimEnd())
    .filter((line) => line.trim() !== '');
}

/**
 * Normalize a stack trace into one entry per source line.
 *
 * Python's `stackTrace` is an array whose entries each hold *two* lines (the
 * `File "…", line N` header and the offending source) joined by a `\n`, so the
 * array length is not the frame count and rendering the entries verbatim inside
 * JSON shows the escapes. Node.js supplies `trace` as already-split lines. Both
 * flatten to the same shape here.
 */
function normalizeStack(value: unknown): string[] {
  if (typeof value === 'string') return toLines(value);
  if (Array.isArray(value)) {
    return value.flatMap((entry) => (typeof entry === 'string' ? toLines(entry) : []));
  }
  return [];
}

/** The stack from the innermost link that has one. */
function stackFromChain(chain: Record<string, unknown>[]): string[] {
  for (let i = chain.length - 1; i >= 0; i -= 1) {
    for (const key of STACK_KEYS) {
      const frames = normalizeStack(chain[i][key]);
      if (frames.length > 0) return frames;
    }
  }
  return [];
}

// Normalization

/**
 * Decode JSON-in-strings and split multi-line strings, recursively.
 *
 * This is what makes the pretty-printed payload actually readable: without it a
 * nested cause prints as one escaped `"{\"errorMessage\":…}"` line and every
 * stack entry prints with literal `\n` sequences — the same blob, indented.
 *
 * A multi-line string becomes an array of lines only when it really has more
 * than one; a single line with a trailing newline stays a string rather than
 * becoming a one-element array that reads like a list of one thing.
 */
export function normalizeErrorPayload(value: unknown, depth = 0): unknown {
  if (depth >= MAX_DEPTH) return value;

  if (typeof value === 'string') {
    const nested = parseJsonContainer(value);
    if (nested !== null) return normalizeErrorPayload(nested, depth + 1);
    const lines = toLines(value);
    return lines.length > 1 ? lines : value;
  }

  if (Array.isArray(value)) {
    // Flatten the multi-line-string case only: a Python `stackTrace` entry holds
    // two lines, and nesting each expansion would turn a flat trace into a
    // ragged tree. A string that decoded into a real JSON array keeps its
    // nesting, because there the structure is the payload's own.
    return value.flatMap((entry) => {
      if (typeof entry === 'string' && parseJsonContainer(entry) === null) {
        const lines = toLines(entry);
        return lines.length > 1 ? lines : [entry];
      }
      return [normalizeErrorPayload(entry, depth + 1)];
    });
  }

  if (isRecord(value)) {
    return Object.fromEntries(
      Object.entries(value).map(([key, entry]) => [key, normalizeErrorPayload(entry, depth + 1)])
    );
  }

  return value;
}

// Entry point

/**
 * Parse an SFN failure cause into its readable parts.
 *
 * Never throws and never returns nothing: a cause that is plain prose (a `Fail`
 * state's cause, or the completion router's `Child failed: …` marker) comes back
 * as `{ message, raw }` with no payload and no frames, which is exactly how it
 * should render.
 */
export function parseExecutionError(raw: string): ParsedExecutionError {
  const root = parseJsonContainer(raw);

  if (!isRecord(root)) {
    const trimmed = raw.trim();
    return {
      message: trimmed === '' ? undefined : trimmed,
      stackFrames: [],
      raw,
    };
  }

  const chain = causeChain(root);
  const nestedCause = pickString(chain[chain.length - 1], NESTED_CAUSE_KEYS);

  return {
    // A cause whose innermost link has no message but *does* carry an
    // undecodable nested cause string is common for `States.*` failures; that
    // string is the closest thing to a sentence available, so prefer it over
    // dumping the whole payload into the headline.
    message: fromChain(chain, MESSAGE_KEYS) ?? nestedCause?.trim(),
    errorType: fromChain(chain, TYPE_KEYS),
    requestId: fromChain(chain, REQUEST_ID_KEYS),
    stackFrames: stackFromChain(chain),
    outcomeTable: outcomeTableFromChain(chain),
    // Masked for the same reason the step-output formatter masks: the backend
    // resolves secrets to `secret://NAME` references, but a node that manages to
    // put a live credential into its own error text must not have it rendered.
    // Normalize FIRST — masking before the nested cause is decoded would leave a
    // secret key inside that still-encoded string unmasked.
    payload: safeStringify(maskSecrets(normalizeErrorPayload(root))),
    raw,
  };
}

/** Pretty-print, or undefined when the value cannot be serialized at all. */
function safeStringify(value: unknown): string | undefined {
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return undefined;
  }
}
