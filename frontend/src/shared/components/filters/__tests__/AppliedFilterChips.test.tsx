/**
 * `AppliedFilterChips` — the shared component had no tests.
 *
 * These are ported up from `features/templates/__tests__/AppliedFilterChips.test.tsx`,
 * which covered the templates-local component this one replaced. The coverage is
 * worth more here: executions, users, teams and templates all render this, and the
 * invariant it protects is the same everywhere.
 *
 * That invariant is INDIVIDUAL LABELLING. Four chips whose dismiss buttons are all
 * called "Remove" are four controls a keyboard or screen-reader user cannot tell
 * apart, and the consequence is dropping the wrong filter — the exact mistake a
 * summary of "what is filtered" exists to prevent.
 */
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

const TRANSLATIONS: Record<string, string> = {
  'FILTERS.APPLIED': 'Filtered by',
  'FILTERS.CLEAR_ALL': 'Clear all',
  'FILTERS.REMOVE_FILTER': 'Remove filter {{filter}}',
};

const mockT = (key: string, options?: Record<string, unknown>) => {
  const raw = TRANSLATIONS[key] ?? (options?.defaultValue as string) ?? key;
  return raw.replace(/\{\{(\w+)\}\}/g, (_m, name: string) => String(options?.[name] ?? ''));
};

// `vi.mock` is hoisted above every declaration, so the factory must be inline.
// `mockT` survives because it is only reached once the mock runs.
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: mockT,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    changeLanguage: vi.fn(),
    isRTL: false,
    ready: true,
  }),
}));

import { AppliedFilterChips, type AppliedFilterChip } from '../AppliedFilterChips';

function chipsFor(onRemove: (id: string) => void): AppliedFilterChip[] {
  return [
    {
      id: 'category:Review',
      label: 'Category: Review',
      onRemove: () => onRemove('category:Review'),
    },
    {
      id: 'category:Enrichment',
      label: 'Category: Enrichment',
      onRemove: () => onRemove('category:Enrichment'),
    },
    { id: 'kind:pipeline', label: 'Kind: pipeline', onRemove: () => onRemove('kind:pipeline') },
  ];
}

describe('AppliedFilterChips', () => {
  it('renders nothing when there are no chips and no trailing content', () => {
    const { container } = render(<AppliedFilterChips chips={[]} onClearAll={vi.fn()} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('still renders trailing content when nothing is applied', () => {
    render(
      <AppliedFilterChips chips={[]} onClearAll={vi.fn()}>
        <span>8 of 12</span>
      </AppliedFilterChips>
    );
    expect(screen.getByText('8 of 12')).toBeInTheDocument();
    // No chips means no filter group to name.
    expect(screen.queryByRole('group')).not.toBeInTheDocument();
  });

  it('labels every dismiss control with the axis AND the value', () => {
    render(<AppliedFilterChips chips={chipsFor(vi.fn())} onClearAll={vi.fn()} />);

    expect(
      screen.getByRole('button', { name: 'Remove filter Category: Review' })
    ).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Remove filter Category: Enrichment' })
    ).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: 'Remove filter Kind: pipeline' })
    ).toBeInTheDocument();
  });

  it('gives each dismiss control a DISTINCT accessible name', () => {
    render(<AppliedFilterChips chips={chipsFor(vi.fn())} onClearAll={vi.fn()} />);
    const names = screen
      .getAllByRole('button')
      .map((el) => el.getAttribute('aria-label') ?? el.textContent ?? '');
    expect(new Set(names).size).toBe(names.length);
  });

  it('dismisses exactly the chip that was activated', async () => {
    const onRemove = vi.fn();
    render(<AppliedFilterChips chips={chipsFor(onRemove)} onClearAll={vi.fn()} />);

    await userEvent.click(
      screen.getByRole('button', { name: 'Remove filter Category: Enrichment' })
    );
    expect(onRemove).toHaveBeenCalledExactlyOnceWith('category:Enrichment');
  });

  it('offers one clear-all exit', async () => {
    const onClearAll = vi.fn();
    render(<AppliedFilterChips chips={chipsFor(vi.fn())} onClearAll={onClearAll} />);
    await userEvent.click(screen.getByRole('button', { name: 'Clear all' }));
    expect(onClearAll).toHaveBeenCalledTimes(1);
  });

  it('names the group so a screen-reader user learns why the set is narrowed', () => {
    render(<AppliedFilterChips chips={chipsFor(vi.fn())} onClearAll={vi.fn()} />);
    expect(screen.getByRole('group', { name: 'Filtered by' })).toBeInTheDocument();
  });
});
