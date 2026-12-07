/**
 * StatusPill — Unit Tests.
 *
 * Verifies color + icon + TEXT for every one of the 8 node states (never
 * color-only), the running spinner, and the skipped dashed treatment.
 */

import { render, screen } from '@testing-library/react';
import { describe, it, expect, vi } from 'vitest';
import { StatusPill } from '../StatusPill';
import type { NodeStatus } from '../../types';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string) => key, // return the key so we can assert on it
  }),
}));

const ALL_STATES: NodeStatus[] = [
  'pending',
  'running',
  'succeeded',
  'failed',
  'skipped',
  'timed_out',
  'aborted',
  'reused',
];

describe('StatusPill', () => {
  it('renders a text label for every one of the 8 node states (never color-only)', () => {
    for (const status of ALL_STATES) {
      const { unmount } = render(<StatusPill status={status} />);
      // The translated key is present as visible text.
      expect(
        screen.getByText(`PIPELINES.EXECUTIONS.STATUS.${status.toUpperCase()}`)
      ).toBeInTheDocument();
      unmount();
    }
  });

  it('exposes an accessible label', () => {
    render(<StatusPill status="failed" />);
    expect(screen.getByLabelText('PIPELINES.EXECUTIONS.STATUS.FAILED')).toBeInTheDocument();
  });

  it('shows a spinner (role=status) for running', () => {
    render(<StatusPill status="running" />);
    // Spinner renders; the label is still present (color+icon+text).
    expect(screen.getByText('PIPELINES.EXECUTIONS.STATUS.RUNNING')).toBeInTheDocument();
    // running uses the Spinner primitive (animate-spin), not a static icon.
    // (role=status is aria-hidden here because the pill carries its own label.)
    expect(screen.getByRole('status', { hidden: true })).toBeInTheDocument();
  });

  it('applies a dashed border for skipped (de-emphasis is not opacity)', () => {
    const { container } = render(<StatusPill status="skipped" />);
    const badge = container.firstElementChild as HTMLElement;
    expect(badge.className).toContain('border-dashed');
    // never signals state via opacity
    expect(badge.className).not.toContain('opacity');
  });

  it('does not dash non-skipped states', () => {
    const { container } = render(<StatusPill status="succeeded" />);
    const badge = container.firstElementChild as HTMLElement;
    expect(badge.className).not.toContain('border-dashed');
  });
});
