/**
 * Run detail and RunStepInspector, in each state.
 * The axe scan of the run detail runs in `pnpm test:a11y`.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

const getMock = vi.fn();
vi.mock('@/shared/api', () => ({ api: { get: (...a: unknown[]) => getMock(...a) } }));
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (_k: string, o?: Record<string, unknown>) =>
      String(o?.defaultValue ?? _k).replace(/\{\{(\w+)\}\}/g, (_m, n) => String(o?.[n] ?? '')),
  }),
}));

import { RunDetailPage } from '../components/RunDetailPage';
import { RunStepInspector } from '../components/RunStepInspector';

const wrap = (ui: React.ReactNode) =>
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      {ui}
    </QueryClientProvider>
  );

const httpError = (status: number) => Object.assign(new Error(`HTTP ${status}`), { status });
const DOCS = 'agents/runs/run-1/steps/c-1/documents';

function routes(map: Record<string, unknown>) {
  getMock.mockImplementation(async (url: string) => {
    const hit = map[url];
    if (hit instanceof Error) throw hit;
    if (hit === undefined) throw httpError(404);
    return { data: hit };
  });
}

const run = {
  id: 'run-1',
  kind: 'chat',
  status: 'completed',
  terminalReason: null,
  modelProfileId: 'sonnet-5-5',
  usageSummary: { inputTokens: 1000, outputTokens: 200, cost: 0.0123, currency: 'USD' },
};
const events = {
  items: [
    { sequence: 0, type: 'RunStarted', payload: {} },
    {
      sequence: 1,
      type: 'ToolInvocationStarted',
      payload: { toolCallId: 'c-1', toolName: 'get_asset' },
    },
    { sequence: 2, type: 'RunCompleted', payload: {} },
  ],
};
const doc = (over: Record<string, unknown> = {}) => ({
  kind: 'arguments',
  recorded: true,
  retained: true,
  content: '{"asset_id":"a-1"}',
  ...over,
});

describe('RunDetailPage', () => {
  beforeEach(() => {
    getMock.mockReset();
  });

  it('shows the header, the timeline and a step inspector', async () => {
    routes({
      'agents/runs/run-1': run,
      'agents/runs/run-1/events': events,
      [DOCS]: {
        runId: 'run-1',
        stepId: 'c-1',
        retained: true,
        documents: [doc(), doc({ kind: 'result', content: '{"name":"x"}' })],
      },
    });
    wrap(<RunDetailPage runId="run-1" />);

    expect(await screen.findByText('1000 in, 200 out')).toBeInTheDocument();
    expect(screen.getByText('0.0123 USD')).toBeInTheDocument();
    await userEvent.click(await screen.findByRole('button', { name: 'get_asset' }));
    expect(await screen.findByRole('tab', { name: 'Arguments' })).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: 'Result' })).toBeInTheDocument();
    expect(screen.queryByRole('tab', { name: 'Error' })).not.toBeInTheDocument();
    expect(getMock).toHaveBeenCalledWith('agents/runs/run-1/events', {
      searchParams: { fromSequence: '0', pageSize: '100' },
    });
  });

  it('says a run the caller may not see is unavailable', async () => {
    routes({ 'agents/runs/run-1': httpError(404) });
    wrap(<RunDetailPage runId="run-1" />);
    expect(await screen.findByText("This run isn't available to you.")).toBeInTheDocument();
  });
});

describe('RunStepInspector', () => {
  beforeEach(() => {
    getMock.mockReset();
  });

  it('hides the content tabs on 403', async () => {
    routes({ [DOCS]: httpError(403) });
    wrap(<RunStepInspector runId="run-1" stepId="c-1" />);
    expect(await screen.findByText("You can't see this step's content.")).toBeInTheDocument();
    expect(screen.queryByRole('tab')).not.toBeInTheDocument();
  });

  it('shows a document recorded with the switch off as not recorded', async () => {
    routes({
      [DOCS]: {
        runId: 'run-1',
        stepId: 'c-1',
        retained: true,
        documents: [doc({ recorded: false, content: null })],
      },
    });
    wrap(<RunStepInspector runId="run-1" stepId="c-1" />);
    expect(await screen.findByText('not recorded')).toBeInTheDocument();
  });

  it('shows an expired run as expired, with no tabs', async () => {
    routes({ [DOCS]: { runId: 'run-1', stepId: 'c-1', retained: false, documents: [] } });
    wrap(<RunStepInspector runId="run-1" stepId="c-1" />);
    expect(await screen.findByText('This content has expired.')).toBeInTheDocument();
    expect(screen.queryByRole('tab')).not.toBeInTheDocument();
  });

  it('shows an expired document inside its tab', async () => {
    routes({
      [DOCS]: {
        runId: 'run-1',
        stepId: 'c-1',
        retained: true,
        documents: [doc({ retained: false, content: null })],
      },
    });
    wrap(<RunStepInspector runId="run-1" stepId="c-1" />);
    expect(await screen.findByText('expired')).toBeInTheDocument();
  });

  it("says content wasn't recorded when the step has no documents", async () => {
    routes({ [DOCS]: { runId: 'run-1', stepId: 'c-1', retained: true, documents: [] } });
    wrap(<RunStepInspector runId="run-1" stepId="c-1" />);
    expect(await screen.findByText("Content wasn't recorded.")).toBeInTheDocument();
  });

  it('pretty-prints inline JSON and lets the keyboard reach the tabs', async () => {
    routes({
      [DOCS]: {
        runId: 'run-1',
        stepId: 'c-1',
        retained: true,
        documents: [doc(), doc({ kind: 'error', content: 'boom' })],
      },
    });
    wrap(<RunStepInspector runId="run-1" stepId="c-1" />);
    await screen.findByRole('tab', { name: 'Arguments' });
    expect(screen.getByText(/"asset_id": "a-1"/)).toBeInTheDocument();
    await userEvent.tab();
    expect(screen.getByRole('tab', { name: 'Arguments' })).toHaveFocus();
    await userEvent.keyboard('{ArrowRight}');
    await waitFor(() =>
      expect(screen.getByRole('tab', { name: 'Error' })).toHaveAttribute('aria-selected', 'true')
    );
  });
});
