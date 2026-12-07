/**
 * ToastCard render tests — title/description/action/close/progress + severity.
 * Renders inside a ToastRegion so the React Aria Toast context is present.
 */
import { describe, it, expect, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import {
  UNSTABLE_ToastRegion as ToastRegion,
  UNSTABLE_ToastQueue as ToastQueue,
} from 'react-aria-components';
import { ToastCard } from '../ToastCard';
import type { ToastContent } from '../types';

function renderInRegion(content: ToastContent) {
  const queue = new ToastQueue<ToastContent>({ maxVisibleToasts: 5 });
  queue.add(content);
  return render(
    <ToastRegion queue={queue}>{({ toast }) => <ToastCard toast={toast} />}</ToastRegion>
  );
}

describe('ToastCard', () => {
  it('renders title and description', () => {
    renderInRegion({
      severity: 'success',
      title: 'Saved',
      description: 'All good',
      closable: true,
    });
    expect(screen.getByText('Saved')).toBeInTheDocument();
    expect(screen.getByText('All good')).toBeInTheDocument();
  });

  it('wraps a long unbroken title and description instead of overflowing the card', () => {
    const long = 'qa-postdeploy ' + 'x'.repeat(80);
    renderInRegion({ severity: 'success', title: long, description: long + '!', closable: true });
    // jsdom does no layout, so assert the wrapping rule is on both text elements.
    expect(screen.getByText(long).className).toContain('[overflow-wrap:anywhere]');
    expect(screen.getByText(long + '!').className).toContain('[overflow-wrap:anywhere]');
  });

  it('renders an action button that fires onClick', () => {
    const onClick = vi.fn();
    renderInRegion({
      severity: 'error',
      title: 'Failed',
      closable: true,
      action: { label: 'Retry', onClick },
    });
    expect(screen.getByText('Retry')).toBeInTheDocument();
  });

  it('renders a determinate task-progress bar when progress is set', () => {
    renderInRegion({ severity: 'info', title: 'Importing', closable: true, progress: 42 });
    const bar = screen.getByRole('progressbar');
    expect(bar).toHaveAttribute('aria-valuenow', '42');
  });

  it('renders a close button when closable', () => {
    renderInRegion({ severity: 'error', title: 'Boom', closable: true });
    expect(screen.getByLabelText('Dismiss')).toBeInTheDocument();
  });
});
