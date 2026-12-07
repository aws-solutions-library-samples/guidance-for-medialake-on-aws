/**
 * Structured diff — compare 2..N versions of a JSON-ish value, field by field.
 *
 * The one diff core for structured data. Before it there were two idioms with
 * no shared middle: Monaco for text (the prompt body compare) and a hand-rolled
 * two-column table for the metadata version history, plus a permissions matrix
 * that had reinvented N-way comparison for one shape (permission strings). This
 * is the generalisation of that matrix: any JSON-ish values, any column count,
 * any baseline rule — and no React, so it is tested as a function.
 *
 * SHAPE
 * Every version is flattened to `path → leaf` (dotted paths, arrays handled as
 * below). The union of paths across all versions is the row set; each row holds
 * one cell per column, classified against that column's BASELINE:
 *
 *   - `first`     every column is compared to the leftmost one ("since oldest")
 *   - `previous`  every column is compared to the one on its left ("step by
 *                 step"). A field that changed in v2 and reverted in v4 shows
 *                 both moves here and nothing at all in `first` mode — which is
 *                 why the caller can switch.
 *
 * The leftmost column is the reference: its cells are `baseline`, never a change.
 *
 * ARRAYS
 * Arrays of primitives are compared as SETS (`−b +d`), because a reader of
 * `topics: [a,b,c] → [a,c,d]` means "b left, d arrived", not "slot 1 and slot 2
 * were both rewritten" — which is what positional comparison would say. Arrays
 * containing objects are positional (`items[2].name`), since an object has no
 * cheap identity to match on. A mixed array falls back to positional.
 *
 * WHITESPACE / CASE
 * Two strings that differ only in whitespace or letter case are `modified` with
 * `subtle: true`, so a UI can render them softer than a real edit. Both are
 * still changes — a stored value differing by a trailing space IS different —
 * they just should not shout.
 */

// ─── Public types ──────────────────────────────────────────────────────

export type DiffBaseline = 'first' | 'previous';

export type CellStatus =
  /** The column IS the baseline; nothing to compare against. */
  'baseline' | 'unchanged' | 'added' | 'removed' | 'modified';

/** How a primitive array cell changed, when set-wise comparison applies. */
export interface SetDelta {
  added: unknown[];
  removed: unknown[];
}

export interface DiffCell {
  /** The leaf value in this column, or `undefined` when the path is absent. */
  value: unknown;
  /** Whether the path exists at all in this column. */
  present: boolean;
  status: CellStatus;
  /** True when `modified` differs only by whitespace and/or letter case. */
  subtle?: boolean;
  /** Set-wise delta for primitive arrays, when `status === 'modified'`. */
  setDelta?: SetDelta;
}

export interface DiffRow {
  /** Dotted path with `[i]` for positional array elements. */
  path: string;
  cells: DiffCell[];
  /** True when any non-baseline cell is not `unchanged`. */
  changed: boolean;
  /** True when every change on the row is subtle. */
  subtleOnly: boolean;
}

export interface DiffColumn<Meta = unknown> {
  /** Stable identity (a version number, a permission set id, …). */
  id: string;
  /** Caller-supplied header data; the core never reads it. */
  meta: Meta;
}

export interface DiffMatrix<Meta = unknown> {
  columns: DiffColumn<Meta>[];
  rows: DiffRow[];
  baseline: DiffBaseline;
  /** Rows with any change — the "changed only" view. */
  changedCount: number;
}

export interface DiffVersion<Meta = unknown> {
  id: string;
  value: unknown;
  meta: Meta;
}

export interface CompareOptions {
  baseline?: DiffBaseline;
  /** Sort rows by path (default) or keep first-seen order. */
  sortPaths?: boolean;
}

// ─── Flatten ──────────────────────────────────────────────────────────

type Leaf = unknown;

/** A path → leaf map. Arrays of primitives stay whole (compared as sets). */
export type FlatValue = Map<string, Leaf>;

