/**
 * The condition grammar, table-tested.
 *
 * `CASES` and `DERIVED_CASES` use the shape of the shared fixture file
 * (`contracts/node-conditions/fixtures/cases.json`) so that the
 * shared contract can lift them unchanged and both runtimes run the same table.
 */

import { existsSync, readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import process from 'node:process';
import { describe, it, expect, vi } from 'vitest';
import {
  ConditionError,
  MAX_CONDITION_DEPTH,
  MAX_CONDITION_LEAVES,
  derive,
  evaluate,
  evaluateOrNull,
  fires,
  parseCondition,
  parseDerived,
  type DerivedSpec,
} from '../nodeConditions';

vi.mock('@/utils/logger', () => ({ logger: { error: vi.fn(), warn: vi.fn(), info: vi.fn() } }));

interface Case {
  name: string;
  condition: unknown;
  values: Record<string, unknown>;
  defaults: Record<string, unknown>;
  expected: boolean;
}

interface Fixtures {
  limits: { maxDepth: number; maxLeaves: number };
  cases: Case[];
  invalid: { name: string; condition: unknown }[];
  derived: {
    spec: unknown;
    defaults: Record<string, unknown>;
    cases: { name: string; values: Record<string, unknown>; expected_value: unknown }[];
  };
  fires: {
    name: string;
    port: Record<string, unknown>;
    values: Record<string, unknown>;
    defaults: Record<string, unknown>;
    expected: boolean;
  }[];
}

/** The shared table, read off disk: `contracts/` is not importable from `frontend/src`. */
function loadFixtures(): Fixtures {
  let dir = process.cwd();
  for (let i = 0; i < 6; i += 1) {
    const candidate = join(dir, 'contracts/node-conditions/fixtures/cases.json');
    if (existsSync(candidate)) return JSON.parse(readFileSync(candidate, 'utf8')) as Fixtures;
    dir = dirname(dir);
  }
  throw new Error('contracts/node-conditions/fixtures/cases.json not found');
}

const FIXTURES = loadFixtures();

// JSON has no `undefined`; this case is the TypeScript runtime's own.
const CASES: Case[] = [
  ...FIXTURES.cases,
  {
    name: 'equals: explicit undefined is missing',
    condition: { field: 'modality', equals: 'text' },
    values: { modality: undefined },
    defaults: { modality: 'text' },
    expected: false,
  },
];

describe('evaluate (fixture table)', () => {
  it.each(CASES)('$name', ({ condition, values, defaults, expected }) => {
    expect(evaluate(parseCondition(condition), values, defaults)).toBe(expected);
  });
});

describe('parseCondition', () => {
  it.each(FIXTURES.invalid.map((c) => [c.name, c.condition] as const))(
    'refuses %s',
    (_name, raw) => {
      expect(() => parseCondition(raw)).toThrow(ConditionError);
    }
  );

  it(`refuses a condition deeper than ${MAX_CONDITION_DEPTH} levels`, () => {
    const leaf = { field: 'a', equals: 1 };
    const atLimit = { not: { not: { not: leaf } } };
    expect(() => parseCondition(atLimit)).not.toThrow();
    expect(() => parseCondition({ not: atLimit })).toThrow(/deeper/);
  });

  it(`refuses more than ${MAX_CONDITION_LEAVES} leaves`, () => {
    const leaves = (n: number) =>
      Array.from({ length: n }, (_, i) => ({ field: `f${i}`, equals: i }));
    expect(() => parseCondition({ any: leaves(MAX_CONDITION_LEAVES) })).not.toThrow();
    expect(() => parseCondition({ any: leaves(MAX_CONDITION_LEAVES + 1) })).toThrow(/leaves/);
  });
});

describe('evaluateOrNull', () => {
  it('returns null for a malformed rule instead of throwing', () => {
    expect(evaluateOrNull({ field: 'modality' }, {}, {})).toBeNull();
  });

  it('evaluates a well-formed rule', () => {
    expect(evaluateOrNull({ field: 'modality', equals: 'text' }, { modality: 'text' }, {})).toBe(
      true
    );
  });
});

// Generate Embeddings 2.0.0's `execution` rule.
const EXECUTION: DerivedSpec = parseDerived(FIXTURES.derived.spec);
const DERIVED_CASES = FIXTURES.derived.cases;

describe('derive (fixture table)', () => {
  it.each(DERIVED_CASES)('$name', ({ values, expected_value }) => {
    expect(derive(EXECUTION, values, FIXTURES.derived.defaults).value).toBe(expected_value);
  });

  it('returns the reason of the rule that matched', () => {
    const inline = derive(EXECUTION, { modality: 'text', model: { kind: 'providerModel' } });
    expect(inline.reason).toBe('Text on a pinned model answers inline');
    const job = derive(EXECUTION, { modality: 'video' });
    expect(job.reason).toBe('Video, audio, image and model aliases run as a separate job');
  });

  it('takes the first matching rule', () => {
    const spec: DerivedSpec = {
      rules: [
        { when: { field: 'a', equals: 1 }, value: 'first', reason: 'r1' },
        { when: { field: 'a', equals: 1 }, value: 'second', reason: 'r2' },
      ],
      otherwise: { value: 'none', reason: 'r0' },
    };
    expect(derive(spec, { a: 1 }).value).toBe('first');
  });
});

describe('parseDerived', () => {
  it('accepts the served camelCase shape', () => {
    const parsed = parseDerived({
      rules: [{ when: { field: 'modality', equals: 'text' }, value: 'sync', reason: 'r' }],
      otherwise: { value: 'async', reason: 'o' },
      shownUnder: 'modality',
    });
    expect(parsed.shownUnder).toBe('modality');
    expect(parsed.rules[0].when).toEqual({ field: 'modality', equals: 'text' });
  });

  it('refuses a rule without a reason and a missing otherwise', () => {
    expect(() =>
      parseDerived({
        rules: [{ when: { field: 'a', equals: 1 }, value: 'x' }],
        otherwise: { value: 'y', reason: 'r' },
      })
    ).toThrow(ConditionError);
    expect(() => parseDerived({ rules: [] })).toThrow(ConditionError);
  });
});

describe('fires', () => {
  const embeddings = { name: 'embeddings', firesWhen: { field: 'execution', equals: 'sync' } };
  const jobHandle = { name: 'job_handle', fires_when: { field: 'execution', equals: 'async' } };

  it('reads firesWhen and fires_when', () => {
    expect(fires(embeddings, { execution: 'sync' })).toBe(true);
    expect(fires(embeddings, { execution: 'async' })).toBe(false);
    expect(fires(jobHandle, { execution: 'async' })).toBe(true);
  });

  it('fires in every configuration when the port has no rule', () => {
    expect(fires({}, {})).toBe(true);
  });

  it('treats a malformed rule as no rule', () => {
    expect(fires({ firesWhen: { nonsense: true } }, {})).toBe(true);
  });
});

describe('fires (fixture table)', () => {
  it.each(FIXTURES.fires)('$name', ({ port, values, defaults, expected }) => {
    expect(fires(port, values, defaults)).toBe(expected);
  });
});

describe('limits', () => {
  it('match the contract', () => {
    expect(FIXTURES.limits).toEqual({
      maxDepth: MAX_CONDITION_DEPTH,
      maxLeaves: MAX_CONDITION_LEAVES,
    });
  });
});
