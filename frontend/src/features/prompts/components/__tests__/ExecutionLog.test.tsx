/**
 * ExecutionLog — Component Tests.
 *
 * The log exists because the rollups above it average away the things a prompt
 * owner needs: which version ran, what called it, which call failed, and what was
 * sent. So the cases are: those columns are present, a row opens the prompt it
 * sent, a row with no stored prompt says so, and an empty log distinguishes "never
 * ran" from "the records aged out".
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, cleanup, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key} ${Object.values(vars).join(' ')}` : key,
    currentLanguage: 'en',
  }),
}));

let executionsResult: { data: unknown; isLoading: boolean };
vi.mock('../../api/provenance', () => ({
  usePromptExecutions: () => executionsResult,
  // The panel is rendered on row click; stub its data plane too.
  usePromptNameHistory: () => ({ data: undefined, isLoading: false, isError: false }),
  usePromptExecution: () => ({ data: undefined, isLoading: false }),
  usePromptExecutionsForRun: () => ({ data: undefined, isLoading: false }),
  useRecompilePrompt: () => ({
    data: undefined,
    isPending: false,
    isError: false,
    mutate: vi.fn(),
  }),
}));
vi.mock('@/hooks/useResizable', () => ({
  useResizable: () => ({ width: 520, isResizing: false, resizeHandleProps: {} }),
}));
vi.mock('@/hooks/useKeyboard', () => ({ useKeyboard: () => {} }));
vi.mock('@tanstack/react-router', () => ({
  Link: ({ children }: { children: React.ReactNode }) => <a href="#">{children}</a>,
}));
vi.mock('@/features/asset-detail/utils/metadata-formatters', () => ({
  formatDateTime: (v: string) => v,
}));

import { ExecutionLog } from '../ExecutionLog';

const row = (over: Record<string, unknown> = {}) => ({
  executionId: 'inv-1',
  promptId: 'image-topic-summary',
  promptVersion: 1,
  alias: 'latest',
  status: 'success',
  modelId: 'anthropic.claude-sonnet-4-5',
  modelProvider: 'bedrock',
  latencyMs: 6614,
  executedAt: '2026-09-17T21:26:06.966Z',
  nodeId: 'analyze-image',
  usage: { promptTokens: 2200, completionTokens: 93, totalTokens: 2293 },
  compiledPrompt: {
    messages: [{ role: 'system', parts: [{ type: 'text', text: 'You are a visual analyst.' }] }],
    hash: 'b'.repeat(64),
    truncated: false,
  },
  ...over,
});

describe('ExecutionLog', () => {
  beforeEach(() => {
    executionsResult = { data: { items: [row()] }, isLoading: false };
  });
  afterEach(cleanup);

  it('lists the version, model, tokens, latency and caller of each invocation', () => {
    render(<ExecutionLog promptRef="image-topic-summary" />);
    const log = screen.getByTestId('prompt-execution-log');
    expect(log).toHaveTextContent('v1');
    expect(log).toHaveTextContent('latest');
    expect(log).toHaveTextContent('anthropic.claude-sonnet-4-5');
    expect(log).toHaveTextContent('2,293');
    expect(log).toHaveTextContent('6,614');
    expect(log).toHaveTextContent('analyze-image');
  });

  it('opens the prompt that was sent when a row is selected', async () => {
    render(<ExecutionLog promptRef="image-topic-summary" />);
    await userEvent.click(screen.getByText('anthropic.claude-sonnet-4-5'));
    await waitFor(() => expect(screen.getByRole('dialog')).toBeInTheDocument());
    // The row is handed over directly, so the as-sent prompt renders without a
    // second fetch (both lookup hooks are stubbed to return nothing).
    expect(screen.getByTestId('compiled-messages')).toHaveTextContent('You are a visual analyst.');
  });

  it('marks an invocation whose prompt was never stored', () => {
    executionsResult = { data: { items: [row({ compiledPrompt: undefined })] }, isLoading: false };
    render(<ExecutionLog promptRef="image-topic-summary" />);
    expect(screen.getByText('EXECUTIONS.NOT_STORED')).toBeInTheDocument();
  });

  it('offers the prompt of an offloaded invocation, fetched by id', () => {
    executionsResult = {
      data: { items: [row({ compiledPrompt: undefined, payloadRef: 's3://b/prompts/x.json' })] },
      isLoading: false,
    };
    render(<ExecutionLog promptRef="image-topic-summary" />);
    expect(screen.queryByText('EXECUTIONS.NOT_STORED')).not.toBeInTheDocument();
    expect(screen.getByText('EXECUTIONS.VIEW')).toBeInTheDocument();
  });

  it('flags a failed invocation rather than burying it', () => {
    executionsResult = {
      data: { items: [row({ status: 'error', executionId: 'inv-2' })] },
      isLoading: false,
    };
    render(<ExecutionLog promptRef="image-topic-summary" />);
    expect(screen.getByText('error')).toBeInTheDocument();
  });

  it('explains an empty log instead of implying the prompt never ran', () => {
    executionsResult = { data: { items: [] }, isLoading: false };
    render(<ExecutionLog promptRef="image-topic-summary" />);
    expect(screen.getByTestId('executions-empty')).toBeInTheDocument();
  });

  it('carries no cost column — money lives on the AI Models page', () => {
    render(<ExecutionLog promptRef="image-topic-summary" />);
    const log = screen.getByTestId('prompt-execution-log');
    expect(log.textContent).not.toMatch(/cost|USD|\$/i);
  });
});
