/**
 * The add-source dialog for a store whose worker offers its root (Box's "All Files",
 * ref `0`, flagged `root`, no `parent`): the root is the first item of the tree, a leaf
 * that is never opened, it can be watched, and a refusal of the Box folder rules is shown
 * in the dialog with its own copy.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import type { ReactNode } from 'react';

const get = vi.fn();
const put = vi.fn();
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return {
    ...actual,
    api: {
      ...actual.api,
      get: (...args: unknown[]) => get(...args),
      put: (...args: unknown[]) => put(...args),
    },
  };
});

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, params?: Record<string, unknown>) =>
      params ? `${key}:${JSON.stringify(params)}` : key,
  }),
}));

vi.mock('@tanstack/react-router', () => ({
  Link: ({ children }: { children: ReactNode }) => <a>{children}</a>,
}));

vi.mock('@/authorization', () => ({
  PermissionGate: ({ children }: { children: ReactNode }) => <>{children}</>,
}));

const toastError = vi.fn();
vi.mock('@/shared/components/ui/primitives', async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  return { ...actual, toast: { success: vi.fn(), error: (m: string) => toastError(m) } };
});

import { ApiError } from '@/shared/api';
import { AddSourceDialog } from '../AddSourceDialog';
import { isStoreRoot, isTreeListing } from '../sourceTree';

const ROOT = { sourceRef: '0', label: 'All Files (whole Box account)', root: true };
const TREE: Record<string, Array<Record<string, unknown>>> = {
  '': [ROOT, { sourceRef: '100', label: 'Marketing', parent: '0' }],
  '100': [{ sourceRef: '110', label: 'Spring', parent: '100' }],
};

function availableUrl(url: string): URLSearchParams | null {
  const [path, query] = url.split('?');
  return path!.endsWith('/sources/available') ? new URLSearchParams(query) : null;
}

function renderDialog(watched: string[] = []) {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <AddSourceDialog
        connectorId="conn-1"
        isOpen
        onClose={vi.fn()}
        watchedRefs={new Set(watched)}
      />
    </QueryClientProvider>
  );
}

function refusal(code: string) {
  return new ApiError({
    status: 409,
    error: {
      code,
      message: `server says ${code}`,
      correlationId: 'c-1',
      timestamp: '2026-12-01T10:00:00Z',
    },
  });
}

beforeEach(() => {
  get.mockImplementation((url: string) => {
    const params = availableUrl(url);
    if (!params) return Promise.reject(new Error(`unexpected GET ${url}`));
    return Promise.resolve({
      data: { items: TREE[params.get('parent') ?? ''] ?? [], nextCursor: null },
    });
  });
  put.mockResolvedValue({ data: { sourceRef: '0' } });
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe('the tree model', () => {
  it('reads a listing with only the root as a tree, and knows the root', () => {
    expect(isTreeListing([ROOT])).toBe(true);
    expect(isTreeListing([{ sourceRef: 'a', label: 'a' }])).toBe(false);
    expect(isStoreRoot(ROOT)).toBe(true);
    expect(isStoreRoot({ sourceRef: '0', label: 'x', parent: '0' })).toBe(false);
  });
});

describe('the root of a Box account', () => {
  it('comes first, with its own label, and is never opened', async () => {
    renderDialog();
    expect(await screen.findByRole('tree')).toBeInTheDocument();
    const items = screen.getAllByRole('treeitem');
    expect(items[0]).toHaveAttribute('aria-label', 'CONNECTORS.SOURCES.TREE.WHOLE_ACCOUNT');
    expect(items[0]).not.toHaveAttribute('aria-expanded');
    expect(within(items[0]!).queryByTestId('available-source-toggle')).not.toBeInTheDocument();
    expect(within(items[1]!).getByTestId('available-source-toggle')).toBeInTheDocument();
    // Only the top level was asked for: nothing opened the root into itself.
    const parents = get.mock.calls.map(([url]) => availableUrl(url as string)?.get('parent'));
    expect(parents).toEqual([null]);
  });

  it('is watched with ref 0', async () => {
    const user = userEvent.setup();
    renderDialog();
    await user.click(
      await screen.findByRole('button', {
        name: 'CONNECTORS.SOURCES.WATCH_ARIA:{"label":"CONNECTORS.SOURCES.TREE.WHOLE_ACCOUNT"}',
      })
    );
    await waitFor(() =>
      expect(put).toHaveBeenCalledWith('connectors/conn-1/sources/0', {
        label: 'All Files (whole Box account)',
      })
    );
  });

  it('shows as watched when it is', async () => {
    renderDialog(['0']);
    const root = await screen.findByTestId('available-source-root');
    expect(within(root).getByText('CONNECTORS.SOURCES.ALREADY_WATCHED')).toBeInTheDocument();
  });

  it.each(['ROOT_WATCH_OVERLAP', 'ROOT_WATCHED', 'FOLDER_OVERLAP', 'TOO_MANY_FOLDERS'])(
    'shows the %s refusal in the dialog in the reader’s language',
    async (code) => {
      put.mockRejectedValue(refusal(code));
      const user = userEvent.setup();
      renderDialog();
      await user.click(
        await screen.findByRole('button', {
          name: 'CONNECTORS.SOURCES.WATCH_ARIA:{"label":"CONNECTORS.SOURCES.TREE.WHOLE_ACCOUNT"}',
        })
      );
      const notice = await screen.findByTestId('watch-refusal');
      expect(notice).toHaveTextContent(`CONNECTORS.SOURCES.WATCH_REFUSAL.${code}`);
      expect(toastError).toHaveBeenCalledWith(`CONNECTORS.SOURCES.WATCH_REFUSAL.${code}`);
    }
  );

  it('keeps the server message for a refusal without its own copy', async () => {
    put.mockRejectedValue(refusal('SOURCE_IN_TRASH'));
    const user = userEvent.setup();
    renderDialog();
    await user.click(
      await screen.findByRole('button', {
        name: 'CONNECTORS.SOURCES.WATCH_ARIA:{"label":"Marketing"}',
      })
    );
    await waitFor(() => expect(toastError).toHaveBeenCalledWith('server says SOURCE_IN_TRASH'));
    expect(screen.queryByTestId('watch-refusal')).not.toBeInTheDocument();
  });
});
