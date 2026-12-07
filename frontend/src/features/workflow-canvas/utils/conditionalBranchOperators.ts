/**
 * Conditional-branch TS operator table (CB-8).
 *
 * This module is the **TypeScript conformance mirror** of the Python
 * `_apply_operator` function in
 * `extensions/nodes/conditional-branch/1.0.0/src/handler.py`.
 *
 * The single source of truth for expected behaviour is the fixtures file at
 * `extensions/nodes/conditional-branch/1.0.0/operator-conformance.json`,
 * which is asserted by both:
 *   - the Python test  `tests/test_operator_conformance.py`
 *   - the TS test      `__tests__/conditionalBranchConformance.test.ts`
 *
 * ## Semantic mapping from Python → TypeScript
 *
 * ### Coercion (`value_type`)
 * - `"number"` → `parseFloat(value)` — mirrors `float(value)` in Python.
 * - `"boolean"` → string literals `"true"` / `"false"` (case-insensitive)
 *   map to `true` / `false`; booleans pass through; any other value uses
 *   JavaScript's `Boolean(value)` (mirrors `bool(value)` for non-string
 *   non-bool Python values).
 * - `"string"` → `String(value)` — mirrors `str(value)`.
 * - `null` / `undefined` → identity (no coercion).
 *
 * ### Error policy
 * All exceptions thrown inside `applyOperator` are caught by the caller;
 * the operator is treated as *no match* (never throws). `_applyOperatorUnsafe`
 * implements the raw logic and is allowed to throw so callers can wrap.
 *
 * ### Regex ReDoS guard
 * If `String(fieldValue).length > 10_000` the regex branch short-circuits to
 * `false` — identical to the Python `> _REGEX_MAX_INPUT_LEN` check.  An
 * invalid regex pattern also returns `false` (caught exception).
 *
 * ### `re.search` semantics
 * Python uses `re.search` (partial match), not `re.fullmatch`. TypeScript
 * uses `RegExp.test(string)` which is also a partial match — conformant.
 */

// Types

/** The 13 valid conditional-branch operators. */
export type BranchOperator =
  | 'eq'
  | 'ne'
  | 'gt'
  | 'gte'
  | 'lt'
  | 'lte'
  | 'exists'
  | 'notExists'
  | 'contains'
  | 'startsWith'
  | 'endsWith'
  | 'in'
  | 'regex';

/** The three supported coercion types (plus null = no coercion). */
export type ValueType = 'string' | 'number' | 'boolean' | null | undefined;

// eslint-disable-next-line @typescript-eslint/no-explicit-any
type AnyValue = any;

/** A single branch rule configuration. */
export interface BranchRule {
  id: string;
  label?: string;
  field: string;
  operator: string;
  value?: AnyValue;
  value_type?: ValueType;
}

/** Result of evaluating all branches against a payload. */
export interface EvaluateBranchesResult {
  /** `"branch_<id>"` for first match, `"default"` if none matched. */
  matched: string;
}

// ReDoS guard constant (must match Python's _REGEX_MAX_INPUT_LEN = 10_000)

const REGEX_MAX_INPUT_LEN = 10_000;

// Type coercion — mirrors Python _coerce()

/**
 * Coerce `value` to the type indicated by `valueType`.
 *
 * Throws `TypeError` / `RangeError` if conversion fails — callers catch and
 * treat as no-match (same semantics as Python raising ValueError/TypeError).
 */
function coerce(value: AnyValue, valueType: ValueType): AnyValue {
  if (valueType === 'number') {
    const n = parseFloat(String(value));
    if (isNaN(n)) throw new TypeError(`Cannot coerce ${String(value)} to number`);
    return n;
  }
  if (valueType === 'boolean') {
    if (typeof value === 'boolean') return value;
    if (typeof value === 'string') {
      const s = value.trim().toLowerCase();
      if (s === 'true') return true;
      if (s === 'false') return false;
      // Any other string — fall through to Boolean() to mirror Python's
      // bool(value) for non-string/non-bool inputs.  But the Python code
      // only reaches bool(value) for non-str, non-bool types; for strings
      // it raises ValueError on anything other than "true"/"false".
      throw new TypeError(`Cannot coerce string ${JSON.stringify(value)} to boolean`);
    }
    // Non-string, non-boolean: JavaScript Boolean() mirrors Python's bool().
    return Boolean(value);
  }
  if (valueType === 'string') {
    return String(value);
  }
  // No coercion.
  return value;
}

// Dot-path resolver — mirrors Python _resolve_path()

/**
 * Walk dot-separated `path` on `data`.  Returns `null` (= Python `None`) if
 * any segment is missing or if an intermediate value is not an object.
 *
 * Exported for use by the simulator.
 */