function isPlainObject(v: unknown): v is Record<string, unknown> {
  return typeof v === 'object' && v !== null && !Array.isArray(v);
}

function isPrimitive(v: unknown): boolean {
  return v === null || (typeof v !== 'object' && typeof v !== 'function');
}

/** True for an array whose every element is a primitive — set-wise territory. */
export function isPrimitiveArray(v: unknown): v is unknown[] {
  return Array.isArray(v) && v.every(isPrimitive);
}

/**
 * Flatten a value to dotted paths.
 *
 * Objects recurse; arrays of primitives are kept whole as a single leaf (so the
 * comparer can treat them as sets); other arrays recurse positionally. A path
 * segment that itself contains a dot is quoted so the flat path stays reversible.
 */
export function flatten(value: unknown, prefix = ''): FlatValue {
  const out: FlatValue = new Map();
  const seg = (k: string) => (k.includes('.') || k.includes('[') ? `["${k}"]` : k);
  const join = (p: string, k: string) => (p ? `${p}.${seg(k)}` : seg(k));

  const walk = (v: unknown, path: string) => {
    if (isPlainObject(v)) {
      const keys = Object.keys(v);
      if (keys.length === 0) {
        out.set(path, {});
        return;
      }
      for (const k of keys) walk(v[k], join(path, k));
      return;
    }
    if (Array.isArray(v)) {
      if (isPrimitiveArray(v)) {
        out.set(path, v);
        return;
      }
      if (v.length === 0) {
        out.set(path, []);
        return;
      }
      v.forEach((item, i) => walk(item, `${path}[${i}]`));
      return;
    }
    out.set(path, v);
  };

  if (prefix) walk(value, prefix);
  else if (isPlainObject(value) || Array.isArray(value)) walk(value, '');
  // A bare scalar has one row at the root.
  else out.set('', value);

  // `walk` on a root object emits paths without a leading dot already; a root
  // scalar produced the '' key. Normalise: drop an accidental empty key when
  // other keys exist.
  if (out.size > 1 && out.has('')) out.delete('');
  return out;
}

// ─── Equality ─────────────────────────────────────────────────────────

function canonical(v: unknown): string {
  // Stable serialisation for equality: sort object keys, keep array order.
  if (isPlainObject(v)) {
    return `{${Object.keys(v)
      .sort()
      .map((k) => `${JSON.stringify(k)}:${canonical(v[k])}`)
      .join(',')}}`;
  }
  if (Array.isArray(v)) return `[${v.map(canonical).join(',')}]`;
  return JSON.stringify(v) ?? 'undefined';
}

export function leafEquals(a: unknown, b: unknown): boolean {
  if (a === b) return true;
  return canonical(a) === canonical(b);
}

/** Whitespace- and case-insensitive equality for strings. */
function subtleEquals(a: unknown, b: unknown): boolean {
  if (typeof a !== 'string' || typeof b !== 'string') return false;
  const norm = (s: string) => s.replace(/\s+/g, ' ').trim().toLowerCase();
  return norm(a) === norm(b);
}

/** Set-wise delta of two primitive arrays. Duplicates count once. */
export function setDelta(from: unknown[], to: unknown[]): SetDelta {
  const key = (v: unknown) => canonical(v);
  const fromKeys = new Map(from.map((v) => [key(v), v]));
  const toKeys = new Map(to.map((v) => [key(v), v]));
  return {
    added: [...toKeys.entries()].filter(([k]) => !fromKeys.has(k)).map(([, v]) => v),
    removed: [...fromKeys.entries()].filter(([k]) => !toKeys.has(k)).map(([, v]) => v),
  };
}

function setEquals(a: unknown[], b: unknown[]): boolean {
  const d = setDelta(a, b);
  return d.added.length === 0 && d.removed.length === 0;
}

// ─── Compare ──────────────────────────────────────────────────────────

