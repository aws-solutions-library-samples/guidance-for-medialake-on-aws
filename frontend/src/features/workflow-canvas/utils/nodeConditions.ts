/**
 * Node manifest conditions: the one grammar behind `required_when`,
 * `applies_when`, `derived` rules and an output port's `fires_when`.
 *
 * The pipelines service evaluates the same grammar on save with
 * `shared_utilities.node_conditions` (Python). The two must agree exactly, so the
 * rules below are pinned by one fixture set that both runtimes run
 * (`contracts/node-conditions/fixtures/cases.json`, arriving with the shared
 * contract; until then the frontend tests carry the same cases inline).
 *
 * Rules:
 *
 * - `field` names a sibling parameter: a top-level parameter for a top-level rule,
 *   or a parameter of the same group for a rule on a group child (pass that group's
 *   value object as `values`). An optional second segment reads one key of an
 *   object value (`model.kind`). Nothing deeper.
 * - The value read is the configuration's value, or the parameter's manifest
 *   default when the key is absent. A missing value (no value, no default, or a
 *   missing sub-key) equals nothing and is in nothing, so `not` of it is true.
 * - Comparison is strict and type-tagged: `"1"` is not `1`, `true` is not `"true"`,
 *   `true` is not `1`, and `1` equals `1.0`. JavaScript's `===` already behaves this
 *   way for these scalars; the Python side compares booleans by type first.
 * - Limits: depth at most 4, at most 16 leaves.
 *
 * `parseCondition` validates an unknown value into a `Condition` and throws a
 * `ConditionError` on any violation; `evaluate` assumes a parsed condition. A caller
 * rendering the panel uses `evaluateOrNull`, which logs a malformed rule and returns
 * `null` so the field is treated as having no rule rather than crashing the panel.
 */

import { logger } from '@/utils/logger';

export type Scalar = string | number | boolean;

export type Condition =
  | { field: string; equals: Scalar }
  | { field: string; in: Scalar[] }
  | { all: Condition[] }
  | { any: Condition[] }
  | { not: Condition };

export type Values = Readonly<Record<string, unknown>>;

/** One rule of a `derived` parameter: the first rule whose `when` holds wins. */
export interface DerivedRule {
  when: Condition;
  value: Scalar;
  reason: string;
}

export interface DerivedSpec {
  rules: DerivedRule[];
  otherwise: { value: Scalar; reason: string };
  /** The parameter whose box carries the derived line. */
  shownUnder?: string;
}

export interface DerivedResult {
  value: Scalar;
  reason: string;
}

export const MAX_CONDITION_DEPTH = 4;
export const MAX_CONDITION_LEAVES = 16;

const PATH = /^[A-Za-z_][A-Za-z0-9_]*(\.[A-Za-z_][A-Za-z0-9_]*)?$/;

export class ConditionError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'ConditionError';
  }
}

// Parsing

function isScalar(value: unknown): value is Scalar {
  return typeof value === 'string' || typeof value === 'number' || typeof value === 'boolean';
}

function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

function onlyKeys(obj: Record<string, unknown>, keys: string[], where: string): void {
  const extra = Object.keys(obj).filter((k) => !keys.includes(k));
  if (extra.length > 0) {
    throw new ConditionError(`${where}: unexpected key(s) ${extra.join(', ')}`);
  }
}

function parseNode(
  raw: unknown,
  depth: number,
  counter: { leaves: number },
  where: string
): Condition {
  if (depth > MAX_CONDITION_DEPTH) {
    throw new ConditionError(`${where}: deeper than ${MAX_CONDITION_DEPTH} levels`);
  }
  if (!isPlainObject(raw)) {
    throw new ConditionError(`${where}: a condition must be an object`);
  }

  if ('field' in raw) {
    const field = raw.field;
    if (typeof field !== 'string' || !PATH.test(field)) {
      throw new ConditionError(`${where}: field must be a name or name.key, got ${String(field)}`);
    }
    counter.leaves += 1;
    if (counter.leaves > MAX_CONDITION_LEAVES) {
      throw new ConditionError(`${where}: more than ${MAX_CONDITION_LEAVES} leaves`);
    }
    if ('equals' in raw) {
      onlyKeys(raw, ['field', 'equals'], where);
      if (!isScalar(raw.equals)) {
        throw new ConditionError(`${where}: equals must be a string, number or boolean`);
      }
      return { field, equals: raw.equals };
    }
    if ('in' in raw) {
      onlyKeys(raw, ['field', 'in'], where);
      const list = raw.in;
      if (!Array.isArray(list) || list.length === 0 || !list.every(isScalar)) {
        throw new ConditionError(`${where}: in must be a non-empty list of scalars`);
      }
      return { field, in: [...list] };
    }
    throw new ConditionError(`${where}: a field condition needs equals or in`);
  }

  for (const op of ['all', 'any'] as const) {
    if (op in raw) {
      onlyKeys(raw, [op], where);
      const list = raw[op];
      if (!Array.isArray(list) || list.length < 2) {
        throw new ConditionError(`${where}: ${op} needs at least two conditions`);
      }
      const parsed = list.map((c, i) => parseNode(c, depth + 1, counter, `${where}.${op}[${i}]`));
      return op === 'all' ? { all: parsed } : { any: parsed };
    }
  }

  if ('not' in raw) {
    onlyKeys(raw, ['not'], where);
    return { not: parseNode(raw.not, depth + 1, counter, `${where}.not`) };
  }

  throw new ConditionError(`${where}: expected field, all, any or not`);
}

