/**
 * The size warning's measure: a port of the server's `normalize_scopes` plus the claim's byte
 * count. The cases come from `layers/shared-utilities/tests/fixtures/normalize_scopes_cases.json`,
 * which a Python test holds to the real function, so the port and the token cannot drift apart.
 */
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';
import {
  CLAIM_LIMIT_BYTES,
  NEAR_LIMIT_MARGIN_BYTES,
  claimBytes,
  normalizeScopes,
  sizeState,
} from '../spaces/tokenSize';

const REPO = join(dirname(fileURLToPath(import.meta.url)), '../../../../../..');
const CASES = JSON.parse(
  readFileSync(
    join(REPO, 'layers/shared-utilities/tests/fixtures/normalize_scopes_cases.json'),
    'utf8'
  )
) as { name: string; scopes: string[]; normalized: string[]; bytes: number }[];

describe('normalizeScopes and claimBytes match the server cases', () => {
  it('reads the fixture (the test is not vacuous)', () => {
    expect(CASES.length).toBeGreaterThanOrEqual(10);
    expect(CASES.find((c) => c.name === 'system editor set')?.bytes).toBeGreaterThan(1900);
  });

  it.each(CASES.map((c) => [c.name, c] as const))('%s', (_name, c) => {
    expect(normalizeScopes(c.scopes)).toEqual(c.normalized);
    expect(claimBytes(c.scopes)).toBe(c.bytes);
  });
});

describe('claimBytes', () => {
  it('counts UTF-8 bytes, not characters', () => {
    expect(claimBytes(['é:read'])).toBe(7);
  });
});

describe('sizeState', () => {
  it('is ok for a small set', () => {
    expect(sizeState(563)).toBe('ok');
  });
  it('is near inside the margin, up to and including the limit', () => {
    expect(sizeState(CLAIM_LIMIT_BYTES - NEAR_LIMIT_MARGIN_BYTES - 1)).toBe('ok');
    expect(sizeState(CLAIM_LIMIT_BYTES - NEAR_LIMIT_MARGIN_BYTES)).toBe('near');
    expect(sizeState(CLAIM_LIMIT_BYTES)).toBe('near');
  });
  it('is over past the limit', () => {
    expect(sizeState(CLAIM_LIMIT_BYTES + 1)).toBe('over');
  });
});