export function resolvePath(data: Record<string, AnyValue>, path: string): AnyValue {
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  let current: any = data;
  for (const segment of path.split('.')) {
    if (
      current !== null &&
      typeof current === 'object' &&
      !Array.isArray(current) &&
      segment in current
    ) {
      current = current[segment];
    } else if (Array.isArray(current)) {
      // Numeric segment indexes into the array (e.g. `video.0.format`);
      // negative indices count from the end. Mirrors Python `_resolve_path`.
      const idx = Number(segment);
      if (!Number.isInteger(idx) || idx < -current.length || idx >= current.length) {
        return null;
      }
      current = current[idx < 0 ? current.length + idx : idx];
    } else {
      return null;
    }
  }
  return current;
}

// Raw operator implementation (allowed to throw — callers wrap)

function _applyOperatorUnsafe(
  fieldValue: AnyValue,
  operator: string,
  ruleValue: AnyValue,
  valueType: ValueType
): boolean {
  if (operator === 'exists') return fieldValue !== null && fieldValue !== undefined;
  if (operator === 'notExists') return fieldValue === null || fieldValue === undefined;

  if (operator === 'regex') {
    const s = String(fieldValue);
    if (s.length > REGEX_MAX_INPUT_LEN) return false;
    let pattern: RegExp;
    try {
      pattern = new RegExp(String(ruleValue));
    } catch {
      return false;
    }
    return pattern.test(s);
  }

  if (operator === 'contains') {
    if (typeof fieldValue === 'string') {
      return fieldValue.includes(String(ruleValue));
    }
    if (Array.isArray(fieldValue)) {
      return fieldValue.includes(ruleValue);
    }
    return false;
  }

  if (operator === 'startsWith') {
    return String(fieldValue).startsWith(String(ruleValue));
  }

  if (operator === 'endsWith') {
    return String(fieldValue).endsWith(String(ruleValue));
  }

  if (operator === 'in') {
    if (!Array.isArray(ruleValue)) return false;
    const coercedField = coerce(fieldValue, valueType);
    return (ruleValue as AnyValue[]).includes(coercedField);
  }

  const coercedField = coerce(fieldValue, valueType);
  const coercedRule = coerce(ruleValue, valueType);

  if (operator === 'eq') return coercedField === coercedRule;
  if (operator === 'ne') return coercedField !== coercedRule;

  // Numeric comparison — force float even if value_type was not "number".
  // This mirrors the Python which also calls float() on the already-coerced value.
  const fFloat = parseFloat(String(coercedField));
  const rFloat = parseFloat(String(coercedRule));
  if (isNaN(fFloat) || isNaN(rFloat))
    throw new TypeError('Non-numeric value in numeric comparison');

  if (operator === 'gt') return fFloat > rFloat;
  if (operator === 'gte') return fFloat >= rFloat;
  if (operator === 'lt') return fFloat < rFloat;
  if (operator === 'lte') return fFloat <= rFloat;

  // Unknown operator → no match.
  return false;
}

// Public API

/**
 * Apply a single conditional-branch operator.
 *
 * Mirrors Python `_apply_operator` byte-for-byte in semantics. Any exception
 * is caught and returns `false` (no-match) — never throws.
 *
 * @param fieldValue  The resolved value at the branch's dot-path.
 * @param operator    One of the 13 valid operators.
 * @param ruleValue   The configured comparison value.
 * @param valueType   Optional coercion type.
 * @returns `true` on match, `false` otherwise.
 */
export function applyOperator(
  fieldValue: AnyValue,
  operator: string,
  ruleValue: AnyValue,
  valueType: ValueType
): boolean {
  try {
    return _applyOperatorUnsafe(fieldValue, operator, ruleValue, valueType);
  } catch {
    return false;
  }
}

/**
 * Evaluate an ordered list of branch rules against a payload.
 *
 * Mirrors the Python `evaluate` node handler's routing logic:
 * - Resolves each branch's `field` as a dot-path on `payload`.
 * - Applies the operator; first match wins.
 * - Returns `"branch_<id>"` for the first match, `"default"` if none match.
 *
 * @param payload   The `inputs.data` object from the pipeline.
 * @param branches  Ordered list of branch rule configurations.
 * @returns `"branch_<id>"` or `"default"`.
 */
export function evaluateBranches(
  payload: Record<string, AnyValue>,
  branches: BranchRule[]
): string {
  for (const branch of branches) {
    const fieldValue = branch.field ? resolvePath(payload, branch.field) : null;

    const matched = applyOperator(fieldValue, branch.operator, branch.value, branch.value_type);

    if (matched) {
      return `branch_${branch.id}`;
    }
  }
  return 'default';
}
