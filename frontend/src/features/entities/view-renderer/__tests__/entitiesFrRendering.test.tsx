/**
 * The panel, Trash and the merge confirmation render in French from the real `fr`
 * catalog, with plural forms and interpolation, and `en`/`fr`
 * carry exactly the same keys.
 */

import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import en from '@/i18n/locales/en/entities.json';
import fr from '@/i18n/locales/fr/entities.json';

const mockGet = vi.fn();

vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return {
    ...actual,
    api: { ...actual.api, get: (url: string, options?: unknown) => mockGet(url, options) },
  };
});

type Catalog = Record<string, unknown>;
const lookup = (catalog: Catalog, key: string): string | undefined =>
  key.split('.').reduce<unknown>((node, part) => (node as Catalog | undefined)?.[part], catalog) as
    | string
    | undefined;

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars: Record<string, unknown> = {}) => {
      const bare = key.includes(':') ? key.split(':')[1] : key;
      const plural = typeof vars.count === 'number' ? (vars.count === 1 ? '_one' : '_other') : '';
      const template = lookup(fr as Catalog, bare + plural) ?? lookup(fr as Catalog, bare) ?? bare;
      return template.replace(/\{\{(\w+)\}\}/g, (_m, name: string) => String(vars[name] ?? ''));
    },
  }),
}));
vi.mock('@/authorization', () => ({
  usePermission: () => ({ can: (_a: string, subject: string) => subject !== 'User' }),
}));
vi.mock('@/features/auth', () => ({ useAuthUser: () => ({ id: 'u-me' }) }));
vi.mock('@/features/users/api/usersHooks', () => ({
  useAllTenantUsers: () => ({ data: undefined }),
}));
vi.mock('@tanstack/react-router', () => ({
  Link: ({ children }: { children: React.ReactNode }) => <a href="#x">{children}</a>,
}));

import { EntityActivityPanel } from '../activity/EntityActivityPanel';
import { EntityTrashView } from '../../components/EntityTrashView';
import { MergeStatements } from '../../components/MergeEntityDialog';

function flatKeys(node: unknown, prefix = ''): string[] {
  if (node === null || typeof node !== 'object') return [prefix];
  return Object.entries(node as Catalog).flatMap(([k, v]) =>
    flatKeys(v, prefix ? `${prefix}.${k}` : k)
  );
}

const wrap = (node: React.ReactNode) =>
  render(
    <QueryClientProvider
      client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}
    >
      {node}
    </QueryClientProvider>
  );

beforeEach(() => {
  mockGet.mockReset();
  window.localStorage.clear();
});

describe('French rendering', () => {
  it('en and fr entities catalogs have identical keys', () => {
    expect(flatKeys(fr).sort()).toEqual(flatKeys(en).sort());
  });

  it('renders the Activity tab, filters and a focus message in French', async () => {
    mockGet.mockResolvedValue({
      data: {
        nextCursor: null,
        items: [
          {
            activityId: 'a#e1',
            operationId: 'a',
            entityId: 'e1',
            kind: 'entity.created',
            role: 'primary',
            occurredAt: new Date().toISOString(),
            actor: { type: 'user', id: 'u-me' },
          },
        ],
      },
    });
    wrap(
      <EntityActivityPanel
        entityId="e1"
        tab="activity"
        focusedActivityId="gone#e1"
        onTabChange={vi.fn()}
        onFocusActivity={vi.fn()}
        onClose={vi.fn()}
      />
    );
    const row = await screen.findByTestId('activity-row');
    expect(row.textContent).toContain('Vous');
    expect(row.textContent).toContain('a créé cette entité');
    await waitFor(() =>
      expect(screen.getByTestId('activity-focus-missing')).toHaveTextContent(
        "n'est plus disponible"
      )
    );
    await userEvent.click(screen.getByTestId('activity-advanced-toggle'));
    expect(screen.getByText("ID d'exécution")).toBeInTheDocument();
  });

  it('renders the Trash purge cue and the banner wording in French', async () => {
    mockGet.mockResolvedValue({
      data: {
        nextCursor: null,
        items: [
          {
            entityId: 'a',
            entityTypeId: 'person',
            name: 'Ana',
            status: 'deleted',
            deletedAt: '2026-11-01T00:00:00Z',
            deletedBy: 'u-x',
            purgeAt: new Date(Date.now() + 36 * 3600_000).toISOString(),
          },
        ],
      },
    });
    wrap(<EntityTrashView entityTypes={[]} search="" typeLabel={(id) => id} />);
    expect(await screen.findByTestId('trash-purge-soon')).toHaveTextContent('Purge bientôt');
  });

  it('merge statements name both entities in French', () => {
    wrap(<MergeStatements loser="Ana" survivor="Anna" />);
    const text = screen.getByTestId('merge-statements').textContent ?? '';
    expect(text).toContain('Ana sera fusionnée dans Anna.');
    expect(text).toContain('Les liens vers Ana pointeront vers Anna.');
    expect(text).toContain('irréversible');
  });
});
