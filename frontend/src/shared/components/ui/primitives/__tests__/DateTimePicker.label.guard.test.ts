/**
 * DateTimePicker — a name is required, enforced by the type.
 *
 * A date picker with no accessible name announces as an unlabelled group of spin
 * buttons: the segments say "month" and "day" but nothing says what the field is
 * for. Both label props were optional, so omitting them compiled cleanly.
 *
 * This is a TYPE guard, not a runtime one — the assertions below are checked by
 * `pnpm typecheck`, not by the test runner. If the union stops rejecting the
 * unlabelled case, `@ts-expect-error` becomes unused and tsc fails, which is the
 * signal. The runtime assertion exists only so the file is a valid test.
 *
 * Sibling of `src/test/dialogContract.guard.test.ts`, which guards the same class of
 * omission for dialogs.
 */

import { describe, expect, it } from 'vitest';
import type { DateTimePickerProps } from '../DateTimePicker';

const noop = () => {};

describe('DateTimePicker label contract', () => {
  it('rejects props with neither a label nor an aria-label', () => {
    // @ts-expect-error — a picker with no accessible name must not typecheck.
    const unnamed: DateTimePickerProps = { value: null, onChange: noop };
    expect(unnamed).toBeTruthy();
  });

  it('accepts a visible label', () => {
    const labelled: DateTimePickerProps = { label: 'From', value: null, onChange: noop };
    expect(labelled.label).toBe('From');
  });

  it('accepts an aria-label when there is no visible label', () => {
    const aria: DateTimePickerProps = {
      'aria-label': 'Start of range',
      value: null,
      onChange: noop,
    };
    expect(aria['aria-label']).toBe('Start of range');
  });
});
