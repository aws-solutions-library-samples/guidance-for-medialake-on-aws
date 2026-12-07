/**
 * UpdateAvailabilityChip — the shared version-status chip.
 *
 * Pins the "absence is the signal" contract: the chip renders only when the
 * answer nudges, and never for `current`/`no_lineage`. These are the ACs every
 * consuming surface (pipelines list, canvas, prompts, schemas) relies on.
 */
import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

import type { UpdateAvailability } from '@/shared/api/updateAvailability';

import { UpdateAvailabilityChip } from '../UpdateAvailabilityChip';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) =>
      opts?.version ? `${key}:${String(opts.version)}` : key,
  }),
}));

function renderChip(item: UpdateAvailability | undefined, surface: 'row' | 'detail' = 'row') {
  return render(<UpdateAvailabilityChip item={item} surface={surface} />);
}

describe('UpdateAvailabilityChip', () => {
  it('renders nothing for undefined', () => {
    const { container } = renderChip(undefined);
    expect(container).toBeEmptyDOMElement();
  });

  it('renders nothing for current', () => {
    const { container } = renderChip({ state: 'current', currentVersion: '1.0.0' });
    expect(container).toBeEmptyDOMElement();
  });

  it('renders nothing for no_lineage', () => {
    const { container } = renderChip({ state: 'no_lineage' });
    expect(container).toBeEmptyDOMElement();
  });

  it('renders nothing for update_available with no latestVersion (incoherent)', () => {
    const { container } = renderChip({ state: 'update_available' });
    expect(container).toBeEmptyDOMElement();
  });

  it('renders the nudge for update_available with a target', () => {
    renderChip({ state: 'update_available', currentVersion: '1.0.0', latestVersion: '1.4.0' });
    expect(
      screen.getByText('common:UPDATE_AVAILABILITY.UPDATE_AVAILABLE:1.4.0')
    ).toBeInTheDocument();
  });

  it('shows a breaking marker when hasBreakingChanges', () => {
    renderChip({
      state: 'update_available',
      currentVersion: '1.0.0',
      latestVersion: '2.0.0',
      hasBreakingChanges: true,
    });
    expect(screen.getByText(/UPDATE_AVAILABILITY.BREAKING/)).toBeInTheDocument();
  });

  it('renders a deprecated chip when a deprecated source has a suggested target', () => {
    renderChip({
      state: 'current',
      currentVersion: '1.0.0',
      deprecated: true,
      remedy: { kind: 'node_version_bump', suggestedVersion: '2.0.0' },
    });
    expect(screen.getByText('common:UPDATE_AVAILABILITY.DEPRECATED')).toBeInTheDocument();
  });

  it('wraps the chip via renderLink only on the detail surface', () => {
    const item: UpdateAvailability = {
      state: 'update_available',
      currentVersion: '1.0.0',
      latestVersion: '1.4.0',
      remedy: { kind: 'template_update', sourceJobId: 'job-1' },
    };
    render(
      <UpdateAvailabilityChip
        item={item}
        surface="detail"
        renderLink={(chip) => <a href="/x">{chip}</a>}
      />
    );
    expect(screen.getByRole('link')).toBeInTheDocument();
  });
});
