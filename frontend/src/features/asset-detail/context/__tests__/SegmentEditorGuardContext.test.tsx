import { act, cleanup, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it, vi } from 'vitest';

const blockerOptions = vi.fn();
vi.mock('@tanstack/react-router', () => ({
  useBlocker: (options: unknown) => blockerOptions(options),
}));

const confirmMock = vi.fn();
vi.mock('@/shared/components/feedback', () => ({
  confirm: (...args: unknown[]) => confirmMock(...args),
}));
vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (key: string) => key }) }));

import { SegmentEditorGuardProvider, useSegmentEditorGuard } from '../SegmentEditorGuardContext';

function Probe({ transition }: { transition: () => void }) {
  const guard = useSegmentEditorGuard();
  return (
    <>
      <button type="button" onClick={() => guard.setDirty(true)}>
        dirty
      </button>
      <button type="button" onClick={() => void guard.requestTransition(transition)}>
        leave
      </button>
      <span data-testid="state">{guard.isDirty ? 'dirty' : 'clean'}</span>
    </>
  );
}

afterEach(() => {
  cleanup();
  blockerOptions.mockReset();
  confirmMock.mockReset();
});

describe('SegmentEditorGuardProvider', () => {
  it('preserves a dirty editor when discard is cancelled', async () => {
    const transition = vi.fn();
    confirmMock.mockResolvedValue(false);
    render(
      <SegmentEditorGuardProvider>
        <Probe transition={transition} />
      </SegmentEditorGuardProvider>
    );

    await userEvent.click(screen.getByRole('button', { name: 'dirty' }));
    await userEvent.click(screen.getByRole('button', { name: 'leave' }));

    expect(confirmMock).toHaveBeenCalledOnce();
    expect(transition).not.toHaveBeenCalled();
    expect(screen.getByTestId('state')).toHaveTextContent('dirty');
  });

  it('discards once, runs the transition, and disables beforeunload afterwards', async () => {
    const transition = vi.fn();
    confirmMock.mockResolvedValue(true);
    render(
      <SegmentEditorGuardProvider>
        <Probe transition={transition} />
      </SegmentEditorGuardProvider>
    );

    await userEvent.click(screen.getByRole('button', { name: 'dirty' }));
    const dirtyOptions = blockerOptions.mock.calls[blockerOptions.mock.calls.length - 1]?.[0] as {
      enableBeforeUnload: () => boolean;
      shouldBlockFn: () => Promise<boolean>;
    };
    expect(dirtyOptions.enableBeforeUnload()).toBe(true);
    await act(async () => {
      await expect(dirtyOptions.shouldBlockFn()).resolves.toBe(false);
    });

    await userEvent.click(screen.getByRole('button', { name: 'leave' }));
    expect(confirmMock).toHaveBeenCalledOnce();
    expect(transition).toHaveBeenCalledOnce();
    expect(screen.getByTestId('state')).toHaveTextContent('clean');
    const cleanOptions = blockerOptions.mock.calls[blockerOptions.mock.calls.length - 1]?.[0] as {
      enableBeforeUnload: () => boolean;
    };
    expect(cleanOptions.enableBeforeUnload()).toBe(false);
  });

  it('blocks routed navigation when the user keeps editing', async () => {
    confirmMock.mockResolvedValue(false);
    render(
      <SegmentEditorGuardProvider>
        <Probe transition={vi.fn()} />
      </SegmentEditorGuardProvider>
    );
    await userEvent.click(screen.getByRole('button', { name: 'dirty' }));
    const options = blockerOptions.mock.calls[blockerOptions.mock.calls.length - 1]?.[0] as {
      shouldBlockFn: () => Promise<boolean>;
    };

    await act(async () => {
      await expect(options.shouldBlockFn()).resolves.toBe(true);
    });
  });
});
