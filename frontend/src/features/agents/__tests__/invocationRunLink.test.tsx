/**
 * one Fabric run is one invocation, keyed by the run id,
 * so every invocation row opens its run page.
 */
import { describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';

vi.mock('@tanstack/react-router', () => ({
  Link: ({
    to,
    params,
    children,
  }: {
    to: string;
    params: Record<string, string>;
    children: unknown;
  }) => <a href={to.replace('$runId', params.runId)}>{children as never}</a>,
}));

import { buildInvocationColumns } from '../components/invocations-columns';
import type { InvocationRow } from '../types';

const t = ((key: string) => key) as never;

describe('invocation columns', () => {
  it('opens the run behind each invocation', () => {
    const columns = buildInvocationColumns(t);
    const run = columns.find((c) => c.id === 'run');
    expect(run).toBeDefined();
    const row = { original: { invocationId: 'run_abc', agentId: 'a-1' } as InvocationRow };
    const Cell = run!.cell as (ctx: { row: typeof row }) => React.ReactElement;
    render(<Cell row={row} />);
    expect(screen.getByRole('link', { name: 'run_abc' }).getAttribute('href')).toBe(
      '/workflows/agents/runs/run_abc'
    );
  });
});
