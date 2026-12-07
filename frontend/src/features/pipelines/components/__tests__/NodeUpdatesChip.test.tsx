/**
 * NodeUpdatesChip — the "N node updates available" aggregate.
 *
 * Pins the count contract: nothing at zero (absence is the signal), a label at
 * one or more.
 */
import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import { NodeUpdatesChip } from '../NodeUpdatesChip';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) =>
      opts?.count !== undefined ? `${key}:${String(opts.count)}` : key,
  }),
}));

describe('NodeUpdatesChip', () => {
  it('renders nothing at zero', () => {
    const { container } = render(<NodeUpdatesChip count={0} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('renders nothing for a negative count (defensive)', () => {
    const { container } = render(<NodeUpdatesChip count={-1} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('renders the count label when one or more', () => {
    render(<NodeUpdatesChip count={3} />);
    expect(
      screen.getByText('common:UPDATE_AVAILABILITY.NODE_UPDATES_AVAILABLE:3')
    ).toBeInTheDocument();
  });
});
