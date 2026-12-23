/** The step row: the one line a step is drawn with, in the turn summary and the Activity tab. */
import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, o?: Record<string, unknown>) =>
      String(o?.defaultValue ?? key).replace(/\{\{(\w+)\}\}/g, (_m, name) => String(o?.[name])),
  }),
}));

import { StepRow } from '../StepRow';
import { keyArgument } from '../../thread/keyArgument';

describe('StepRow', () => {
  it('names the step, its key argument and its status in words', () => {
    const { rerender } = render(<StepRow label="Search assets" detail="qa-seed" status="done" />);
    expect(screen.getByText('Search assets')).toBeInTheDocument();
    expect(screen.getByText('qa-seed')).toBeInTheDocument();
    expect(screen.getByText('Done')).toBeInTheDocument();
    for (const [status, word] of [
      ['running', 'Running'],
      ['failed', 'Failed'],
      ['waiting', 'Needs your input'],
    ] as const) {
      rerender(<StepRow label="Search assets" status={status} />);
      expect(screen.getByText(word)).toBeInTheDocument();
    }
  });

  it('shows the time and a results link that calls back', async () => {
    const open = vi.fn();
    render(
      <StepRow
        label="Search assets"
        status="done"
        durationMs={2400}
        resultCount={3}
        onOpenResults={open}
      />
    );
    expect(screen.getByText('2.4 s')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: /3 results/ }));
    expect(open).toHaveBeenCalledTimes(1);
  });

  it('keeps arguments and result behind a Details disclosure', async () => {
    render(
      <StepRow label="Get asset" status="done">
        <pre>{'{"id":"a1"}'}</pre>
      </StepRow>
    );
    const summary = screen.getByText('Details');
    const details = summary.closest('details') as HTMLDetailsElement;
    expect(details.open).toBe(false);
    await userEvent.click(summary);
    expect(details.open).toBe(true);
  });

  it('with a callback and no count the link just says "Results"', async () => {
    const open = vi.fn();
    render(<StepRow label="Search assets" status="done" onOpenResults={open} />);
    await userEvent.click(screen.getByRole('button', { name: 'Results' }));
    expect(open).toHaveBeenCalledTimes(1);
  });

  it('shows no results link without a callback, and no disclosure without details', () => {
    render(<StepRow label="Get asset" status="done" resultCount={2} />);
    expect(screen.queryByRole('button')).toBeNull();
    expect(screen.queryByText('Details')).toBeNull();
  });
});

describe('keyArgument', () => {
  it('picks the search text, trims and shortens it', () => {
    expect(keyArgument({ limit: 5, query: '  qa   seed  ' })).toBe('qa seed');
    expect(keyArgument({ query: 'x'.repeat(100) })).toHaveLength(60);
    expect(keyArgument({ limit: 5 })).toBeUndefined();
    expect(keyArgument(undefined)).toBeUndefined();
  });

  it('falls back to the first text argument', () => {
    expect(keyArgument({ foo: 'bar' })).toBe('bar');
  });
});
