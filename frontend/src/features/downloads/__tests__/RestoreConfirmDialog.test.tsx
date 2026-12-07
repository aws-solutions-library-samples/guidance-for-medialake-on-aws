import { beforeEach, describe, expect, it, vi } from 'vitest';
import { act, fireEvent, render, screen, waitFor } from '@testing-library/react';
import type { ReactNode } from 'react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { AbilityContext, createAbilityFor } from '@/authorization/ability';
import { createUser } from '@/authorization/__tests__/fixtures';

const post = vi.fn();
vi.mock('@/shared/api', async (orig) => ({
  ...(await orig<typeof import('@/shared/api')>()),
  api: { post: (...args: unknown[]) => post(...args), get: vi.fn(), delete: vi.fn() },
}));
vi.mock('@/shared/toast', () => ({
  toast: { info: vi.fn(), warning: vi.fn(), error: vi.fn(), success: vi.fn() },
}));
vi.mock('@/features/asset-bin/store', () => ({
  useAssetBinActions: () => ({ showActivity: vi.fn() }),
}));
vi.mock('../utils/triggerDownload', () => ({ triggerDownloads: vi.fn() }));

import { RestoreConfirmDialog } from '../components/RestoreConfirmDialog';
import { downloadsStore } from '../store/downloadsStore';

const restore = {
  required: true,
  fileCount: 1,
  totalBytes: 2048,
  tiers: [
    { tier: 'Standard' as const, minMinutes: 180, maxMinutes: 300 },
    { tier: 'Bulk' as const, minMinutes: 300, maxMinutes: 720 },
  ],
};

function wrapper({ children }: { children: ReactNode }) {
  const client = new QueryClient({ defaultOptions: { mutations: { retry: false } } });
  const ability = createAbilityFor(createUser({ scopes: ['assets:download', 'assets:restore'] }));
  return (
    <QueryClientProvider client={client}>
      <AbilityContext.Provider value={ability}>{children}</AbilityContext.Provider>
    </QueryClientProvider>
  );
}

function openFor(items = [{ assetId: 'cold' }], returnFocus: HTMLElement | null = null) {
  act(() =>
    downloadsStore.actions().promptRestore({
      kind: 'selection',
      items,
      options: { includeMetadata: true },
      restore,
      archivedCount: 1,
      returnFocus,
    })
  );
}

/**
 * The control that asked for the download. In the browser it loses focus while the
 * request is in flight (it re-renders busy), so when the dialog mounts focus is on
 * <body> and the dialog's own restore has nothing to go back to. Reproduce that.
 */
function trigger(): HTMLButtonElement {
  const button = document.createElement('button');
  button.textContent = 'Download';
  document.body.appendChild(button);
  button.focus();
  button.blur();
  return button;
}

describe('RestoreConfirmDialog for a fresh selection', () => {
  beforeEach(() => {
    post.mockReset();
    downloadsStore.actions().reset();
  });

  it('Cancel sends nothing to the server, so nothing is left behind', async () => {
    // Found on a test deployment: every cancelled dialog left a "Needs restore" job.
    render(<RestoreConfirmDialog />, { wrapper });
    openFor();
    fireEvent.click(await screen.findByRole('button', { name: 'Cancel' }));
    await waitFor(() => expect(downloadsStore.getState().restorePrompt).toBeNull());
    expect(post).not.toHaveBeenCalled();
  });

  it('Confirm resends the same request with the chosen tier, then closes', async () => {
    post.mockResolvedValue({
      data: {
        mode: 'job',
        reused: false,
        job: {
          jobId: 'j9',
          name: 'Cold',
          kind: 'direct',
          state: 'restoring',
          isActive: true,
          fileCount: 1,
          totalBytes: 2048,
          createdAt: '2026-11-04T00:00:00Z',
        },
        rejected: [],
      },
    });
    render(<RestoreConfirmDialog />, { wrapper });
    openFor();
    fireEvent.click(await screen.findByRole('radio', { name: /Bulk/ }));
    fireEvent.click(screen.getByRole('button', { name: /Restore and download/ }));
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
    expect(post).toHaveBeenCalledWith('downloads', {
      items: [{ assetId: 'cold' }],
      includeMetadata: true,
      restoreTier: 'Bulk',
    });
    await waitFor(() => expect(downloadsStore.getState().restorePrompt).toBeNull());
  });

  it('stays open when the confirmation fails, so the user can retry', async () => {
    post.mockRejectedValue(new Error('boom'));
    render(<RestoreConfirmDialog />, { wrapper });
    openFor();
    fireEvent.click(await screen.findByRole('button', { name: /Restore and download/ }));
    await waitFor(() => expect(post).toHaveBeenCalledTimes(1));
    expect(downloadsStore.getState().restorePrompt).not.toBeNull();
  });

  describe('focus', () => {
    // Found on a test deployment: after Escape closed the dialog, focus fell to <body> (WCAG 2.4.3).
    it('returns to the control that asked for the download on Escape', async () => {
      const button = trigger();
      render(<RestoreConfirmDialog />, { wrapper });
      openFor(undefined, button);
      const dialog = await screen.findByRole('dialog');
      // Escape goes to whatever holds focus; wait until the dialog's focus trap has it.
      await waitFor(() => expect(dialog.contains(document.activeElement)).toBe(true));
      fireEvent.keyDown(document.activeElement as HTMLElement, { key: 'Escape' });
      await waitFor(() => expect(downloadsStore.getState().restorePrompt).toBeNull());
      await waitFor(() => expect(document.activeElement).toBe(button));
      button.remove();
    });

    it('returns on Cancel, and after a successful Confirm', async () => {
      post.mockResolvedValue({
        data: { mode: 'direct', files: [], rejected: [] },
      });
      const button = trigger();
      render(<RestoreConfirmDialog />, { wrapper });
      openFor(undefined, button);
      fireEvent.click(await screen.findByRole('button', { name: 'Cancel' }));
      await waitFor(() => expect(document.activeElement).toBe(button));
      openFor(undefined, button);
      fireEvent.click(await screen.findByRole('button', { name: /Restore and download/ }));
      await waitFor(() => expect(downloadsStore.getState().restorePrompt).toBeNull());
      await waitFor(() => expect(document.activeElement).toBe(button));
      button.remove();
    });

    it('takes focus back from inside the dialog while it is still closing', async () => {
      // Found in Chromium on a test deployment: the dialog kept focus through its exit animation, so
      // the first version of this saw "focus is elsewhere" and gave up.
      const { restoreFocusTo } = await import('../utils/focus');
      const original = trigger();
      const dialog = document.createElement('section');
      dialog.setAttribute('role', 'dialog');
      const inner = document.createElement('button');
      dialog.appendChild(inner);
      document.body.appendChild(dialog);
      inner.focus();
      restoreFocusTo(original, { windowMs: 200 });
      await new Promise((r) => setTimeout(r, 60));
      dialog.remove();
      await waitFor(() => expect(document.activeElement).toBe(original));
      original.remove();
    });

    it('does not pull focus back from somewhere the user moved to', async () => {
      const { restoreFocusTo } = await import('../utils/focus');
      const original = trigger();
      original.focus();
      const elsewhere = document.createElement('input');
      document.body.appendChild(elsewhere);
      elsewhere.focus();
      restoreFocusTo(original, { windowMs: 200 });
      await new Promise((r) => setTimeout(r, 250));
      expect(document.activeElement).toBe(elsewhere);
      original.remove();
      elsewhere.remove();
    });
  });
});
