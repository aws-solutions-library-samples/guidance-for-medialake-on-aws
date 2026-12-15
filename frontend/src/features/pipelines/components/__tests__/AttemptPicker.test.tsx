/**
 * AttemptPicker — Unit Tests.
 *
 * It must cost nothing where there is no choice: most steps have one attempt.
 */

import { render, screen } from '@testing-library/react';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, opts?: Record<string, unknown>) =>
      opts ? `${key}:${JSON.stringify(opts)}` : key,
  }),
}));

import { AttemptPicker } from '../AttemptPicker';

describe('AttemptPicker', () => {
  it('renders nothing for a step with one attempt', () => {
    render(
      <AttemptPicker
        attempts={[{ attempt: 0, status: 'succeeded' }]}
        value={0}
        onChange={() => {}}
      />
    );
    expect(screen.queryByTestId('attempt-picker')).not.toBeInTheDocument();
  });

  it('renders nothing when the attempts are unknown', () => {
    render(<AttemptPicker attempts={undefined} value={0} onChange={() => {}} />);
    expect(screen.queryByTestId('attempt-picker')).not.toBeInTheDocument();
  });

  it('offers the choice for a re-driven step, showing the attempt on view', () => {
    render(
      <AttemptPicker
        attempts={[
          { attempt: 0, status: 'failed' },
          { attempt: 3, status: 'succeeded' },
        ]}
        value={3}
        onChange={() => {}}
      />
    );
    const picker = screen.getByTestId('attempt-picker');
    // Numbered by position (2 of 2), not by the internal redrive counter (3).
    expect(picker).toHaveTextContent('"current":2,"max":2');
    expect(picker).toHaveTextContent('PIPELINES.EXECUTIONS.STATUS.SUCCEEDED');
  });
});
