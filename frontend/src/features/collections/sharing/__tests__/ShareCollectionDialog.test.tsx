import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key} ${Object.values(vars).join(' ')}` : key,
  }),
}));

vi.mock('@/shared/components/ui/primitives', async (importOriginal) => ({
  ...(await importOriginal<typeof import('@/shared/components/ui/primitives')>()),
  toast: { success: vi.fn(), error: vi.fn() },
}));

vi.mock('@tanstack/react-router', () => ({
  Link: ({
    to,
    params,
    children,
  }: {
    to: string;
    params: Record<string, string>;
    children: React.ReactNode;
  }) => (
    <a href={to.replace('$collectionId', params.collectionId)} data-testid="source-link">
      {children}
    </a>
  ),
}));

vi.mock('../../components/PrincipalPicker', () => ({
  PrincipalPicker: ({
    principalType,
    onChange,
    isDisabled,
  }: {
    principalType: 'user' | 'team';
    onChange: (s: { id: string; type: 'user' | 'team'; label: string }) => void;
    isDisabled?: boolean;
  }) => (
    <button
      disabled={isDisabled}
      onClick={() => onChange({ id: `${principalType}-7`, type: principalType, label: 'Pat' })}
    >
      pick-{principalType}
    </button>
  ),
}));

const m = vi.hoisted(() => ({
  listing: undefined as unknown,
  collection: undefined as unknown,
  put: vi.fn(),
  remove: vi.fn(),
  inherit: vi.fn(),
  transfer: vi.fn(),
  reassign: vi.fn(),
}));

vi.mock('../../api', () => ({
  useCollectionGrants: () => ({ data: m.listing, isLoading: false, isError: false }),
  useCollection: () => ({ data: m.collection }),
  useShareablePrincipals: () => ({
    data: {
      users: [{ id: 'u-2', name: 'Sam' }],
      teams: [{ id: 't-1', name: 'Editors' }],
      truncated: { users: false, teams: false },
    },
  }),
  usePutGrant: () => ({ mutate: m.put, isPending: false }),
  useRemoveGrant: () => ({ mutate: m.remove, isPending: false }),
  useSetInheritance: () => ({ mutate: m.inherit, isPending: false }),
  useTransferOwner: () => ({ mutate: m.transfer, isPending: false }),
  useReassignCollection: () => ({ mutate: m.reassign, isPending: false }),
}));

import { ShareCollectionDialog } from '../ShareCollectionDialog';

const grant = (overrides: Record<string, unknown>) => ({
  granteeKind: 'user',
  granteeId: 'u-2',
  level: 'viewer',
  expiresAt: null,
  grantedBy: 'u-1',
  grantedAt: '2026-01-01T00:00:00Z',
  active: true,
  inherited: false,
  sourceCollectionId: null,
  sourceCollectionName: null,
  ...overrides,
});

function arrange(listing: Record<string, unknown> = {}, collection: Record<string, unknown> = {}) {
  m.listing = {
    items: [],
    inherit: true,
    owner: { kind: 'user', id: 'u-1' },
    tenantWideAllowed: true,
    grantCount: 0,
    limit: 100,
    version: 3,
    ...listing,
  };
  m.collection = {
    id: 'c-1',
    parentId: 'p-1',
    version: 3,
    myPermission: { level: 'owner', sourceId: null, inherited: false, canDelete: true },
    ...collection,
  };
  render(
    <ShareCollectionDialog isOpen onClose={vi.fn()} collectionId="c-1" collectionName="Trip" />
  );
  return userEvent.setup();
}

beforeEach(() => vi.clearAllMocks());

describe('ShareCollectionDialog: rows', () => {
  it('shows inherited rows read only, linked to the collection that holds the grant', () => {
    arrange({
      items: [
        grant({}),
        grant({
          granteeKind: 'team',
          granteeId: 't-1',
          level: 'editor',
          inherited: true,
          sourceCollectionId: 'p-1',
          sourceCollectionName: 'Parent',
        }),
      ],
      grantCount: 1,
    });

    const [directRow] = screen.getAllByTestId('grant-row');
    expect(within(directRow).getByText('Sam')).toBeVisible();
    expect(within(directRow).getByTestId('grant-level-select')).toBeInTheDocument();

    const inheritedRow = screen.getByTestId('grant-row-inherited');
    expect(within(inheritedRow).getByText('Editors')).toBeVisible();
    expect(within(inheritedRow).getByTestId('grant-level')).toHaveTextContent(
      'SHARE.PERMISSION.EDITOR'
    );
    expect(within(inheritedRow).queryByTestId('grant-level-select')).not.toBeInTheDocument();
    expect(within(inheritedRow).queryByTestId('share-remove')).not.toBeInTheDocument();
    expect(within(inheritedRow).getByTestId('source-link')).toHaveAttribute(
      'href',
      '/collections/p-1'
    );
    expect(within(inheritedRow).getByTestId('source-link')).toHaveTextContent('Parent');
  });

  it('removes a direct grant', async () => {
    const user = arrange({ items: [grant({})], grantCount: 1 });
    await user.click(screen.getByTestId('share-remove'));
    expect(m.remove).toHaveBeenCalledWith(
      { collectionId: 'c-1', granteeKind: 'user', granteeId: 'u-2' },
      expect.anything()
    );
  });

  it('marks an expired grant as not in effect', () => {
    arrange({
      items: [grant({ expiresAt: '2025-01-01T00:00:00Z', active: false })],
      grantCount: 1,
    });
    expect(screen.getByText('SHARING.INACTIVE')).toBeVisible();
  });

  it('is read only for a caller who cannot share', () => {
    arrange(
      { items: [grant({})], grantCount: 1 },
      { myPermission: { level: 'editor', sourceId: 'p-1', inherited: true, canDelete: false } }
    );
    expect(screen.getByTestId('share-read-only')).toBeVisible();
    expect(screen.queryByTestId('add-grant-form')).not.toBeInTheDocument();
    expect(screen.queryByTestId('tenant-grant-row')).not.toBeInTheDocument();
    expect(screen.getByTestId('grant-level')).toBeVisible();
    expect(screen.queryByTestId('share-remove')).not.toBeInTheDocument();
  });
});

describe('ShareCollectionDialog: adding', () => {
  it('grants a person a level with an expiry', async () => {
    const user = arrange();
    await user.click(within(screen.getByTestId('add-grant-form')).getByText('pick-user'));
    await user.type(screen.getByTestId('share-expires'), '2030-05-01');
    await user.click(screen.getByTestId('share-add'));
    expect(m.put).toHaveBeenCalledWith(
      {
        collectionId: 'c-1',
        granteeKind: 'user',
        granteeId: 'user-7',
        data: { level: 'viewer', expiresAt: '2030-05-01T23:59:59.000Z' },
      },
      expect.anything()
    );
  });

  it('shows the count and stops adding at the limit', () => {
    arrange({ grantCount: 100 });
    expect(screen.getByTestId('grant-count')).toHaveTextContent('SHARING.COUNT 100 100');
    expect(screen.getByTestId('grant-count')).toHaveTextContent('SHARING.LIMIT_REACHED');
    expect(screen.getByTestId('share-add')).toBeDisabled();
  });

  it('warns when the limit is near', () => {
    arrange({ grantCount: 95 });
    expect(screen.getByTestId('grant-count')).toHaveTextContent('SHARING.LIMIT_NEAR');
    expect(screen.getByTestId('share-add')).toBeDisabled();
  });

  it('turns an API refusal into a message', async () => {
    const user = arrange();
    m.put.mockImplementation((_args, callbacks) =>
      callbacks.onError({ code: 'GRANT_LIMIT_EXCEEDED', status: 400 })
    );
    await user.click(within(screen.getByTestId('add-grant-form')).getByText('pick-user'));
    await user.click(screen.getByTestId('share-add'));
    expect(screen.getByTestId('share-error')).toHaveTextContent('SHARING.ERROR.LIMIT');
  });
});

describe('ShareCollectionDialog: everyone in this tenant', () => {
  it('sets a level up to editor, and removes the grant for no access', async () => {
    const user = arrange();
    await user.click(screen.getByTestId('tenant-grant-level'));
    expect(screen.getAllByRole('option').map((o) => o.textContent)).toEqual([
      'SHARING.TENANT_NONE',
      'SHARE.PERMISSION.VIEWER',
      'SHARE.PERMISSION.CONTRIBUTOR',
      'SHARE.PERMISSION.EDITOR',
    ]);
    await user.click(screen.getByRole('option', { name: 'SHARE.PERMISSION.EDITOR' }));
    expect(m.put).toHaveBeenCalledWith(
      {
        collectionId: 'c-1',
        granteeKind: 'tenant',
        granteeId: 'tenant',
        data: { level: 'editor', expiresAt: null },
      },
      expect.anything()
    );
  });

  it('removes an existing tenant grant when set to no access', async () => {
    const user = arrange({
      items: [grant({ granteeKind: 'tenant', granteeId: 'tn-1', level: 'viewer' })],
      grantCount: 1,
    });
    await user.click(screen.getByTestId('tenant-grant-level'));
    await user.click(screen.getByRole('option', { name: 'SHARING.TENANT_NONE' }));
    expect(m.remove).toHaveBeenCalledWith(
      { collectionId: 'c-1', granteeKind: 'tenant', granteeId: 'tenant' },
      expect.anything()
    );
    // The tenant grant is not repeated in the people list.
    expect(screen.queryByTestId('grant-row')).not.toBeInTheDocument();
  });

  it('is disabled, with the reason, when the tenant setting is off', () => {
    arrange({ tenantWideAllowed: false });
    expect(screen.getByTestId('tenant-grant-row')).toBeInTheDocument();
    expect(screen.getByTestId('tenant-disabled')).toHaveTextContent('SHARING.TENANT_OFF');
    expect(within(screen.getByTestId('tenant-grant-row')).getByRole('button')).toBeDisabled();
  });

  it('says an existing grant has no effect while the setting is off', () => {
    arrange({
      tenantWideAllowed: false,
      items: [grant({ granteeKind: 'tenant', granteeId: 'tn-1', active: false })],
      grantCount: 1,
    });
    expect(screen.getByTestId('tenant-disabled')).toHaveTextContent('SHARING.TENANT_OFF_EXISTING');
  });
});

describe('ShareCollectionDialog: inheritance', () => {
  it('stops inheriting from the parent', async () => {
    const user = arrange();
    await user.click(screen.getByRole('switch', { name: 'SHARING.INHERIT' }));
    expect(m.inherit).toHaveBeenCalledWith(
      { collectionId: 'c-1', inherit: false },
      expect.anything()
    );
  });

  it('has no switch on a root collection', () => {
    arrange({}, { parentId: null });
    expect(screen.queryByTestId('inheritance')).not.toBeInTheDocument();
  });
});

describe('ShareCollectionDialog: ownership', () => {
  it('transfers to a person after a confirmation, against the collection version', async () => {
    const user = arrange();
    const owner = screen.getByTestId('owner-transfer');
    expect(within(owner).getByTestId('owner-current')).toHaveTextContent('SHARING.OWNER_IS');

    await user.click(within(owner).getByText('pick-user'));
    await user.click(within(owner).getByTestId('owner-transfer-start'));
    expect(m.transfer).not.toHaveBeenCalled();
    expect(within(owner).getByTestId('owner-confirm')).toHaveTextContent(
      'SHARING.TRANSFER_CONFIRM'
    );

    await user.click(within(owner).getByTestId('owner-confirm-yes'));
    expect(m.transfer).toHaveBeenCalledWith(
      {
        collectionId: 'c-1',
        data: { owner: { kind: 'user', id: 'user-7' }, expectedVersion: 3 },
      },
      expect.anything()
    );
  });

  it('shows who may transfer to someone who cannot', () => {
    arrange(
      {},
      { myPermission: { level: 'admin', sourceId: 'p-1', inherited: true, canDelete: false } }
    );
    expect(screen.getByTestId('owner-no-access')).toHaveTextContent('SHARING.OWNER_ONLY');
    expect(screen.queryByTestId('owner-transfer-start')).not.toBeInTheDocument();
  });

  it('reassigns an orphaned collection through the admin route', async () => {
    const user = arrange({ owner: { kind: 'tenant', id: 'tn-1' } });
    const owner = screen.getByTestId('owner-transfer');
    expect(within(owner).getByTestId('owner-current')).toHaveTextContent('SHARING.OWNER_ORPHANED');

    await user.click(within(owner).getByText('pick-user'));
    await user.click(within(owner).getByTestId('owner-transfer-start'));
    await user.click(within(owner).getByTestId('owner-confirm-yes'));

    expect(m.transfer).not.toHaveBeenCalled();
    expect(m.reassign).toHaveBeenCalledWith(
      { collectionId: 'c-1', data: { owner: { kind: 'user', id: 'user-7' } } },
      expect.anything()
    );
  });

  it('explains a refused team transfer', async () => {
    const user = arrange();
    m.transfer.mockImplementation((_args, callbacks) =>
      callbacks.onError({ code: 'NOT_TEAM_MEMBER', status: 403 })
    );
    const owner = screen.getByTestId('owner-transfer');
    await user.click(within(owner).getByText('pick-user'));
    await user.click(within(owner).getByTestId('owner-transfer-start'));
    await user.click(within(owner).getByTestId('owner-confirm-yes'));
    expect(within(owner).getByTestId('owner-error')).toHaveTextContent(
      'SHARING.ERROR.NOT_TEAM_MEMBER'
    );
  });
});
