/**
 * Conformance + behaviour tests for the frontend health vocabulary binding.
 *
 * The binding hardcodes the vocabulary; this test diffs it against
 * `contracts/health/health-bands.json`. It is the guard that stops the frontend
 * drifting into a fifth set of words for "broken".
 */

import { existsSync, readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
// Imported explicitly rather than relying on a global: frontend source is linted
// with a browser environment, where `process` is legitimately undefined.
import process from 'node:process';
import { describe, expect, it } from 'vitest';

import {
  BAND_ALIASES,
  BAND_RANK,
  BAND_SEVERITY,
  HEALTH_BANDS,
  LIFECYCLES,
  LIFECYCLE_ALIASES,
  LIFECYCLE_HEALTH_APPLIES,
  LIFECYCLE_INCLUDE_IN_ROLLUP,
  bandLabelKey,
  healthApplies,
  lifecycleLabelKey,
  resolveBand,
  resolveLifecycle,
  rollupSubjects,
  worstBand,
  type HealthBand,
} from '../health';

interface BandEntry {
  name: string;
  rollupRank: number;
  severity: string;
  aliases?: string[];
}

interface LifecycleEntry {
  name: string;
  healthApplies: boolean;
  includeInRollup: boolean;
  aliases?: string[];
}

/**
 * Locate the contract by walking up from the working directory.
 *
 * `import.meta.url` is not usable here: these tests run under jsdom, where it
 * resolves to an `http://localhost` URL and `readFileSync` rejects it. Walking up
 * from `process.cwd()` also keeps the test working whether it is invoked from
 * `frontend/` or from the repo root.
 */
function findContract(): string {
  let dir = process.cwd();
  for (let depth = 0; depth < 6; depth += 1) {
    const candidate = join(dir, 'contracts/health/health-bands.json');
    if (existsSync(candidate)) return candidate;
    dir = dirname(dir);
  }
  throw new Error('contracts/health/health-bands.json not found above ' + process.cwd());
}

const contract = JSON.parse(readFileSync(findContract(), 'utf8')) as {
  bands: BandEntry[];
  lifecycles: LifecycleEntry[];
};

const aliasMap = (entries: { name: string; aliases?: string[] }[]): Record<string, string> =>
  Object.fromEntries(
    entries.flatMap((entry) => (entry.aliases ?? []).map((alias) => [alias, entry.name]))
  );

describe('contract conformance', () => {
  it('band names match the contract', () => {
    expect([...HEALTH_BANDS].sort()).toEqual(contract.bands.map((b) => b.name).sort());
  });

  it('band ranks match the contract', () => {
    expect(BAND_RANK).toEqual(
      Object.fromEntries(contract.bands.map((b) => [b.name, b.rollupRank]))
    );
  });

  it('band severities match the contract', () => {
    expect(BAND_SEVERITY).toEqual(
      Object.fromEntries(contract.bands.map((b) => [b.name, b.severity]))
    );
  });

  it('band aliases match the contract', () => {
    expect(BAND_ALIASES).toEqual(aliasMap(contract.bands));
  });

  it('lifecycle names match the contract', () => {
    expect([...LIFECYCLES].sort()).toEqual(contract.lifecycles.map((l) => l.name).sort());
  });

  it('lifecycle aliases match the contract', () => {
    expect(LIFECYCLE_ALIASES).toEqual(aliasMap(contract.lifecycles));
  });

  it('lifecycle flags match the contract', () => {
    for (const entry of contract.lifecycles) {
      const name = entry.name as keyof typeof LIFECYCLE_HEALTH_APPLIES;
      expect(LIFECYCLE_HEALTH_APPLIES[name]).toBe(entry.healthApplies);
      expect(LIFECYCLE_INCLUDE_IN_ROLLUP[name]).toBe(entry.includeInRollup);
    }
  });
});

describe('rank order', () => {
  it('ranks are unique so rollup needs no tie-break', () => {
    const ranks = Object.values(BAND_RANK);
    expect(new Set(ranks).size).toBe(ranks.length);
  });

  it('unknown sits between healthy and degraded', () => {
    expect(BAND_RANK.healthy).toBeLessThan(BAND_RANK.unknown);
    expect(BAND_RANK.unknown).toBeLessThan(BAND_RANK.degraded);
    expect(BAND_RANK.degraded).toBeLessThan(BAND_RANK.error);
  });

  it('a known warning dominates a silence', () => {
    expect(worstBand(['unknown', 'degraded'])).toBe('degraded');
  });

  it('a silence dominates healthy', () => {
    expect(worstBand(['healthy', 'unknown'])).toBe('unknown');
  });

  it('error is terminal', () => {
    expect(worstBand([...HEALTH_BANDS])).toBe('error');
  });
});

describe('resolveBand', () => {
  it.each([
    ['healthy', 'healthy'],
    ['green', 'healthy'],
    ['OK', 'healthy'],
    ['yellow', 'degraded'],
    ['red', 'error'],
    ['unhealthy', 'error'],
    ['unavailable', 'error'],
    ['  Degraded  ', 'degraded'],
  ])('resolves %s to %s', (input, expected) => {
    expect(resolveBand(input)).toBe(expected);
  });

  it('resolves the legacy connector traffic lights this replaces', () => {
    expect(['green', 'yellow', 'red'].map((value) => resolveBand(value))).toEqual([
      'healthy',
      'degraded',
      'error',
    ]);
  });

  it.each([null, undefined, '', '   ', 'wat', 42, {}])(
    'resolves unrecognised input %s to unknown, never healthy',
    (input) => {
      expect(resolveBand(input)).toBe('unknown');
    }
  );

  it('honours an explicit fallback', () => {
    expect(resolveBand('wat', 'error' as HealthBand)).toBe('error');
  });
});

describe('resolveLifecycle', () => {
  it.each([
    ['active', 'active'],
    ['inactive', 'paused'],
    ['disabled', 'paused'],
    ['backfilling', 'syncing'],
    ['not_deployed', 'not_configured'],
  ])('resolves %s to %s', (input, expected) => {
    expect(resolveLifecycle(input)).toBe(expected);
  });

  it.each([null, undefined, '', 'wat'])(
    'defaults unrecognised input %s to active so the subject stays in the rollup',
    (input) => {
      expect(resolveLifecycle(input)).toBe('active');
    }
  );
});

describe('rollupSubjects', () => {
  it('a paused subject never colours the platform band', () => {
    expect(
      rollupSubjects([
        { id: 'a', band: 'healthy', lifecycle: 'active' },
        { id: 'b', band: 'error', lifecycle: 'paused' },
      ])
    ).toBe('healthy');
  });

  it('an undeployed subject is excluded', () => {
    expect(
      rollupSubjects([
        { id: 'a', band: 'healthy' },
        { id: 'b', band: 'error', lifecycle: 'not_configured' },
      ])
    ).toBe('healthy');
  });

  it('counts syncing subjects', () => {
    expect(rollupSubjects([{ id: 'a', band: 'degraded', lifecycle: 'syncing' }])).toBe('degraded');
  });

  it('returns unknown when nothing contributes rather than a false green', () => {
    expect(
      rollupSubjects([
        { id: 'a', band: 'healthy', lifecycle: 'paused' },
        { id: 'b', band: 'healthy', lifecycle: 'provisioning' },
      ])
    ).toBe('unknown');
  });

  it('returns unknown for no subjects at all', () => {
    expect(rollupSubjects([])).toBe('unknown');
  });

  it('one silent service drags the platform off green', () => {
    expect(
      rollupSubjects([
        { id: 'a', band: 'healthy' },
        { id: 'b', band: 'unknown' },
      ])
    ).toBe('unknown');
  });
});

describe('healthApplies', () => {
  it.each([
    ['active', true],
    ['syncing', true],
    ['paused', false],
    ['provisioning', false],
    ['not_configured', false],
  ])('%s -> %s', (lifecycle, expected) => {
    expect(healthApplies(lifecycle)).toBe(expected);
  });
});

describe('label keys', () => {
  it('band label keys are i18n-shaped', () => {
    expect(HEALTH_BANDS.map(bandLabelKey)).toEqual(['HEALTHY', 'UNKNOWN', 'DEGRADED', 'ERROR']);
  });

  it('lifecycle label keys are i18n-shaped', () => {
    expect(lifecycleLabelKey('not_configured')).toBe('NOT_CONFIGURED');
  });
});