/** Validate an unknown value as a condition. Throws `ConditionError` when it is not one. */
export function parseCondition(raw: unknown): Condition {
  return parseNode(raw, 1, { leaves: 0 }, 'condition');
}

// Evaluation

const MISSING: unique symbol = Symbol('missing');
type Read = unknown | typeof MISSING;

/** The value a condition compares: the configuration's, else the manifest default. */
export function readField(path: string, values: Values, defaults: Values): Read {
  const [head, sub] = path.split('.');
  const top = Object.prototype.hasOwnProperty.call(values, head)
    ? values[head]
    : Object.prototype.hasOwnProperty.call(defaults, head)
      ? defaults[head]
      : MISSING;
  if (top === MISSING || top === undefined) return MISSING;
  if (sub === undefined) return top;
  if (!isPlainObject(top) || !Object.prototype.hasOwnProperty.call(top, sub)) return MISSING;
  const inner = top[sub];
  return inner === undefined ? MISSING : inner;
}

/** Whether a parsed condition holds for these values (with manifest defaults behind them). */
export function evaluate(condition: Condition, values: Values, defaults: Values = {}): boolean {
  if ('all' in condition) return condition.all.every((c) => evaluate(c, values, defaults));
  if ('any' in condition) return condition.any.some((c) => evaluate(c, values, defaults));
  if ('not' in condition) return !evaluate(condition.not, values, defaults);

  const actual = readField(condition.field, values, defaults);
  if (actual === MISSING) return false;
  if ('equals' in condition) return actual === condition.equals;
  return condition.in.some((candidate) => actual === candidate);
}

/**
 * `evaluate` for a rule read from a served manifest: parses it first, and on a
 * malformed rule logs it and returns `null`, which callers treat as "no rule".
 */
export function evaluateOrNull(
  raw: unknown,
  values: Values,
  defaults: Values,
  context: Record<string, unknown> = {}
): boolean | null {
  try {
    return evaluate(parseCondition(raw), values, defaults);
  } catch (error) {
    logger.error('Ignoring a malformed node condition', {
      ...context,
      error: error instanceof Error ? error.message : String(error),
    });
    return null;
  }
}

/** The value of a `derived` parameter and the reason shown with it. */
export function derive(spec: DerivedSpec, values: Values, defaults: Values = {}): DerivedResult {
  for (const rule of spec.rules) {
    if (evaluate(rule.when, values, defaults)) return { value: rule.value, reason: rule.reason };
  }
  return { value: spec.otherwise.value, reason: spec.otherwise.reason };
}

/** Validate an unknown value as a `derived` spec (the shape served on a parameter). */
export function parseDerived(raw: unknown): DerivedSpec {
  if (!isPlainObject(raw)) throw new ConditionError('derived: must be an object');
  const rules = raw.rules;
  if (!Array.isArray(rules)) throw new ConditionError('derived: rules must be a list');
  const parsedRules = rules.map((rule, i) => {
    if (!isPlainObject(rule) || !isScalar(rule.value) || typeof rule.reason !== 'string') {
      throw new ConditionError(`derived.rules[${i}]: needs when, a scalar value and a reason`);
    }
    return { when: parseCondition(rule.when), value: rule.value, reason: rule.reason };
  });
  const otherwise = raw.otherwise;
  if (
    !isPlainObject(otherwise) ||
    !isScalar(otherwise.value) ||
    typeof otherwise.reason !== 'string'
  ) {
    throw new ConditionError('derived.otherwise: needs a scalar value and a reason');
  }
  const shownUnder = raw.shownUnder ?? raw.shown_under;
  if (shownUnder !== undefined && typeof shownUnder !== 'string') {
    throw new ConditionError('derived.shownUnder: must be a parameter name');
  }
  return {
    rules: parsedRules,
    otherwise: { value: otherwise.value, reason: otherwise.reason },
    ...(shownUnder !== undefined ? { shownUnder } : {}),
  };
}

/** An output port as served: `firesWhen` (camelCase) or `fires_when`. */
export interface PortWithRule {
  firesWhen?: unknown;
  fires_when?: unknown;
}

/**
 * Whether an output port can fire in this configuration. A port with no rule fires
 * in every configuration; a malformed rule is logged and treated as no rule.
 */
export function fires(port: PortWithRule, values: Values, defaults: Values = {}): boolean {
  const rule = port.firesWhen ?? port.fires_when;
  if (rule === undefined || rule === null) return true;
  return evaluateOrNull(rule, values, defaults) ?? true;
}
