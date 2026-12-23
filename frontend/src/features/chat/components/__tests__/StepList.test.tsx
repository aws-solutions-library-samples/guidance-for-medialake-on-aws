/**
 * The step list (the body of a turn's fold) and its delegation rows. The summary line and
 * its toggle belong to TurnShell (`thread/__tests__/turnShell.test.tsx`). The axe scan of
 * the thread runs in `pnpm test:a11y`.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';

let state: { message: { parts: unknown[]; status: { type: string } } };
let fold = { open: true };

vi.mock('@assistant-ui/react', () => ({
  useAuiState: (select: (s: typeof state) => unknown) => select(state),
}));
vi.mock('../../thread/TurnShell', () => ({
  useTurnFold: () => fold,
}));
vi.mock('@tanstack/react-router', () => ({
  Link: ({ children, params }: { children: React.ReactNode; params: { runId: string } }) => (
    <a href={`/workflows/agents/runs/${params.runId}`}>{children}</a>
  ),
}));
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (k: string, o?: Record<string, unknown>) =>
      o && 'count' in o
        ? `${k}:${String(o.count)}`
        : o && 'capability' in o
          ? `${k}:${String(o.capability)}`
          : k,
  }),
}));

import { StepList } from '../StepList';
import { DelegationStep } from '../DelegationStep';
import { delegationView, isDelegationTool, summarizeSteps } from '../../utils/steps';

const tool = (status: string, isError = false) => ({
  type: 'tool-call',
  status: { type: status },
  isError,
});

beforeEach(() => {
  state = { message: { parts: [], status: { type: 'complete' } } };
  fold = { open: true };
});

describe('summarizeSteps', () => {
  it('counts tool steps, running and failed', () => {
    expect(
      summarizeSteps([tool('complete'), tool('running'), tool('complete', true), { type: 'text' }])
    ).toEqual({ count: 3, running: true, failed: 1 });
  });
});

describe('StepList', () => {
  it('shows its steps while the turn is open and hides them, mounted, when folded', () => {
    state.message.parts = [tool('complete'), tool('complete')];
    const { rerender } = render(
      <StepList startIndex={0} endIndex={1}>
        <p>step body</p>
      </StepList>
    );
    expect(screen.getByText('step body')).toBeVisible();

    fold = { open: false };
    rerender(
      <StepList startIndex={0} endIndex={1}>
        <p>step body</p>
      </StepList>
    );
    // Hidden, not removed: an approval or delegation row keeps its state.
    expect(screen.getByText('step body')).toBeInTheDocument();
    expect(screen.getByText('step body')).not.toBeVisible();
  });

  it('keeps a graph search result in view when the turn folds', () => {
    const graph = {
      status: 'ok',
      entities: [],
      groups: [],
      assets: [],
      segments: [],
      totals: { assets: 2, segments: 0 },
      explain: ['Found Edmund Calloway (person).'],
      truncated: false,
    };
    state.message.parts = [
      tool('complete'),
      { ...tool('complete'), toolName: 'medialake-api___search_graph', result: { data: graph } },
    ];
    fold = { open: false };
    const { rerender } = render(
      <StepList startIndex={0} endIndex={1}>
        <p>step body</p>
      </StepList>
    );
    expect(screen.getByTestId('graph-result')).toBeTruthy();
    fold = { open: true };
    rerender(
      <StepList startIndex={0} endIndex={1}>
        <p>step body</p>
      </StepList>
    );
    // Open: the step rows carry it instead, so it is not shown twice.
    expect(screen.queryByTestId('graph-result')).toBeNull();
  });
});

describe('delegation rows', () => {
  it('recognises the two gateway tools', () => {
    expect(isDelegationTool('medialake-api___delegate_to_capability')).toBe(true);
    expect(isDelegationTool('get_delegation_result')).toBe(true);
    expect(isDelegationTool('medialake-api___search_assets')).toBe(false);
  });

  it('reads the child run from the result envelope', () => {
    expect(
      delegationView(
        { capability: 'tagging' },
        JSON.stringify({ data: { childRunId: 'run_c', status: 'started' } })
      )
    ).toEqual({ capability: 'tagging', childRunId: 'run_c', status: 'started' });
    expect(delegationView('{bad', 'not json')).toEqual({});
  });

  it('links to the child run', () => {
    render(
      <DelegationStep
        toolName="medialake-api___delegate_to_capability"
        args={{ capability: 'tagging' }}
        result={{ data: { childRunId: 'run_c', status: 'awaiting-approval' } }}
        running={false}
      />
    );
    expect(screen.getByText('chat:STEPS.DELEGATED:tagging')).toBeTruthy();
    expect(screen.getByText(/chat:STEPS.CHILD_AWAITING_APPROVAL/)).toBeTruthy();
    expect(screen.getByRole('link').getAttribute('href')).toBe('/workflows/agents/runs/run_c');
  });
});
