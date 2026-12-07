/**
 * ExecutionErrorMessage — Unit Tests.
 *
 * The contract under test is the ranking, not the parsing (that lives in
 * executionErrorModel.test.ts): the sentence is visible without interaction, and
 * the stack trace and the full payload are present but collapsed. Both halves of
 * that matter — showing the blob was the original bug, and hiding the stack
 * outright would remove the only thing that localizes a failure in node code.
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) =>
      opts ? `${key}:${JSON.stringify(opts)}` : key,
  }),
}));

// Monaco is ~2.7 MB and lazy; what matters here is the text handed to it.
vi.mock('@/shared/components/editor', () => ({
  CodeEditor: (props: { value: string; language?: string; readOnly?: boolean }) => (
    <div
      data-testid="code-editor"
      data-language={props.language}
      data-readonly={String(props.readOnly)}
    >
      {props.value}
    </div>
  ),
}));

const toastSuccess = vi.fn();
vi.mock('@/shared/toast', () => ({
  toast: {
    success: (...args: unknown[]) => toastSuccess(...args),
    error: vi.fn(),
  },
}));

import { ExecutionErrorMessage, OUTCOME_TABLE_VISIBLE_ROWS } from '../ExecutionErrorMessage';

const PYTHON_CAUSE = JSON.stringify({
  errorMessage: "normalize-partition: no list at sourcePath='analysis' listPath='segments'",
  errorType: 'NodePermanentError',
  requestId: '7f7834c6-dacb-488f-a6b4-1a2b5e8de288',
  stackTrace: [
    '  File "/opt/python/node_middleware/decorator.py", line 1558, in wrapper\n    _raise_contract_error(error_class, cause)\n',
  ],
});

describe('ExecutionErrorMessage', () => {
  it('shows only the sentence up front, not the payload', () => {
    render(<ExecutionErrorMessage raw={PYTHON_CAUSE} outerErrorType="NodePermanentError" />);
    expect(screen.getByTestId('error-headline')).toHaveTextContent(
      "normalize-partition: no list at sourcePath='analysis' listPath='segments'"
    );
    expect(screen.getByTestId('error-headline')).not.toHaveTextContent('stackTrace');
    expect(screen.queryByTestId('error-payload')).not.toBeInTheDocument();
    expect(screen.queryByTestId('error-stack')).not.toBeInTheDocument();
  });

  it('surfaces the request id so the run can be found in the logs', () => {
    render(<ExecutionErrorMessage raw={PYTHON_CAUSE} />);
    expect(screen.getByTestId('error-request-id')).toHaveTextContent(
      '7f7834c6-dacb-488f-a6b4-1a2b5e8de288'
    );
  });

  it('expands the stack trace as plain text lines on request', async () => {
    render(<ExecutionErrorMessage raw={PYTHON_CAUSE} />);
    // The one array entry holds two source lines, so the label counts 2.
    expect(screen.getByTestId('error-stack-toggle')).toHaveTextContent('"count":2');

    await userEvent.click(screen.getByTestId('error-stack-toggle'));
    const stack = screen.getByTestId('error-stack');
    expect(stack).toHaveTextContent('line 1558, in wrapper');
    expect(stack.textContent).not.toContain('\\n');
  });

  it('renders the full payload through the shared read-only JSON editor', async () => {
    render(<ExecutionErrorMessage raw={PYTHON_CAUSE} />);
    await userEvent.click(screen.getByTestId('error-payload-toggle'));

    const editor = screen.getByTestId('code-editor');
    expect(editor).toHaveAttribute('data-language', 'json');
    expect(editor).toHaveAttribute('data-readonly', 'true');
    expect(editor).toHaveTextContent('"errorType": "NodePermanentError"');
  });

  it('names the underlying type only when it differs from the one already shown', () => {
    const nested = JSON.stringify({
      errorType: 'States.TaskFailed',
      cause: JSON.stringify({ errorType: 'NodeContractError', errorMessage: 'missing input' }),
    });

    const { unmount } = render(
      <ExecutionErrorMessage raw={nested} outerErrorType="States.TaskFailed" />
    );
    expect(screen.getByTestId('error-underlying-type')).toHaveTextContent('NodeContractError');
    unmount();

    render(<ExecutionErrorMessage raw={nested} outerErrorType="NodeContractError" />);
    expect(screen.queryByTestId('error-underlying-type')).not.toBeInTheDocument();
  });

  it('offers no disclosures for a cause that is already plain prose', () => {
    render(<ExecutionErrorMessage raw="Child failed: NodePermanentError" />);
    expect(screen.getByTestId('error-headline')).toHaveTextContent(
      'Child failed: NodePermanentError'
    );
    expect(screen.queryByTestId('error-stack-toggle')).not.toBeInTheDocument();
    expect(screen.queryByTestId('error-payload-toggle')).not.toBeInTheDocument();
  });

  it('copies the payload for pasting into a ticket', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    Object.assign(navigator, { clipboard: { writeText } });

    render(<ExecutionErrorMessage raw={PYTHON_CAUSE} />);
    await userEvent.click(screen.getByTestId('error-payload-toggle'));
    await userEvent.click(screen.getByLabelText('PIPELINES.EXECUTIONS.DETAIL.ERROR_COPY_PAYLOAD'));

    expect(writeText).toHaveBeenCalledWith(expect.stringContaining('"errorType"'));
    expect(toastSuccess).toHaveBeenCalled();
  });
});

describe('ExecutionErrorMessage — outcome table', () => {
  const row = (i: number, over: Record<string, unknown> = {}) => ({
    ref: `op-${i}`,
    operation: 'linkEntities',
    entity: `ent-${i}`,
    status: i === 0 ? 'rejected' : 'applied',
    code: i === 0 ? 'NOT_FOUND' : '',
    cause: i === 0 ? 'target is gone' : '',
    ...over,
  });
  const cause = (rows: unknown[]) =>
    JSON.stringify({ errorMessage: '1 of 3 entity operations were rejected.', table: rows });

  it('renders each operation outcome as a row beneath the sentence', () => {
    render(<ExecutionErrorMessage raw={cause([row(0), row(1), row(2)])} />);
    expect(screen.getByTestId('error-headline')).toHaveTextContent('1 of 3 entity operations');
    const rows = screen.getAllByTestId('outcome-row');
    expect(rows).toHaveLength(3);
    expect(rows[0]).toHaveAttribute('data-status', 'rejected');
    expect(rows[0]).toHaveTextContent('op-0');
    expect(rows[0]).toHaveTextContent('NOT_FOUND');
    expect(rows[0]).toHaveTextContent('target is gone');
    expect(screen.getByTestId('outcome-table')).toHaveTextContent(
      'PIPELINES.EXECUTIONS.DETAIL.OUTCOME_TABLE_TITLE'
    );
    expect(screen.getByRole('columnheader', { name: /OUTCOME_COLUMN_CAUSE/ })).toBeInTheDocument();
  });

  it('shows a dash for an empty cell', () => {
    render(<ExecutionErrorMessage raw={cause([row(1)])} />);
    expect(screen.getByTestId('outcome-row')).toHaveTextContent('\u2014');
  });

  it('caps a long table and says how many rows are only in the payload', () => {
    const rows = Array.from({ length: OUTCOME_TABLE_VISIBLE_ROWS + 5 }, (_, i) => row(i));
    render(<ExecutionErrorMessage raw={cause(rows)} />);
    expect(screen.getAllByTestId('outcome-row')).toHaveLength(OUTCOME_TABLE_VISIBLE_ROWS);
    expect(screen.getByTestId('outcome-table-more')).toHaveTextContent('"count":5');
  });

  it('renders no table for an ordinary error', () => {
    render(<ExecutionErrorMessage raw={PYTHON_CAUSE} />);
    expect(screen.queryByTestId('outcome-table')).not.toBeInTheDocument();
  });
});
