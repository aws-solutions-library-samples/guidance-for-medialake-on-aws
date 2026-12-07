/**
 * The initials rule, against the SAME case table the backend (Python and the OpenSearch
 * Java pattern) is tested with, so the three implementations cannot drift.
 */
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { cwd } from 'node:process';
import { describe, expect, it } from 'vitest';

import { entityIdForName, rememberEntityNames } from '../entityNames';
import { nameKey, normalizeInitials } from '../nameNormalization';

const table = JSON.parse(
  readFileSync(
    // Tests run from the frontend package root.
    resolve(cwd(), '../backend/tests/shared_utilities/initials_normalization_cases.json'),
    'utf-8'
  )
) as { cases: [string, string][] };

describe('normalizeInitials', () => {
  it.each(table.cases)('%j → %j', (input, expected) => {
    expect(normalizeInitials(input)).toBe(expected);
  });

  it('keys names case- and initials-insensitively', () => {
    expect(nameKey(' R.T. Kessler ')).toBe(nameKey('rt kessler'));
  });
});

describe('entityIdForName', () => {
  it('finds R.T. Kessler for "RT Kessler"', () => {
    rememberEntityNames([{ id: 'entity-jdv', name: 'R.T. Kessler' }]);
    expect(entityIdForName('RT Kessler')).toBe('entity-jdv');
    expect(entityIdForName('rt kessler')).toBe('entity-jdv');
  });
});
