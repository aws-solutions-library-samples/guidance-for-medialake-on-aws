/**
 * NodeUpdateBadge — the per-node canvas nudge + bump action.
 *
 * Pins: renders only on a nudge, and a press applies the confirmed plan for every
 * step of the type (the plan and the confirm are covered in versionUpdate.test.tsx).
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { UpdateAvailability } from '@/shared/api/updateAvailability';

import { NodeUpdateBadge } from '../NodeUpdateBadge';

const applyPanelCommit = vi.hoisted(() => vi.fn());
const confirmUpdate = vi.hoisted(() => vi.fn());

vi.mock('../../store', () => ({
  useWorkflowActions: () => ({ applyPanelCommit }),
  useWorkflowStore: (select: (s: unknown) => unknown) =>
    select({ nodes: [{ id: 'n1', data: { nodeId: 'embed' } }] }),
}));

vi.mock('../../hooks/useNodeVersionUpdate', () => ({
  useNodeVersionUpdate: () => confirmUpdate,
}));

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) => {
      const parts = [key];
      if (opts?.version) parts.push(String(opts.version));
      if (opts?.summary) parts.push(String(opts.summary));
      return parts.join(':');
    },
  }),
}));

vi.mock('@/shared/components/ui/primitives', () => ({
  // Render children directly so the button is queryable.
  Tooltip: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));

const UPDATE: UpdateAvailability = {
  state: 'update_available',
  currentVersion: '1.0.0',
  latestVersion: '1.4.0',
  hasBreakingChanges: false,
  remedy: { kind: 'node_version_bump', suggestedVersion: '1.4.0' },
};

const BREAKING: UpdateAvailability = {
  ...UPDATE,
  latestVersion: '2.0.0',
  hasBreakingChanges: true,
  remedy: { kind: 'node_version_bump', suggestedVersion: '2.0.0' },
};

describe('NodeUpdateBadge', () => {
  beforeEach(() => {
    applyPanelCommit.mockReset();
    confirmUpdate.mockReset();
  });
  afterEach(() => vi.restoreAllMocks());

  it('renders nothing without a nudge', () => {
    const { container } = render(<NodeUpdateBadge instanceId="n1" update={undefined} />);
    expect(container).toBeEmptyDOMElement();
  });

  it('renders nothing for a plain current answer', () => {
    const { container } = render(
      <NodeUpdateBadge instanceId="n1" update={{ state: 'current', currentVersion: '1.0.0' }} />
    );
    expect(container).toBeEmptyDOMElement();
  });

  it('applies the confirmed plan for every step of the type in one commit', async () => {
    const commit = { id: 'n1', versionUpdates: [] };
    confirmUpdate.mockResolvedValue({ plan: { commit } });
    render(<NodeUpdateBadge instanceId="n1" update={BREAKING} />);
    fireEvent.click(screen.getByRole('button'));
    await waitFor(() => expect(applyPanelCommit).toHaveBeenCalledWith(commit));
    expect(confirmUpdate).toHaveBeenCalledWith('embed', '2.0.0');
  });

  it('applies nothing when the update is declined', async () => {
    confirmUpdate.mockResolvedValue(null);
    render(<NodeUpdateBadge instanceId="n1" update={UPDATE} />);
    fireEvent.click(screen.getByRole('button'));
    await waitFor(() => expect(confirmUpdate).toHaveBeenCalledWith('embed', '1.4.0'));
    expect(applyPanelCommit).not.toHaveBeenCalled();
  });

  it('renders a deprecated badge for a deprecated-but-current node', () => {
    render(
      <NodeUpdateBadge
        instanceId="n1"
        update={{
          state: 'current',
          currentVersion: '2.0.0',
          deprecated: true,
          remedy: { kind: 'node_version_bump', suggestedVersion: '2.0.0' },
        }}
      />
    );
    expect(screen.getByRole('button')).toHaveAttribute('data-node-update-badge', 'deprecated');
  });
});
