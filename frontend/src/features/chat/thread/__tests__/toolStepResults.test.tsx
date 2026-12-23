/**
 * A step's "N results" link. It shows only when the host gave the thread a place for results
 * (`StepResultsContext`) and that place has results for this call; it calls the host's opener.
 * Console's panel and the full-page chat give no context, so no step there has the link.
 */
import type { ComponentProps } from 'react';
import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@assistant-ui/react', () => ({
  useAuiState: (select: (s: unknown) => unknown) => select({ thread: { messages: [] } }),
}));
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, o?: Record<string, unknown>) =>
      String(o?.defaultValue ?? key).replace(/\{\{(\w+)\}\}/g, (_m, name) => String(o?.[name])),
  }),
}));
vi.mock('../../runtime/ChatAssetCard', () => ({
  ChatAssetCard: () => null,
  assetIdsIn: () => ['a1', 'a2', 'a3'],
}));
vi.mock('../../runtime/toolConfirm', () => ({ usePendingConfirm: () => undefined }));
vi.mock('@/features/search/graph', () => ({
  GraphResultView: () => null,
  graphResultFrom: () => null,
}));

import { ToolStep } from '../ToolStep';
import { StepResultsContext } from '../stepResults';

const step = (over: Record<string, unknown> = {}) =>
  ({
    toolName: 'medialake-api___search_assets',
    toolCallId: 'c1',
    args: { q: 'harbour' },
    argsText: '{"q":"harbour"}',
    result: { items: [] },
    status: { type: 'complete' },
    ...over,
  }) as unknown as ComponentProps<typeof ToolStep>;

describe('ToolStep results link', () => {
  it('shows "N results" for a call the host has results for, and calls the host', async () => {
    const open = vi.fn();
    const opener = vi.fn((id: string) => (id === 'c1' ? open : undefined));
    render(
      <StepResultsContext.Provider value={{ opener }}>
        <ToolStep {...step()} />
      </StepResultsContext.Provider>
    );
    await userEvent.click(screen.getByRole('button', { name: '3 results' }));
    expect(open).toHaveBeenCalledTimes(1);
    expect(opener).toHaveBeenCalledWith('c1');
  });

  it('shows no link for a call the host has no results for', () => {
    render(
      <StepResultsContext.Provider value={{ opener: () => undefined }}>
        <ToolStep {...step()} />
      </StepResultsContext.Provider>
    );
    expect(screen.queryByRole('button', { name: /results/ })).toBeNull();
  });

  it('shows no link without a host (Console, the full-page chat)', () => {
    render(<ToolStep {...step()} />);
    expect(screen.queryByRole('button', { name: /results/ })).toBeNull();
  });

  it('shows no link while the step runs or after it failed', () => {
    const provider = { opener: () => () => undefined };
    const { rerender } = render(
      <StepResultsContext.Provider value={provider}>
        <ToolStep {...step({ status: { type: 'running' } })} />
      </StepResultsContext.Provider>
    );
    expect(screen.queryByRole('button', { name: /results/ })).toBeNull();
    rerender(
      <StepResultsContext.Provider value={provider}>
        <ToolStep {...step({ isError: true })} />
      </StepResultsContext.Provider>
    );
    expect(screen.queryByRole('button', { name: /results/ })).toBeNull();
  });
});
