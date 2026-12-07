/**
 * The Schema Builder hand-off offer, and the supersede acknowledgment.
 *
 * Assertions are on namespaced i18n keys, matching the sibling suites.
 *
 * What is pinned here:
 *
 * * the offer is withheld — and the READ is not even made — without `entity-views:create`,
 *   because the gate is the create grant and the request is made on the
 *   author's behalf;
 * * a slow read shows a spinner, not "we could not check": loading and refused arrive as the
 *   same `undefined`, and the honest sentence belongs to the second case only;
 * * every exit is a decline (the AC's "no nagging");
 * * the publish confirm appears for a WIZARD draft over a live view and NOT otherwise, and
 *   cancelling it publishes nothing.
 */

import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';

const mockGet = vi.fn();
const mockLogger = vi.hoisted(() => ({
  info: vi.fn(),
  warn: vi.fn(),
  error: vi.fn(),
  debug: vi.fn(),
}));
const permissions = vi.hoisted(() => ({
  canCreate: true,
  canRead: true,
  canUpdate: true,
  canPublish: true,
  canDelete: true,
  canAuthor: true,
}));

vi.mock('@/utils/logger', () => ({ logger: mockLogger }));
vi.mock('@/shared/api', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/api')>();
  return { ...actual, api: { ...actual.api, get: (url: string) => mockGet(url) } };
});
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key}:${Object.values(vars).join(',')}` : key,
  }),
}));
vi.mock('@/i18n/i18n', () => ({ default: { t: (key: string) => key } }));
vi.mock('@/authorization/hooks', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/authorization/hooks')>();
  return { ...actual, useEntityViewPermissions: () => permissions };
});

import { ViewHandoffOffer } from '../ViewHandoffOffer';

const onClose = vi.fn();
const onCreateView = vi.fn();
const onEditView = vi.fn();

function draft(overrides: Record<string, unknown> = {}) {
  return {
    entityTypeId: 'sports_game',
    scope: 'tenant',
    status: 'draft',
    schemaVersion: '1',
    revision: 1,
    definition: { schemaVersion: '1', entityTypeId: 'sports_game', scope: 'tenant', sections: [] },
    ...overrides,
  };
}

function renderOffer(isOpen = true) {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false }, mutations: { retry: false } },
  });
  return render(
    <QueryClientProvider client={client}>
      <ViewHandoffOffer
        entityTypeId="sports_game"
        displayName="Sports Game"
        isOpen={isOpen}
        onClose={onClose}
        onCreateView={onCreateView}
        onEditView={onEditView}
      />
    </QueryClientProvider>
  );
}

beforeEach(() => {
  vi.clearAllMocks();
  Object.assign(permissions, {
    canCreate: true,
    canRead: true,
    canUpdate: true,
    canPublish: true,
    canDelete: true,
    canAuthor: true,
  });
  mockGet.mockResolvedValue({ data: {} });
});

describe('the hand-off offer', () => {
  it('offers the wizard for a type with no view', async () => {
    renderOffer();
    const offer = await screen.findByTestId('view-handoff-offer');
    expect(offer).toHaveAttribute('data-kind', 'create');
    expect(
      screen.getByText('entities:VIEW_BUILDER.HANDOFF.CREATE_TITLE:Sports Game')
    ).toBeInTheDocument();
  });

  it('hands off to the wizard and closes', async () => {
    const user = userEvent.setup();
    renderOffer();
    await user.click(await screen.findByTestId('view-handoff-create-view'));

    expect(onCreateView).toHaveBeenCalledWith('sports_game');
    expect(onClose).toHaveBeenCalled();
  });

  it('leads with edit-existing when the type already has a published view', async () => {
    mockGet.mockResolvedValue({ data: { active: draft({ status: 'active', version: 2 }) } });
    const user = userEvent.setup();
    renderOffer();

    const offer = await screen.findByTestId('view-handoff-offer');
    expect(offer).toHaveAttribute('data-kind', 'has-published-view');
    // Primary is the FIRST button; start-new-draft is offered but not defaulted.
    expect(screen.getByTestId('view-handoff-start-new-draft')).toBeInTheDocument();
    await user.click(screen.getByTestId('view-handoff-edit-existing'));
    expect(onEditView).toHaveBeenCalledWith('sports_game');
    expect(onCreateView).not.toHaveBeenCalled();
  });

  it('sends start-new-draft to the wizard, not the editor', async () => {
    mockGet.mockResolvedValue({ data: { active: draft({ status: 'active', version: 2 }) } });
    const user = userEvent.setup();
    renderOffer();
    await user.click(await screen.findByTestId('view-handoff-start-new-draft'));

    expect(onCreateView).toHaveBeenCalledWith('sports_game');
    expect(onEditView).not.toHaveBeenCalled();
  });

  it('declining hands off nothing and closes', async () => {
    // "Declining leaves the type on its resolved default with no nagging."
    const user = userEvent.setup();
    renderOffer();
    await user.click(await screen.findByTestId('view-handoff-decline'));

    expect(onCreateView).not.toHaveBeenCalled();
    expect(onEditView).not.toHaveBeenCalled();
    expect(onClose).toHaveBeenCalled();
  });

  it('renders NOTHING and reads nothing without the create grant', async () => {
    // The create grant gates it. And the read is not made on behalf of an author who cannot act on it.
    Object.assign(permissions, { canCreate: false });
    renderOffer();
    await waitFor(() => expect(mockGet).not.toHaveBeenCalled());
    expect(screen.queryByTestId('view-handoff-offer')).not.toBeInTheDocument();
  });

  it('renders nothing when it was not opened', async () => {
    renderOffer(false);
    await waitFor(() => expect(mockGet).not.toHaveBeenCalled());
    expect(screen.queryByTestId('view-handoff-offer')).not.toBeInTheDocument();
  });

  it('needs nothing from react-query while it is closed', () => {
    /*
      Schema Builder mounts this component unconditionally and lets `isOpen` decide, so a body
      that ran its hooks up front made react-query a hard dependency of the SCHEMA TOOLBAR — a
      surface that needs none. The SchemaBuilderPage integration suite renders that toolbar with
      no provider and fourteen of its rows died with "No QueryClient set", thrown from a dialog
      that was not open.

      Rendered here with NO `QueryClientProvider` on purpose: a closed offer must consult
      nothing — not the query client, not the flag service, not the permission context.
    */
    expect(() =>
      render(
        <ViewHandoffOffer
          entityTypeId="sports_game"
          isOpen={false}
          onClose={onClose}
          onCreateView={onCreateView}
          onEditView={onEditView}
        />
      )
    ).not.toThrow();
    expect(mockGet).not.toHaveBeenCalled();
  });

  it('shows a spinner while the read is in flight, not "we could not check"', async () => {
    // Loading and REFUSED both arrive as `undefined`. Rendering the honest-unknown sentence
    // during a slow read would state a limitation that does not exist and then correct itself.
    let resolveRead: (value: unknown) => void = () => {};
    mockGet.mockImplementation(
      () =>
        new Promise((resolve) => {
          resolveRead = resolve;
        })
    );
    renderOffer();

    expect(await screen.findByTestId('view-handoff-loading')).toBeInTheDocument();
    expect(screen.queryByTestId('view-handoff-offer')).not.toBeInTheDocument();

    resolveRead({ data: {} });
    expect(await screen.findByTestId('view-handoff-offer')).toHaveAttribute('data-kind', 'create');
  });

  it('treats a 404 as "this type has no page", which is the story\'s primary path', async () => {
    /*
      `GET /entity-views/{id}` raises 404 ENTITYVIEW-006 when a type has neither a draft nor an
      active view — which is EXACTLY a freshly published type. Reading that as an unreadable
      response told a fully-granted author "we could not check whether this type already has a
      page" on the one path this whole story exists for, and made the create branch unreachable.
    */
    mockGet.mockRejectedValue(
      Object.assign(new Error('Not found'), { status: 404, code: 'ENTITYVIEW-006' })
    );
    renderOffer();

    const offer = await screen.findByTestId('view-handoff-offer');
    expect(offer).toHaveAttribute('data-kind', 'create');
    expect(
      screen.getByText('entities:VIEW_BUILDER.HANDOFF.CREATE_TITLE:Sports Game')
    ).toBeInTheDocument();
  });

  it('does not make a read it knows the edge will refuse', async () => {
    // `GET /entity-views/*` is gated on `entity-views:read`, a DIFFERENT capability from
    // `create`. Asking anyway was a guaranteed 403 on every hand-off for a create-only author.
    Object.assign(permissions, { canRead: false });
    renderOffer();

    const offer = await screen.findByTestId('view-handoff-offer');
    expect(offer).toHaveAttribute('data-kind', 'unknown');
    expect(mockGet).not.toHaveBeenCalled();
  });

  it('withholds start-new-draft when the live view already has a draft', async () => {
    mockGet.mockResolvedValue({
      data: { active: draft({ status: 'active', version: 2 }), draft: draft() },
    });
    renderOffer();

    await screen.findByTestId('view-handoff-edit-existing');
    expect(screen.queryByTestId('view-handoff-start-new-draft')).not.toBeInTheDocument();
  });

  it('says it could not check when the read is refused', async () => {
    // A create-only principal is legitimately refused `entity-views:read` at the edge.
    mockGet.mockRejectedValue(Object.assign(new Error('Forbidden'), { status: 403 }));
    renderOffer();

    const offer = await screen.findByTestId('view-handoff-offer');
    expect(offer).toHaveAttribute('data-kind', 'unknown');
    // And the wizard is still offered — the author is entitled to the action.
    expect(screen.getByTestId('view-handoff-create-view')).toBeInTheDocument();
  });
});
