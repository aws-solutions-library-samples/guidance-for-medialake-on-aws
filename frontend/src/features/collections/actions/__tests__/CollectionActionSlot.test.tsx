import type { ReactNode } from 'react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

const m = vi.hoisted(() => ({
  type: undefined as unknown,
  run: vi.fn(),
  push: vi.fn(),
}));

vi.mock('../../api', () => ({
  useCollectionType: () => ({ data: m.type, isLoading: false, isError: false }),
  useRunCollectionAction: () => ({ mutateAsync: m.run, isPending: false }),
}));
vi.mock('@tanstack/react-router', () => ({
  useRouter: () => ({ history: { push: m.push } }),
  Link: ({ children }: { children: ReactNode }) => <a href="/x">{children}</a>,
}));
vi.mock('@/features/auth', () => ({ useAuthUser: () => ({ tenantId: 'tenant-123' }) }));
vi.mock('../ActionRunStatus', () => ({
  ActionRunStatus: ({ outcome, label }: { outcome: { kind: string } | null; label: string }) =>
    outcome ? <div data-testid="status">{`${outcome.kind}:${label}`}</div> : null,
}));
vi.mock('@/shared/components/ui/primitives', async (importOriginal) => ({
  ...(await importOriginal<object>()),
  toast: { success: vi.fn(), error: vi.fn() },
}));

import { AbilityContext, createAbilityFor } from '@/authorization/ability';
import { PathMapProvider } from '@/shared/components/navigation/spaceLinks';
import { createUser } from '@/authorization/__tests__/fixtures';
import { makeCollection } from '../../__tests__/fixtures';
import { toCollectionSummary } from '../../mappers';
import { CollectionActionSlot } from '../CollectionActionSlot';

const pipeline = (id: string, input: 'collection' | 'items', requires = 'collections:read') => ({
  id,
  label: `Label ${id}`,
  requires,
  target: { kind: 'pipeline', pipelineId: 'p-1', input },
});

function renderSlot(ui: ReactNode, scopes = ['collections:read', 'collections.items:list']) {
  return render(
    <AbilityContext.Provider value={createAbilityFor(createUser({ scopes }))}>
      {ui}
    </AbilityContext.Provider>
  );
}

const collection = toCollectionSummary(makeCollection());

beforeEach(() => {
  vi.clearAllMocks();
  m.type = {
    typeId: 'default',
    actions: {
      toolbar: [
        pipeline('export', 'collection'),
        pipeline('edit-only', 'collection', 'collections:update'),
        {
          id: 'open',
          label: 'Open report',
          requires: 'collections:read',
          target: { kind: 'link', route: '/reports/{collectionId}' },
        },
      ],
      itemMenu: [],
      bulkBar: [pipeline('tag', 'items')],
    },
  };
});

describe('CollectionActionSlot', () => {
  it('renders nothing when the type has no action in the slot', () => {
    renderSlot(<CollectionActionSlot slot="itemMenu" collection={collection} />);
    expect(screen.queryByTestId('collection-actions-itemMenu')).toBeNull();
  });

  it('keeps an action the caller may not run, marked aria-disabled', async () => {
    const viewerLevel = toCollectionSummary(
      makeCollection({
        myPermission: { level: 'viewer', sourceId: null, inherited: false, canDelete: false },
      })
    );
    renderSlot(<CollectionActionSlot slot="toolbar" collection={viewerLevel} />, [
      'collections:read',
      'collections:update',
    ]);
    const blocked = screen.getByTestId('collection-action-edit-only');
    expect(blocked).toHaveAttribute('aria-disabled', 'true');
    await userEvent.click(blocked);
    expect(m.run).not.toHaveBeenCalled();
  });

  it('runs a pipeline action and follows the started execution', async () => {
    m.run.mockResolvedValue({ executionId: 'ex-1' });
    renderSlot(<CollectionActionSlot slot="toolbar" collection={collection} />);
    await userEvent.click(screen.getByTestId('collection-action-export'));
    expect(m.run).toHaveBeenCalledWith({
      collectionId: collection.id,
      actionId: 'export',
      data: undefined,
    });
    await waitFor(() =>
      expect(screen.getByTestId('status')).toHaveTextContent('execution:Label export')
    );
  });

  it('sends the selected items for a bulk action and follows the run group', async () => {
    m.run.mockResolvedValue({ runGroupId: 'rg-1' });
    renderSlot(
      <CollectionActionSlot
        slot="bulkBar"
        collection={collection}
        selection={['ASSET#1', 'ASSET#2']}
      />
    );
    await userEvent.click(screen.getByTestId('collection-action-tag'));
    expect(m.run).toHaveBeenCalledWith({
      collectionId: collection.id,
      actionId: 'tag',
      data: { itemRefs: ['ASSET#1', 'ASSET#2'] },
    });
    await waitFor(() => expect(screen.getByTestId('status')).toHaveTextContent('runGroup'));
  });

  it('disables a bulk action while nothing is selected', async () => {
    renderSlot(<CollectionActionSlot slot="bulkBar" collection={collection} />);
    const button = screen.getByTestId('collection-action-tag');
    expect(button).toHaveAttribute('aria-disabled', 'true');
    await userEvent.click(button);
    expect(m.run).not.toHaveBeenCalled();
  });

  it('navigates for a link action without calling the run route', async () => {
    renderSlot(<CollectionActionSlot slot="toolbar" collection={collection} />);
    await userEvent.click(screen.getByTestId('collection-action-open'));
    expect(m.push).toHaveBeenCalledWith(`/reports/${collection.id}`);
    expect(m.run).not.toHaveBeenCalled();
    expect(screen.queryByTestId('status')).toBeNull();
  });

  it('inside a Space that re-hosts the pages, a link action opens the Space address', async () => {
    (
      m.type as { actions: { toolbar: { target: { route: string } }[] } }
    ).actions.toolbar[2].target.route = '/collections/{collectionId}';
    renderSlot(
      <PathMapProvider
        map={[{ from: '/collections/$collectionId', to: '/s/library/collections/$collectionId' }]}
      >
        <CollectionActionSlot slot="toolbar" collection={collection} />
      </PathMapProvider>
    );
    await userEvent.click(screen.getByTestId('collection-action-open'));
    expect(m.push).toHaveBeenCalledWith(`/s/library/collections/${collection.id}`);
  });
});
