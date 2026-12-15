/**
 * The add-source dialog as a folder tree, for a worker that lists entries inside a
 * parent (its entries carry `parent`): the top level first, a folder's children only once
 * it is opened (`parent=<ref>`), and watching a folder at any depth. A worker that
 * answers without parents keeps the flat list.
 */

import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { cleanup, render, screen, waitFor } from '@testing-library/react';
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

vi.mock('@/shared/components/ui/primitives', async (importOriginal) => {
  const actual = await importOriginal<Record<string, unknown>>();
  return { ...actual, toast: { success: vi.fn(), error: vi.fn() } };
});

import { AddSourceDialog } from '../AddSourceDialog';

const TREE: Record<string, Array<Record<string, unknown>>> = {
  '': [
    { sourceRef: '100', label: 'Marketing', parent: '0' },
    { sourceRef: '200', label: 'Legal', parent: '0' },
  ],
  '100': [{ sourceRef: '110', label: 'Spring', parent: '100' }],
};

function availableUrl(url: string): URLSearchParams | null {
  const [path, query] = url.split('?');
  return path!.endsWith('/sources/available') ? new URLSearchParams(query) : null;
}

function renderDialog() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={client}>
      <AddSourceDialog connectorId="conn-1" isOpen onClose={vi.fn()} watchedRefs={new Set()} />
    </QueryClientProvider>
  );
}

beforeEach(() => {
  get.mockImplementation((url: string) => {
    const params = availableUrl(url);
    if (!params) return Promise.reject(new Error(`unexpected GET ${url}`));
    return Promise.resolve({
      data: { items: TREE[params.get('parent') ?? ''] ?? [], nextCursor: null },
    });
  });
  put.mockResolvedValue({ data: { sourceRef: '110' } });
});

afterEach(() => {
  cleanup();
  vi.clearAllMocks();
});

describe('a worker that lists a tree', () => {
  it('shows the top level and asks for a folder only when it is opened', async () => {
    const user = userEvent.setup();
    renderDialog();

    expect(await screen.findByRole('tree')).toBeInTheDocument();
    expect(screen.getByText('Marketing')).toBeInTheDocument();
    expect(screen.queryByText('Spring')).not.toBeInTheDocument();
    // A tree has no search box: the worker searches within one parent only.
    expect(screen.queryByTestId('available-sources-search')).not.toBeInTheDocument();
    const parents = () =>
      get.mock.calls.map(([url]) => availableUrl(url as string)?.get('parent') ?? null);
    expect(parents()).not.toContain('100');

    await user.click(
      screen.getByRole('button', { name: 'CONNECTORS.SOURCES.TREE.EXPAND:{"label":"Marketing"}' })
    );

    expect(await screen.findByText('Spring')).toBeInTheDocument();
    expect(parents()).toContain('100');
    expect(parents()).not.toContain('200');
  });

  it('watches a folder inside another', async () => {
    const user = userEvent.setup();
    renderDialog();
    await user.click(
      await screen.findByRole('button', {
        name: 'CONNECTORS.SOURCES.TREE.EXPAND:{"label":"Marketing"}',
      })
    );
    await user.click(
      await screen.findByRole('button', {
        name: 'CONNECTORS.SOURCES.WATCH_ARIA:{"label":"Spring"}',
      })
    );

    await waitFor(() =>
      expect(put).toHaveBeenCalledWith('connectors/conn-1/sources/110', { label: 'Spring' })
    );
  });

  it('says a folder is empty once opened', async () => {
    const user = userEvent.setup();
    renderDialog();
    await user.click(
      await screen.findByRole('button', {
        name: 'CONNECTORS.SOURCES.TREE.EXPAND:{"label":"Legal"}',
      })
    );
    expect(await screen.findByText('CONNECTORS.SOURCES.TREE.EMPTY')).toBeInTheDocument();
  });
});

describe('a worker that lists flat', () => {
  it('keeps the flat, searchable list', async () => {
    get.mockResolvedValue({
      data: { items: [{ sourceRef: 'flow-1', label: 'Channel one' }], nextCursor: null },
    });
    renderDialog();

    expect(await screen.findByText('Channel one')).toBeInTheDocument();
    expect(screen.queryByRole('tree')).not.toBeInTheDocument();
    expect(screen.getByTestId('available-sources-search')).toBeInTheDocument();
    expect(screen.queryByTestId('available-source-toggle')).not.toBeInTheDocument();
  });
});
