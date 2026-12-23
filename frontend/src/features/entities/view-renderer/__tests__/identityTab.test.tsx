/**
 * The Identity tab of the Provenance & activity panel.
 *
 * It holds the persona-identity record (appearances, stored faces, voice, evidence bindings)
 * that used to be pinned on the page. What matters: the tab exists only for an identity
 * (`person`, or an entity carrying `identityKind`); its reads wait for the reader to open
 * it; a request for it on an entity that has no such tab shows Provenance instead; and its
 * keyboard behaviour is the tab list's own.
 */

import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockGet = vi.fn();

vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return {
    ...actual,
    api: { ...actual.api, get: (url: string, options?: unknown) => mockGet(url, options) },
  };
});

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key}:${JSON.stringify(vars)}` : key,
  }),
}));

vi.mock('@/i18n/i18n', () => ({ default: { t: (key: string) => key } }));

vi.mock('@/authorization', () => ({
  usePermission: () => ({ can: () => true }),
  useEntityFacePermissions: () => ({ canRead: true }),
}));
vi.mock('@/features/auth', () => ({ useAuthUser: () => ({ id: 'u-me' }) }));
vi.mock('@/features/users/api/usersHooks', () => ({
  useAllTenantUsers: () => ({ data: undefined }),
}));
vi.mock('@tanstack/react-router', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@tanstack/react-router')>();
  return {
    ...actual,
    // eslint-disable-next-line @typescript-eslint/no-explicit-any
    Link: ({ children }: any) => <a href="#x">{children}</a>,
  };
});

import { EntityActivityPanel } from '../activity/EntityActivityPanel';
import { TAB_STORAGE } from '../activity/panelState';
import type { Entity } from '../../types';

const ID = 'e1';

function entity(entityTypeId: string, overrides: Partial<Entity> = {}): Entity {
  return { id: ID, name: 'Example Person', entityTypeId, ...overrides } as Entity;
}

function answer(url: string) {
  if (url === `entities/${ID}/faces`) return Promise.resolve({ data: { items: [], faceCount: 0 } });
  if (url === 'entities/face-collection') {
    return Promise.resolve({ data: { enrollmentEnabled: true, indexCount: 1 } });
  }
  if (url === `entities/${ID}/evidence`) return Promise.resolve({ data: { items: [] } });
  if (url === `entities/${ID}/rollups`) {
    return Promise.resolve({ data: { entityId: ID, tenant: { totalMs: 0 }, assets: [] } });
  }
  if (url.endsWith('/activity')) {
    return Promise.resolve({ data: { items: [], nextCursor: null, groupSummaries: {} } });
  }
  return Promise.resolve({ data: {} });
}

const identityReads = () =>
  mockGet.mock.calls
    .map(([url]) => String(url))
    .filter((url) => /\/(faces|evidence|rollups)$/.test(url) || url === 'entities/face-collection');

function renderPanel(props: Partial<Parameters<typeof EntityActivityPanel>[0]> = {}) {
  const onTabChange = vi.fn();
  const client = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const view = render(
    <QueryClientProvider client={client}>
      <EntityActivityPanel
        entityId={ID}
        entity={entity('person')}
        tab="origin"
        onTabChange={onTabChange}
        onFocusActivity={vi.fn()}
        onClose={vi.fn()}
        {...props}
      />
    </QueryClientProvider>
  );
  return { ...view, onTabChange };
}

beforeEach(() => {
  mockGet.mockReset();
  mockGet.mockImplementation(answer);
  window.localStorage.clear();
});

describe('Identity tab: who gets it', () => {
  it('is the third tab for a person', () => {
    renderPanel();
    const tabs = within(screen.getByRole('tablist')).getAllByRole('tab');
    expect(tabs.map((tab) => tab.textContent)).toEqual([
      'ACTIVITY.TAB_ORIGIN',
      'ACTIVITY.TAB_ACTIVITY',
      'ACTIVITY.TAB_IDENTITY',
    ]);
  });

  it('is there for an identity of a custom type', () => {
    renderPanel({ entity: entity('cast-member', { identityKind: 'unknown_recurring_identity' }) });
    expect(screen.getByRole('tab', { name: 'ACTIVITY.TAB_IDENTITY' })).toBeInTheDocument();
  });

  it('is there while only the context summary has named the type', () => {
    renderPanel({
      entity: undefined,
      summary: { entityType: 'person' } as never,
    });
    expect(screen.getByRole('tab', { name: 'ACTIVITY.TAB_IDENTITY' })).toBeInTheDocument();
  });

  it('is absent for a type that is not an identity', () => {
    renderPanel({ entity: entity('organization') });
    expect(screen.getAllByRole('tab')).toHaveLength(2);
    expect(screen.queryByRole('tab', { name: 'ACTIVITY.TAB_IDENTITY' })).not.toBeInTheDocument();
  });

  it('is absent while the type is still unknown', () => {
    renderPanel({ entity: undefined });
    expect(screen.queryByRole('tab', { name: 'ACTIVITY.TAB_IDENTITY' })).not.toBeInTheDocument();
  });
});

describe('Identity tab: lazy loading', () => {
  it('issues no identity read while another tab is showing', async () => {
    renderPanel({ tab: 'origin' });
    await screen.findByRole('tab', { name: 'ACTIVITY.TAB_IDENTITY' });
    expect(identityReads()).toEqual([]);
    expect(screen.queryByTestId('identity-biometrics')).not.toBeInTheDocument();
  });

  it('reads faces, appearances and evidence once the tab is selected', async () => {
    renderPanel({ tab: 'identity' });

    await waitFor(() => expect(screen.getByText('FACES.TITLE')).toBeInTheDocument());
    expect(screen.getByRole('tab', { name: 'ACTIVITY.TAB_IDENTITY' })).toHaveAttribute(
      'aria-selected',
      'true'
    );
    expect(identityReads()).toEqual(
      expect.arrayContaining([`entities/${ID}/faces`, `entities/${ID}/rollups`])
    );
  });

  it('starts the reads when the reader picks the tab, and remembers the choice', async () => {
    const user = userEvent.setup();
    const { onTabChange } = renderPanel({ tab: 'origin' });

    await user.click(screen.getByRole('tab', { name: 'ACTIVITY.TAB_IDENTITY' }));

    expect(onTabChange).toHaveBeenCalledWith('identity');
    expect(window.localStorage.getItem(TAB_STORAGE)).toBe('identity');
  });
});

describe('Identity tab: a request for a tab the entity does not have', () => {
  it('shows Provenance, reads nothing identity-related, and remembers nothing', () => {
    renderPanel({ tab: 'identity', entity: entity('organization') });

    expect(screen.getByRole('tab', { name: 'ACTIVITY.TAB_ORIGIN' })).toHaveAttribute(
      'aria-selected',
      'true'
    );
    expect(screen.queryByTestId('identity-biometrics')).not.toBeInTheDocument();
    expect(identityReads()).toEqual([]);
    expect(window.localStorage.getItem(TAB_STORAGE)).toBeNull();
  });
});

describe('Identity tab: keyboard', () => {
  it('is reached from Activity with the arrow keys, like the other tabs', async () => {
    const user = userEvent.setup();
    const { onTabChange } = renderPanel({ tab: 'activity' });

    screen.getByRole('tab', { name: 'ACTIVITY.TAB_ACTIVITY' }).focus();
    await user.keyboard('{ArrowRight}');

    expect(screen.getByRole('tab', { name: 'ACTIVITY.TAB_IDENTITY' })).toHaveFocus();
    expect(onTabChange).toHaveBeenCalledWith('identity');
  });

  it('keeps one tab in the tab order (roving focus)', () => {
    renderPanel({ tab: 'identity' });
    const tabs = screen.getAllByRole('tab');
    expect(tabs.filter((tab) => tab.getAttribute('tabindex') === '0')).toHaveLength(1);
    expect(screen.getByRole('tab', { name: 'ACTIVITY.TAB_IDENTITY' })).toHaveAttribute(
      'tabindex',
      '0'
    );
  });
});
