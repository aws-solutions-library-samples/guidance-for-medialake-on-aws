import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) =>
      opts ? `${key}:${JSON.stringify(opts)}` : key,
  }),
}));
vi.mock('@/shared/components/editor', () => ({
  CodeEditor: ({ value }: { value: string }) => <pre data-testid="code">{value}</pre>,
}));

import { CallsRenderer, callFailed } from '../CallsRenderer';
import type { StepDocument } from '../../api/executions';

const doc = (inline: unknown): StepDocument => ({
  role: 'calls',
  label: 'Calls',
  kind: 'structured',
  uri: 's3://b/k/calls.json',
  contentType: 'application/json',
  sizeBytes: 10,
  inline,
});

const CALLS = {
  schema: 'medialake.calls/1',
  count: 3,
  omitted: 0,
  calls: [
    {
      kind: 'models',
      target: 'https://models/v1/invoke',
      operation: 'POST /v1/invoke',
      status: 200,
      duration_ms: 1234,
      request: { body: { model: 'fal/fal-ai/wizper' } },
      response: { body: { data: { jobId: 'j1' } } },
    },
    {
      kind: 'aws',
      target: 'mediaconvert (us-east-1)',
      operation: 'CreateJob',
      status: 400,
      duration_ms: 80,
      error: 'BadRequest: nope',
    },
    {
      kind: 'http',
      target: 'https://x',
      operation: 'GET',
      status: null,
      error: 'ConnectionError: refused',
    },
  ],
};

describe('CallsRenderer', () => {
  it('lists one row per call with its operation, status and duration', () => {
    render(<CallsRenderer document={doc(CALLS)} />);
    const rows = screen.getAllByTestId('call-row');
    expect(rows).toHaveLength(3);
    expect(rows[0]).toHaveTextContent('POST /v1/invoke');
    expect(rows[0]).toHaveTextContent('200');
    expect(rows[0]).toHaveTextContent('1.2 s');
    expect(screen.getByText(/SUMMARY/)).toHaveTextContent('"count":3,"failed":2');
  });

  it('marks failed calls: an error, or a 4xx/5xx', () => {
    render(<CallsRenderer document={doc(CALLS)} />);
    const rows = screen.getAllByTestId('call-row');
    expect(rows.map((r) => r.dataset.failed === 'true')).toEqual([false, true, true]);
    expect(callFailed({ kind: 'http', target: '', operation: '', status: 503 })).toBe(true);
    expect(callFailed({ kind: 'http', target: '', operation: '', status: 204 })).toBe(false);
  });

  it('opens a row to its request, response and error', async () => {
    render(<CallsRenderer document={doc(CALLS)} />);
    const user = userEvent.setup();
    const [first, second] = screen.getAllByTestId('call-row');
    await user.click(within(first).getByRole('button'));
    const code = within(first)
      .getAllByTestId('code')
      .map((c) => c.textContent);
    expect(code[0]).toContain('fal/fal-ai/wizper');
    expect(code[1]).toContain('j1');
    await user.click(within(second).getByRole('button'));
    expect(within(second).getByText('BadRequest: nope')).toBeInTheDocument();
  });

  it('says how many calls were not recorded', () => {
    render(<CallsRenderer document={doc({ ...CALLS, omitted: 7 })} />);
    expect(screen.getByTestId('calls-omitted')).toHaveTextContent('"count":7');
  });

  it('falls back to the generic view for anything that is not a calls document', () => {
    render(<CallsRenderer document={doc({ something: 'else' })} />);
    expect(screen.queryByTestId('calls-renderer')).not.toBeInTheDocument();
    expect(screen.getByTestId('document-renderer')).toBeInTheDocument();
  });
});
