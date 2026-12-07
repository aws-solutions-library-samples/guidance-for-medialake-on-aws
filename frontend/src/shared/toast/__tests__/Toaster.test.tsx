/**
 * Toaster "Dismiss all" control: appears once there is more than one toast to
 * close, and empties the visible toasts and the waiting backlog in one press.
 */
import { describe, it, expect, afterEach } from 'vitest';
import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { Toaster } from '../Toaster';
import { dequeue, enqueue, getQueuedCount } from '../queue';
import type { ToastContent } from '../types';

const content = (id: string): ToastContent => ({
  id,
  severity: 'info',
  title: `Toast ${id}`,
  closable: true,
});

describe('Toaster dismiss all', () => {
  afterEach(() => act(() => dequeue()));

  it('is hidden with a single toast', () => {
    render(<Toaster />);
    act(() => {
      enqueue(content('a'), { timeout: 6000 });
    });
    expect(screen.getByText('Toast a')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /dismiss all/i })).not.toBeInTheDocument();
  });

  it('clears the visible toasts and the backlog in one press', async () => {
    const user = userEvent.setup();
    render(<Toaster />);
    act(() => {
      for (let i = 0; i < 50; i++) enqueue(content(`n${i}`), { timeout: 6000 });
    });
    const button = screen.getByRole('button', { name: /dismiss all/i });
    await user.click(button);
    expect(getQueuedCount()).toBe(0);
    expect(screen.queryByText(/^Toast /)).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /dismiss all/i })).not.toBeInTheDocument();
  });
});

/**
 * React Aria portals the ToastRegion into `document.body`, so a positioned wrapper around it
 * never contains it. Positioning that lived on such a wrapper left the region as an
 * unpositioned block after the app root — rendered below the fold, invisible to the user.
 * The region itself must carry the fixed positioning.
 */
describe('Toaster placement', () => {
  afterEach(() => act(() => dequeue()));

  it('positions the portaled region itself, inside the viewport', () => {
    render(<Toaster />);
    act(() => {
      enqueue(content('p'), { timeout: 6000 });
    });
    const toastText = screen.getByText('Toast p');
    const region = toastText.closest('[data-react-aria-top-layer]') as HTMLElement | null;
    expect(region).not.toBeNull();
    expect(region!.parentElement).toBe(document.body);
    expect(region!.className).toMatch(/\bfixed\b/);
    expect(region!.className).toMatch(/top-\[max\(1rem,env\(safe-area-inset-top\)\)\]/);
    expect(region!.className).toMatch(/max-h-\[calc\(100dvh-2rem\)\]/);
  });

  it('keeps "Dismiss all" inside the positioned region', () => {
    render(<Toaster />);
    act(() => {
      enqueue(content('q1'), { timeout: 6000 });
      enqueue(content('q2'), { timeout: 6000 });
    });
    const button = screen.getByRole('button', { name: /dismiss all/i });
    const region = screen.getByText('Toast q1').closest('[data-react-aria-top-layer]');
    expect(region).toContainElement(button);
  });
});