/** Classify one cell against its baseline leaf. */
function classify(
  present: boolean,
  value: unknown,
  basePresent: boolean,
  baseValue: unknown
): Pick<DiffCell, 'status' | 'subtle' | 'setDelta'> {
  if (!present && !basePresent) return { status: 'unchanged' };
  if (present && !basePresent) return { status: 'added' };
  if (!present && basePresent) return { status: 'removed' };

  // Both present.
  if (isPrimitiveArray(value) && isPrimitiveArray(baseValue)) {
    if (setEquals(baseValue, value)) return { status: 'unchanged' };
    return { status: 'modified', setDelta: setDelta(baseValue, value) };
  }
  if (leafEquals(value, baseValue)) return { status: 'unchanged' };
  if (subtleEquals(value, baseValue)) return { status: 'modified', subtle: true };
  return { status: 'modified' };
}

/**
 * Compare N versions.
 *
 * Column order is the order given; the caller decides what "left" means (a
 * reordered header row in the UI just re-calls this with a permuted list).
 */
export function compareVersions<Meta = unknown>(
  versions: readonly DiffVersion<Meta>[],
  options: CompareOptions = {}
): DiffMatrix<Meta> {
  const baseline: DiffBaseline = options.baseline ?? 'first';
  const sortPaths = options.sortPaths ?? true;

  const flats = versions.map((v) => flatten(v.value));
  const paths = new Set<string>();
  for (const f of flats) for (const p of f.keys()) paths.add(p);
  const orderedPaths = sortPaths ? [...paths].sort(comparePaths) : [...paths];

  const rows: DiffRow[] = orderedPaths.map((path) => {
    const cells: DiffCell[] = flats.map((flat, col) => {
      const present = flat.has(path);
      const value = flat.get(path);
      if (col === 0) return { value, present, status: 'baseline' };
      const baseCol = baseline === 'first' ? 0 : col - 1;
      const baseFlat = flats[baseCol];
      return {
        value,
        present,
        ...classify(present, value, baseFlat.has(path), baseFlat.get(path)),
      };
    });
    const changes = cells.filter((c) => c.status !== 'baseline' && c.status !== 'unchanged');
    return {
      path,
      cells,
      changed: changes.length > 0,
      subtleOnly: changes.length > 0 && changes.every((c) => c.subtle === true),
    };
  });

  return {
    columns: versions.map((v) => ({ id: v.id, meta: v.meta })),
    rows,
    baseline,
    changedCount: rows.filter((r) => r.changed).length,
  };
}

/**
 * Path sort: alphabetical with numeric segments compared as numbers, so
 * `items[2]` sorts before `items[10]` rather than after it.
 */
function comparePaths(a: string, b: string): number {
  return a.localeCompare(b, undefined, { numeric: true, sensitivity: 'base' });
}

// ─── Convenience ──────────────────────────────────────────────────────

/** Rows filtered to changes only, optionally hiding subtle-only rows. */
export function changedRows(matrix: DiffMatrix, hideSubtle = false): DiffRow[] {
  return matrix.rows.filter((r) => r.changed && !(hideSubtle && r.subtleOnly));
}

/**
 * Render a leaf for display. Primitive arrays join with `, `; objects and
 * object-arrays are pretty JSON; strings pass through; absence is ''.
 */
export function formatLeaf(value: unknown, present = true): string {
  if (!present || value === undefined) return '';
  if (value === null) return 'null';
  if (typeof value === 'string') return value;
  if (isPrimitiveArray(value)) return value.map((v) => formatLeaf(v)).join(', ');
  if (typeof value === 'object') return JSON.stringify(value, null, 2);
  return String(value);
}

/**
 * True when a leaf is long enough that a character-level text diff would tell
 * the reader more than a coloured cell — the "expand as text" threshold.
 */
export function isLongText(value: unknown, threshold = 120): boolean {
  return typeof value === 'string' && (value.length > threshold || value.includes('\n'));
}
