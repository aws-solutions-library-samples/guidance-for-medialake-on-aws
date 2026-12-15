import { afterEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen } from '@testing-library/react';
import { ConnectorQueueDepths, queueState } from '../ConnectorQueueDepths';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, params?: Record<string, unknown>) =>
      params && !('defaultValue' in params) ? `${key}:${JSON.stringify(params)}` : key,
  }),
}));

afterEach(cleanup);

describe('queueState', () => {
  it.each([
    [0, 'empty'],
    [4, 'attention'],
    [null, 'unknown'],
  ] as const)('reads depth %s as %s', (depth, state) => {
    expect(queueState(depth)).toBe(state);
  });
});

describe('ConnectorQueueDepths', () => {
  it.each([undefined, []])('renders nothing for %j', (queues) => {
    render(<ConnectorQueueDepths queues={queues} />);
    expect(screen.queryByTestId('connector-queue-depths')).toBeNull();
  });

  it('shows each queue, flags a depth above zero and shows null as unknown', () => {
    render(
      <ConnectorQueueDepths
        queues={[
          { queueName: 'hooks-dlq.fifo', kind: 'hooks_dlq', depth: 0 },
          { queueName: 'fn-copy-dlq', kind: 'function_dlq', depth: 4 },
          { queueName: 'fn-report-dlq', kind: 'function_dlq', depth: null },
        ]}
      />
    );
    const rows = screen.getAllByTestId('connector-queue-depth');
    expect(rows.map((row) => row.dataset.state)).toEqual(['empty', 'attention', 'unknown']);
    expect(rows[1]).toHaveTextContent('4');
    expect(rows[1]).toHaveTextContent('CONNECTORS.QUEUES.NEEDS_ATTENTION');
    expect(rows[0]).not.toHaveTextContent('CONNECTORS.QUEUES.NEEDS_ATTENTION');
    expect(rows[2]).toHaveTextContent('CONNECTORS.QUEUES.UNKNOWN');
    expect(rows[2].querySelector('[data-testid="connector-queue-depth-value"]')).toHaveTextContent(
      'CONNECTORS.QUEUES.UNKNOWN'
    );
  });
});
