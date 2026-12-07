/**
 * PlaybackCoverageBadge — Unit Tests.
 *
 * Covers the rendered contract the pure model cannot: that every state ships
 * TEXT (never color-only), that a just-ended `partial` run reads as
 * "verifying" with a self-explaining hint, and that the verified-through
 * tooltip is a LOCALIZED datetime rather than a raw ISO string (the badge used
 * to leak `2026-08-10T19:25:39.239000Z` into a user-facing title).
 */

import { render, screen } from '@testing-library/react';
import { describe, it, expect, vi } from 'vitest';
import { PlaybackCoverageBadge } from '../PlaybackCoverageBadge';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    // Echo the key, and append interpolated values so we can assert on them.
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key}:${Object.values(vars).join(',')}` : key,
  }),
}));

const VERIFIED_THROUGH = '2026-08-10T19:25:39.239000Z';

describe('PlaybackCoverageBadge', () => {
  it('renders text for a verified run, not color alone', () => {
    render(<PlaybackCoverageBadge playback={{ coverage: 'complete' }} terminal />);
    expect(screen.getByText('PIPELINES.PLAYBACK.COVERAGE.COMPLETE')).toBeInTheDocument();
  });

  it('renders a just-ended partial run as verifying, with an explaining hint', () => {
    render(
      <PlaybackCoverageBadge
        playback={{ coverage: 'partial', verifiedThroughAt: VERIFIED_THROUGH }}
        terminal
        endedAt={new Date().toISOString()}
      />
    );

    const badge = screen.getByLabelText('PIPELINES.PLAYBACK.COVERAGE.VERIFYING');
    expect(badge).toBeInTheDocument();
    // The hint wins over verified-through: "verifying" must explain itself.
    expect(badge).toHaveAttribute('title', 'PIPELINES.PLAYBACK.COVERAGE.VERIFYING_HINT');
  });

  it('renders an aged partial run as partial (the sweep has had its chance)', () => {
    render(
      <PlaybackCoverageBadge
        playback={{ coverage: 'partial', verifiedThroughAt: VERIFIED_THROUGH }}
        terminal
        endedAt={new Date(Date.now() - 60 * 60 * 1000).toISOString()}
      />
    );
    expect(screen.getByText('PIPELINES.PLAYBACK.COVERAGE.PARTIAL')).toBeInTheDocument();
  });

  it('formats verifiedThroughAt for the viewer instead of leaking the raw ISO string', () => {
    render(
      <PlaybackCoverageBadge
        playback={{ coverage: 'complete', verifiedThroughAt: VERIFIED_THROUGH }}
        terminal
      />
    );

    const title =
      screen.getByLabelText('PIPELINES.PLAYBACK.COVERAGE.COMPLETE').getAttribute('title') ?? '';
    expect(title).toContain('PIPELINES.PLAYBACK.COVERAGE.VERIFIED_THROUGH');
    expect(title).not.toContain(VERIFIED_THROUGH);
    expect(title).not.toContain('T19:25:39');
    // A real formatted date, e.g. "Aug 10, 2026, 12:25 PM" in the test locale.
    expect(title).toMatch(/\d{4}/);
  });

  it('falls back to the label when there is nothing verified to report', () => {
    render(<PlaybackCoverageBadge playback={null} terminal />);
    const badge = screen.getByLabelText('PIPELINES.PLAYBACK.COVERAGE.UNVERIFIED');
    expect(badge).toHaveAttribute('title', 'PIPELINES.PLAYBACK.COVERAGE.UNVERIFIED');
  });
});
