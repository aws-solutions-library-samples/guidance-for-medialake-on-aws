/**
 * Conformance + behaviour tests for the Node health vocabulary binding.
 *
 * The binding hardcodes the vocabulary because a Lambda cannot read the contract at
 * runtime. This test is the only thing keeping the two in step, and it is what stops
 * a fifth vocabulary appearing.
 */

import { readFileSync } from 'node:fs';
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
    healthApplies,
    resolveBand,
    resolveLifecycle,
    rollupSubjects,
    worstBand,
    type HealthBand,
} from '../src/health';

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

// tests -> utilities -> shared-node -> src -> backend -> repo root
const CONTRACT_URL = new URL(
    '../../../../../contracts/health/health-bands.json',
    import.meta.url,
);
const contract = JSON.parse(readFileSync(CONTRACT_URL, 'utf8')) as {
    bands: BandEntry[];
    lifecycles: LifecycleEntry[];
};

const aliasMap = (entries: { name: string; aliases?: string[] }[]): Record<string, string> =>
    Object.fromEntries(
        entries.flatMap((entry) => (entry.aliases ?? []).map((alias) => [alias, entry.name])),
    );

describe('contract conformance', () => {
    it('band names match the contract', () => {
        expect([...HEALTH_BANDS].sort()).toEqual(contract.bands.map((b) => b.name).sort());
    });

    it('band ranks match the contract', () => {
        const expected = Object.fromEntries(contract.bands.map((b) => [b.name, b.rollupRank]));
        expect(BAND_RANK).toEqual(expected);
    });

    it('band severities match the contract', () => {
        const expected = Object.fromEntries(contract.bands.map((b) => [b.name, b.severity]));
        expect(BAND_SEVERITY).toEqual(expected);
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

    it('an empty list is healthy', () => {
        expect(worstBand([])).toBe('healthy');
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

    it.each([null, undefined, '', '   ', 'wat', 42, {}])(
        'resolves unrecognised input %s to unknown, never healthy',
        (input) => {
            expect(resolveBand(input)).toBe('unknown');
        },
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
        },
    );
});

describe('rollupSubjects', () => {
    it('excludes lifecycles that do not roll up', () => {
        expect(
            rollupSubjects([
                { id: 'a', band: 'healthy', lifecycle: 'active' },
                { id: 'b', band: 'error', lifecycle: 'paused' },
                { id: 'c', band: 'error', lifecycle: 'not_configured' },
            ]),
        ).toBe('healthy');
    });

    it('counts syncing subjects', () => {
        expect(rollupSubjects([{ id: 'a', band: 'degraded', lifecycle: 'syncing' }])).toBe(
            'degraded',
        );
    });

    it('returns unknown when nothing contributes rather than a false green', () => {
        expect(
            rollupSubjects([
                { id: 'a', band: 'healthy', lifecycle: 'paused' },
                { id: 'b', band: 'healthy', lifecycle: 'not_configured' },
            ]),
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
            ]),
        ).toBe('unknown');
    });

    it('defaults a missing lifecycle to active', () => {
        expect(rollupSubjects([{ id: 'a', band: 'degraded' }])).toBe('degraded');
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

    it('a paused subject suppresses its band rather than reporting degraded', () => {
        expect(healthApplies('inactive')).toBe(false);
    });
});
