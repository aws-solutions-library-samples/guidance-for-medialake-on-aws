/**
 * The frontend entry check uses the Space id rules of their one source,
 * `shared_utilities/space_manifest.py` (read here as text), and enforces both bounds.
 */
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';
import {
  SPACE_ID_MAX_LENGTH,
  SPACE_ID_MIN_LENGTH,
  SHELL_SPACE_ID,
  SPACE_ID_PATTERN,
  canOpenSpace,
  isValidSpaceId,
} from '../spaceAccess';

const SOURCE = readFileSync(
  join(
    dirname(fileURLToPath(import.meta.url)),
    '../../../../../layers/shared-utilities/python/shared_utilities/space_manifest.py'
  ),
  'utf8'
);

function pythonValue(name: string): string {
  const match = new RegExp(`^${name} = (.+)$`, 'm').exec(SOURCE);
  if (!match) throw new Error(`${name} not found in space_manifest.py`);
  return match[1].trim();
}

describe('Space id rules', () => {
  it('match the one source in space_manifest.py', () => {
    expect(SPACE_ID_MIN_LENGTH).toBe(Number(pythonValue('SPACE_ID_MIN_LENGTH')));
    expect(SPACE_ID_MAX_LENGTH).toBe(Number(pythonValue('SPACE_ID_MAX_LENGTH')));
    expect(`r"${SPACE_ID_PATTERN}"`).toBe(pythonValue('SPACE_ID_PATTERN'));
    expect([SPACE_ID_MIN_LENGTH, SPACE_ID_MAX_LENGTH]).toEqual([2, 32]);
  });

  it('refuse one character and accept two', () => {
    expect(isValidSpaceId('a')).toBe(false);
    expect(isValidSpaceId('ab')).toBe(true);
    expect(canOpenSpace(['*:*'], 'a')).toBe(false);
  });

  it('accept 32 characters and refuse 33', () => {
    expect(isValidSpaceId('a'.repeat(32))).toBe(true);
    expect(isValidSpaceId('a'.repeat(33))).toBe(false);
    expect(canOpenSpace(['*:*'], 'a'.repeat(33))).toBe(false);
  });
});

describe('the reserved Space id', () => {
  it('is the one in space_manifest.py, and no Space may have it', () => {
    expect(pythonValue('RESERVED_SPACE_IDS')).toBe(`("${SHELL_SPACE_ID}",)`);
    expect(SPACE_ID_PATTERN).toContain(`(?!${SHELL_SPACE_ID}$)`);
    expect(isValidSpaceId('shell')).toBe(false);
    expect(canOpenSpace(['*:*'], 'shell')).toBe(false);
    expect(canOpenSpace(['spaces.shell:open'], 'shell')).toBe(false);
  });

  it('refuses only the exact id', () => {
    expect(isValidSpaceId('shell-two')).toBe(true);
    expect(isValidSpaceId('my-shell')).toBe(true);
    expect(isValidSpaceId('shells')).toBe(true);
  });
});
