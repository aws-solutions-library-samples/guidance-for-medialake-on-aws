/**
 * ConditionalBranchRulesField — per-row UI state follows the branch, not the
 * row position.
 *
 * Regression: the "advanced" toggle and the touched-field map were keyed by
 * array index (and the rows themselves used `key={index}`), so reordering or
 * removing a branch left that state on the POSITION — the branch that moved
 * into it inherited another branch's open advanced section / touched errors,
 * and the branch that moved away lost its own.
 */

import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, it, expect, vi } from 'vitest';
import { useState } from 'react';
import {
  ConditionalBranchRulesField,
  type BranchRule,
} from '../components/fields/ConditionalBranchRulesField';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) => {
      const last = key.split('.').pop() ?? key;
      if (opts && typeof opts.count === 'number') return `${last}:${opts.count}`;
      return last;
    },
  }),
}));

vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), info: vi.fn(), warn: vi.fn(), error: vi.fn() },
}));

function branch(id: string, label: string): BranchRule {
  return { id, label, field: 'asset.status', operator: 'eq', value: 'x' };
}

/** Controlled parent, as NodeForm uses it. */
function Harness({ initial }: { initial: BranchRule[] }) {
  const [branches, setBranches] = useState(initial);
  return <ConditionalBranchRulesField value={branches} onChange={setBranches} />;
}

/** The card for the branch whose label input currently shows `label`. */
function rowFor(label: string): HTMLElement {
  const input = screen.getByDisplayValue(label);
  const row = input.closest('[class*="rounded-lg"][class*="p-3"]');
  if (!row) throw new Error(`no row for ${label}`);
  return row as HTMLElement;
}

function advancedOpenIn(label: string): boolean {
  return within(rowFor(label)).queryByText('VALUE_TYPE_HINT') !== null;
}

describe('ConditionalBranchRulesField row state identity', () => {
  it('keeps the advanced section with its branch when the branch is moved', async () => {
    const user = userEvent.setup();
    render(<Harness initial={[branch('a', 'Alpha'), branch('b', 'Beta')]} />);

    await user.click(within(rowFor('Alpha')).getByLabelText('ADVANCED_TOGGLE'));
    expect(advancedOpenIn('Alpha')).toBe(true);
    expect(advancedOpenIn('Beta')).toBe(false);

    await user.click(within(rowFor('Alpha')).getByLabelText('MOVE_DOWN'));
    // Alpha is now second; its section is still open and Beta's still closed.
    expect(
      screen.getAllByDisplayValue(/Alpha|Beta/).map((el) => (el as HTMLInputElement).value)
    ).toEqual(['Beta', 'Alpha']);
    expect(advancedOpenIn('Alpha')).toBe(true);
    expect(advancedOpenIn('Beta')).toBe(false);
  });

  it('keeps the advanced section with its branch when an earlier branch is removed', async () => {
    const user = userEvent.setup();
    render(<Harness initial={[branch('a', 'Alpha'), branch('b', 'Beta'), branch('c', 'Gamma')]} />);

    await user.click(within(rowFor('Beta')).getByLabelText('ADVANCED_TOGGLE'));
    expect(advancedOpenIn('Beta')).toBe(true);

    await user.click(within(rowFor('Alpha')).getByLabelText('REMOVE'));
    expect(screen.queryByDisplayValue('Alpha')).toBeNull();
    expect(advancedOpenIn('Beta')).toBe(true);
    expect(advancedOpenIn('Gamma')).toBe(false);
  });
});
