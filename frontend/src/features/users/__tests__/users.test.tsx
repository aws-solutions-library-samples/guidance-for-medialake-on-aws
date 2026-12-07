/**
 * Users Feature — Component Tests
 *
 * Tests UsersList (data-grid), CreateUserDialog, DeleteUserDialog, UsersPage
 * for rendering, empty/loading states, form validation, permission gating,
 * and i18n usage.
 */

import { render, screen, fireEvent, within, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, it, expect, vi, beforeEach } from 'vitest';

// Mocks

const mockUseUsers = vi.fn();
const mockUseUsersInfinite = vi.fn();
const mockUseCreateUser = vi.fn();
const mockUseDeleteUser = vi.fn();
const mockUseEnableUser = vi.fn();
const mockUseDisableUser = vi.fn();
const mockUseResetUserPassword = vi.fn();
const mockUseAvailableTenants = vi.fn();
const mockUseAvailableTeams = vi.fn();
const mockBatchEnable = vi.fn();
const mockBatchDisable = vi.fn();
const mockBatchDelete = vi.fn();

vi.mock('../api', () => ({
  useUsers: (...args: unknown[]) => mockUseUsers(...args),
  useUsersInfinite: (...args: unknown[]) => mockUseUsersInfinite(...args),
  USERS_PAGE_SIZE: 50,
  useCreateUser: () => mockUseCreateUser(),
  useDeleteUser: () => mockUseDeleteUser(),
  useEnableUser: () => mockUseEnableUser(),
  useDisableUser: () => mockUseDisableUser(),
  useResetUserPassword: () => mockUseResetUserPassword(),
  useAvailableTenants: () => mockUseAvailableTenants(),
  useAvailableTeams: () => mockUseAvailableTeams(),
  useBatchEnableUsers: () => mockBatchEnable(),
  useBatchDisableUsers: () => mockBatchDisable(),
  useBatchDeleteUsers: () => mockBatchDelete(),
}));

// Track all t() calls to verify i18n usage
const tCalls: string[] = [];
const mockT = (key: string) => {
  tCalls.push(key);
  return key;
};

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: mockT,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    changeLanguage: vi.fn(),
    isRTL: false,
    ready: true,
  }),
}));

vi.mock('@/hooks/useI18n', () => ({
  useI18n: () => ({
    t: mockT,
    i18n: { language: 'en', dir: () => 'ltr', changeLanguage: vi.fn() },
    currentLanguage: 'en',
    changeLanguage: vi.fn(),
    isRTL: false,
    ready: true,
  }),
}));

// Controllable permission check for the grid's row-action gating tests.
const mockCan = vi.fn().mockReturnValue(true);
vi.mock('@/authorization', async () => {
  const { createContext } = await import('react');
  return {
    RequirePermission: ({ children }: { children: React.ReactNode }) => <>{children}</>,
    PermissionGate: ({ children }: { children: React.ReactNode }) => <>{children}</>,
    usePermission: () => ({ can: mockCan }),
    // The signed-in admin. Rows for this id must not offer delete or disable.
    UserContext: createContext({ userId: 'usr-self' }),
  };
});

vi.mock('@/utils/logger', () => ({
  logger: {
    debug: vi.fn(),
    info: vi.fn(),
    warn: vi.fn(),
    error: vi.fn(),
  },
}));

vi.mock('@tanstack/react-query', async () => {
  const actual = await vi.importActual('@tanstack/react-query');
  return {
    ...actual,
    QueryErrorResetBoundary: ({
      children,
    }: {
      children: (props: { reset: () => void }) => React.ReactNode;
    }) => children({ reset: vi.fn() }),
  };
});

vi.mock('@/shared/components/errors', () => ({
  FeatureErrorBoundary: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));

// jsdom has no layout, so the real virtualizer measures a zero-height scroller and
// renders 0 rows. `UsersList` virtualizes from the first row (`virtualizationThreshold: 0`),
// so without this every row assertion below would fail on an empty body. Mocked to a
// fixed window, matching the approach in the data-grid's own VirtualBody tests.
vi.mock('@tanstack/react-virtual', () => ({
  useVirtualizer: () => ({
    getTotalSize: () => 2000,
    getVirtualItems: () =>
      Array.from({ length: 12 }, (_, index) => ({
        index,
        start: index * 57,
        size: 57,
        key: index,
      })),
    scrollToIndex: vi.fn(),
    measureElement: () => {},
  }),
}));

// Imports (after mocks)

import { UsersList } from '../components/UsersList';
import { DeleteUserDialog } from '../components/DeleteUserDialog';
import { ResetPasswordDialog } from '../components/ResetPasswordDialog';
import { CreateUserDialog } from '../components/CreateUserDialog';
import type { UserSummary } from '../types/users.types';

// Fixtures

function createUser(overrides: Partial<UserSummary> = {}): UserSummary {
  return {
    userId: 'usr-abc123',
    email: 'test@example.com',
    givenName: 'John',
    familyName: 'Doe',
    userStatus: 'CONFIRMED',
    enabled: true,
    tenantId: 'default',
    createdAt: '2026-01-01T00:00:00Z',
    updatedAt: '2026-01-01T00:00:00Z',
    ...overrides,
  };
}

// UsersList — data-grid rows & actions

/**
 * Shape the mocked `useUsersInfinite` returns.
 *
 * `UsersList` is server-mode now: it owns its own cursor-paged query rather than
 * receiving a `users` array, so the fixtures are injected through the hook.
 */
function mockUsersQuery(
  users: UserSummary[],
  overrides: Record<string, unknown> = {}
): Record<string, unknown> {
  return {
    data: {
      pages: [
        {
          data: {
            items: users,
            pagination: { nextCursor: null, hasMore: false, pageSize: 50 },
          },
        },
      ],
      pageParams: [undefined],
    },
    isLoading: false,
    isFetching: false,
    isError: false,
    error: null,
    hasNextPage: false,
    isFetchingNextPage: false,
    fetchNextPage: vi.fn(),
    refetch: vi.fn(),
    dataUpdatedAt: 1,
    ...overrides,
  };
}

function renderList(
  users: UserSummary[],
  overrides: Partial<React.ComponentProps<typeof UsersList>> = {},
  queryOverrides: Record<string, unknown> = {}
) {
  mockUseUsersInfinite.mockReturnValue(mockUsersQuery(users, queryOverrides));
  return render(
    <UsersList
      onToggleStatus={vi.fn()}
      onResetPassword={vi.fn()}
      onDelete={vi.fn()}
      onOpenDetails={vi.fn()}
      togglingUserId={null}
      {...overrides}
    />
  );
}

/**
 * Render and wait for the grid body.
 *
 * The virtualized body is lazy-loaded behind `Suspense`, so a synchronous
 * `getByRole('grid')` sees the fallback spinner rather than the rows.
 */
async function renderRows(
  users: UserSummary[],
  overrides: Partial<React.ComponentProps<typeof UsersList>> = {},
  queryOverrides: Record<string, unknown> = {}
) {
  const result = renderList(users, overrides, queryOverrides);
  await screen.findByRole('grid');
  return result;
}

describe('UsersList (data-grid rows & actions)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    tCalls.length = 0;
    mockCan.mockReturnValue(true);
    mockBatchEnable.mockReturnValue({ mutateAsync: vi.fn(), isPending: false });
    mockBatchDisable.mockReturnValue({ mutateAsync: vi.fn(), isPending: false });
    mockBatchDelete.mockReturnValue({ mutateAsync: vi.fn(), isPending: false });
  });

  it('renders user name and email in the grid', async () => {
    await renderRows([createUser()]);

    expect(screen.getByRole('grid')).toBeInTheDocument();
    expect(screen.getByText('John Doe')).toBeInTheDocument();
    expect(screen.getByText('test@example.com')).toBeInTheDocument();
  });

  it('falls back to email when name is missing', async () => {
    await renderRows([createUser({ givenName: null, familyName: null })]);

    // Email appears as the display name and in the email column
    const emailElements = screen.getAllByText('test@example.com');
    expect(emailElements.length).toBeGreaterThanOrEqual(1);
  });

  // Status chips are asserted WITHIN the grid — the toolbar's status filter
  // options reuse the same i18n keys, so a global query would find both.
  it('shows enabled status chip for enabled user', async () => {
    await renderRows([createUser({ enabled: true })]);
    expect(within(screen.getByRole('grid')).getByText('USERS.STATUS_ENABLED')).toBeInTheDocument();
  });

  it('shows disabled status chip for disabled user', async () => {
    await renderRows([createUser({ enabled: false })]);
    expect(within(screen.getByRole('grid')).getByText('USERS.STATUS_DISABLED')).toBeInTheDocument();
  });

  it('shows pending chip for FORCE_CHANGE_PASSWORD status', async () => {
    await renderRows([createUser({ userStatus: 'FORCE_CHANGE_PASSWORD' })]);
    expect(within(screen.getByRole('grid')).getByText('USERS.STATUS_PENDING')).toBeInTheDocument();
  });

  // Row actions render behind a kebab menu (rowActionsVariant: 'menu') so the
  // grid matches the AI Models catalog. Open the menu, then act on the item.
  const openRowMenu = async () => {
    const user = userEvent.setup();
    // The virtualized body is lazy; the kebab does not exist until it resolves.
    await screen.findByRole('grid');
    await user.click(screen.getByRole('button', { name: 'ACTIONS.MENU_LABEL' }));
    return user;
  };

  it('calls onToggleStatus when the disable action is clicked', async () => {
    const onToggle = vi.fn();
    const user = createUser({ enabled: true });
    renderList([user], { onToggleStatus: onToggle });

    const ue = await openRowMenu();
    await ue.click(screen.getByRole('menuitem', { name: 'USERS.DISABLE_USER' }));
    expect(onToggle).toHaveBeenCalledWith(user);
  });

  it('shows the enable action for a disabled user', async () => {
    const onToggle = vi.fn();
    const user = createUser({ enabled: false });
    renderList([user], { onToggleStatus: onToggle });

    const ue = await openRowMenu();
    expect(screen.queryByRole('menuitem', { name: 'USERS.DISABLE_USER' })).toBeNull();
    await ue.click(screen.getByRole('menuitem', { name: 'USERS.ENABLE_USER' }));
    expect(onToggle).toHaveBeenCalledWith(user);
  });

  it('calls onResetPassword with the row when the reset action is clicked', async () => {
    const onReset = vi.fn();
    const user = createUser();
    renderList([user], { onResetPassword: onReset });

    const ue = await openRowMenu();
    await ue.click(screen.getByRole('menuitem', { name: 'USERS.RESET_PASSWORD' }));
    // The whole row, not just the id: the page no longer holds a local array to
    // look an id up in.
    expect(onReset).toHaveBeenCalledWith(user);
  });

  it('calls onDelete when the delete action is clicked', async () => {
    const onDelete = vi.fn();
    renderList([createUser()], { onDelete });

    const ue = await openRowMenu();
    await ue.click(screen.getByRole('menuitem', { name: 'USERS.DELETE_USER' }));
    expect(onDelete).toHaveBeenCalledWith(expect.objectContaining({ userId: 'usr-abc123' }));
  });

  it('disables the toggle only on the row being toggled', async () => {
    renderList([createUser()], { togglingUserId: 'usr-abc123' });
    await openRowMenu();
    expect(screen.getByRole('menuitem', { name: 'USERS.DISABLE_USER' })).toHaveAttribute(
      'aria-disabled',
      'true'
    );
  });

  it('hides gated actions when the user lacks permission', async () => {
    mockCan.mockReturnValue(false);
    renderList([createUser()]);

    await openRowMenu();
    expect(screen.queryByRole('menuitem', { name: 'USERS.DISABLE_USER' })).toBeNull();
    expect(screen.queryByRole('menuitem', { name: 'USERS.ENABLE_USER' })).toBeNull();
    expect(screen.queryByRole('menuitem', { name: 'USERS.DELETE_USER' })).toBeNull();
    // Reset needs users:update on the API, so it is gated the same way.
    expect(screen.queryByRole('menuitem', { name: 'USERS.RESET_PASSWORD' })).toBeNull();
    // Viewing details needs only the list access the page already has.
    expect(screen.getByRole('menuitem', { name: 'USERS.DETAILS.OPEN' })).toBeInTheDocument();
  });

  it('offers Resend Invitation (not Reset Password) for a user who never signed in', async () => {
    // The backend answers `reset-password` for a pending user by re-issuing the
    // invitation, because there is no password to reset. The label has to match
    // what will actually happen.
    await renderRows([createUser({ userStatus: 'FORCE_CHANGE_PASSWORD' })]);

    await openRowMenu();
    expect(screen.getByRole('menuitem', { name: 'USERS.RESEND_INVITE' })).toBeInTheDocument();
    expect(screen.queryByRole('menuitem', { name: 'USERS.RESET_PASSWORD' })).toBeNull();
  });

  it('treats RESET_REQUIRED as pending too', async () => {
    await renderRows([createUser({ userStatus: 'RESET_REQUIRED' })]);

    await openRowMenu();
    expect(screen.getByRole('menuitem', { name: 'USERS.RESEND_INVITE' })).toBeInTheDocument();
  });

  it('offers Reset Password (not Resend Invitation) for a confirmed user', async () => {
    await renderRows([createUser({ userStatus: 'CONFIRMED' })]);

    await openRowMenu();
    expect(screen.getByRole('menuitem', { name: 'USERS.RESET_PASSWORD' })).toBeInTheDocument();
    expect(screen.queryByRole('menuitem', { name: 'USERS.RESEND_INVITE' })).toBeNull();
  });

  it('both paths call the same handler with the row', async () => {
    const onReset = vi.fn();
    const pending = createUser({ userStatus: 'FORCE_CHANGE_PASSWORD' });
    await renderRows([pending], { onResetPassword: onReset });

    const ue = await openRowMenu();
    await ue.click(screen.getByRole('menuitem', { name: 'USERS.RESEND_INVITE' }));
    expect(onReset).toHaveBeenCalledWith(pending);
  });

  it('renders avatar initial from first name', async () => {
    await renderRows([createUser({ givenName: 'Alice' })]);
    expect(screen.getByText('A')).toBeInTheDocument();
  });

  it('sends the search text to the server as `q`, not filtering loaded rows', async () => {
    // The point of the migration: with a cursor-paged list, filtering the loaded
    // array would answer "no results" for a user who simply has not loaded yet.
    renderList([createUser({ givenName: 'Alice', familyName: 'Smith' })]);

    fireEvent.change(screen.getByPlaceholderText('USERS.FILTERS.SEARCH_PLACEHOLDER'), {
      target: { value: 'alice' },
    });

    // Debounced, so the param arrives after the configured delay rather than on
    // the keystroke.
    await waitFor(() =>
      expect(mockUseUsersInfinite).toHaveBeenCalledWith(
        expect.objectContaining({ q: 'alice', pageSize: 50 })
      )
    );
  });

  it('does not filter the loaded rows in the browser', async () => {
    // Rows arrive already filtered by the server, so whatever the hook returns is
    // what renders — a stale client-side predicate would double-filter them out.
    await renderRows([
      createUser({ userId: 'u1', givenName: 'Alice', familyName: 'Smith', email: 'a@x.com' }),
      createUser({ userId: 'u2', givenName: 'Bob', familyName: 'Jones', email: 'b@x.com' }),
    ]);

    fireEvent.change(screen.getByPlaceholderText('USERS.FILTERS.SEARCH_PLACEHOLDER'), {
      target: { value: 'alice' },
    });

    expect(screen.getByText('Alice Smith')).toBeInTheDocument();
    expect(screen.getByText('Bob Jones')).toBeInTheDocument();
  });

  it('requests the configured page size', () => {
    renderList([createUser()]);
    expect(mockUseUsersInfinite).toHaveBeenCalledWith(expect.objectContaining({ pageSize: 50 }));
  });

  it('uses i18n keys for all displayed strings', async () => {
    await renderRows([createUser()]);

    expect(tCalls).toContain('USERS.STATUS_ENABLED');
    expect(tCalls).toContain('USERS.DISABLE_USER');
    expect(tCalls).toContain('USERS.RESET_PASSWORD');
    expect(tCalls).toContain('USERS.DELETE_USER');
    expect(tCalls).toContain('USERS.FILTERS.SEARCH_LABEL');
    expect(tCalls).toContain('USERS.FILTERS.STATUS_LABEL');
  });
});

// UsersList Tests

describe('UsersList', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    tCalls.length = 0;
    mockCan.mockReturnValue(true);
    mockBatchEnable.mockReturnValue({ mutateAsync: vi.fn(), isPending: false });
    mockBatchDisable.mockReturnValue({ mutateAsync: vi.fn(), isPending: false });
    mockBatchDelete.mockReturnValue({ mutateAsync: vi.fn(), isPending: false });
  });

  it('renders loading state with spinner', () => {
    renderList([], {}, { isLoading: true, data: undefined });

    const statusElements = screen.getAllByRole('status');
    expect(statusElements.length).toBeGreaterThanOrEqual(1);
  });

  it('renders empty state when no users exist', () => {
    renderList([]);

    expect(screen.getByText('USERS.NO_USERS')).toBeInTheDocument();
  });

  it('keeps the filter bar reachable when the fetch fails', () => {
    // The component used to `return` early on failure, which took the toolbar and
    // filters off screen with it — leaving no way to change the query that failed.
    renderList([], {}, { isError: true, error: new Error('boom'), data: undefined });

    expect(screen.getByText('USERS.LOAD_ERROR')).toBeInTheDocument();
    expect(screen.getByPlaceholderText('USERS.FILTERS.SEARCH_PLACEHOLDER')).toBeInTheDocument();
  });

  it('renders user rows when users exist', async () => {
    await renderRows([
      createUser({ userId: 'u1', givenName: 'Alice', familyName: 'Smith' }),
      createUser({ userId: 'u2', givenName: 'Bob', familyName: 'Jones' }),
    ]);

    expect(screen.getByText('Alice Smith')).toBeInTheDocument();
    expect(screen.getByText('Bob Jones')).toBeInTheDocument();
  });

  it('reports the loaded count and whether more pages remain', () => {
    const onLoadedChange = vi.fn();
    renderList([createUser({ userId: 'u1' })], { onLoadedChange }, { hasNextPage: true });

    // `hasMore` is what lets the heading say "1+" instead of claiming a total the
    // API never returns.
    expect(onLoadedChange).toHaveBeenCalledWith({ loaded: 1, hasMore: true });
  });

  it('uses i18n keys for empty state', () => {
    renderList([]);

    expect(tCalls).toContain('USERS.NO_USERS');
  });
});

// ResetPasswordDialog Tests

describe('ResetPasswordDialog', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    tCalls.length = 0;
  });

  it('names a password reset for a user who has signed in', () => {
    render(
      <ResetPasswordDialog
        isOpen
        onClose={vi.fn()}
        onConfirm={vi.fn()}
        isPending={false}
        email="a@example.com"
      />
    );

    expect(screen.getAllByText('USERS.RESET_PASSWORD').length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText('USERS.CONFIRM_RESET')).toBeInTheDocument();
    expect(screen.queryByText('USERS.RESEND_INVITE')).toBeNull();
  });

  it('names an invitation resend for a user who never signed in', () => {
    // The backend answers the same endpoint by re-issuing the invitation, so
    // promising a "password reset" here would describe the wrong thing.
    render(
      <ResetPasswordDialog
        isOpen
        onClose={vi.fn()}
        onConfirm={vi.fn()}
        isPending={false}
        email="a@example.com"
        isInvitePending
      />
    );

    expect(screen.getAllByText('USERS.RESEND_INVITE').length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText('USERS.CONFIRM_RESEND_INVITE')).toBeInTheDocument();
    expect(screen.queryByText('USERS.RESET_PASSWORD')).toBeNull();
  });

  it('shows the target email so the admin confirms the right account', () => {
    render(
      <ResetPasswordDialog
        isOpen
        onClose={vi.fn()}
        onConfirm={vi.fn()}
        isPending={false}
        email="target@example.com"
        isInvitePending
      />
    );

    expect(screen.getByText('target@example.com')).toBeInTheDocument();
  });
});

// DeleteUserDialog Tests

describe('DeleteUserDialog', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    tCalls.length = 0;
  });

  it('renders confirmation text and warning', () => {
    render(
      <DeleteUserDialog
        isOpen={true}
        onClose={vi.fn()}
        onConfirm={vi.fn()}
        isPending={false}
        user={createUser()}
      />
    );

    // Title and button both render USERS.DELETE_USER
    const deleteTexts = screen.getAllByText('USERS.DELETE_USER');
    expect(deleteTexts.length).toBeGreaterThanOrEqual(2);
    expect(screen.getByText('USERS.CONFIRM_DELETE')).toBeInTheDocument();
    expect(screen.getByText('common:ERRORS.IRREVERSIBLE')).toBeInTheDocument();
  });

  it('shows cancel and delete buttons', () => {
    render(
      <DeleteUserDialog
        isOpen={true}
        onClose={vi.fn()}
        onConfirm={vi.fn()}
        isPending={false}
        user={createUser()}
      />
    );

    expect(screen.getByText('common:ACTIONS.CANCEL')).toBeInTheDocument();
    // Delete button text (not pending)
    const deleteButtons = screen.getAllByText('USERS.DELETE_USER');
    expect(deleteButtons.length).toBeGreaterThanOrEqual(1);
  });

  it('shows loading text when isPending', () => {
    render(
      <DeleteUserDialog
        isOpen={true}
        onClose={vi.fn()}
        onConfirm={vi.fn()}
        isPending={true}
        user={createUser()}
      />
    );

    expect(screen.getByText('common:LOADING.ACTION')).toBeInTheDocument();
  });

  it('uses i18n keys for all strings', () => {
    render(
      <DeleteUserDialog
        isOpen={true}
        onClose={vi.fn()}
        onConfirm={vi.fn()}
        isPending={false}
        user={createUser()}
      />
    );

    expect(tCalls).toContain('USERS.DELETE_USER');
    expect(tCalls).toContain('USERS.CONFIRM_DELETE');
    expect(tCalls).toContain('common:ERRORS.IRREVERSIBLE');
    expect(tCalls).toContain('common:ACTIONS.CANCEL');
  });
});

describe('UsersList — actions match what the API allows', () => {
  const openRowMenu = async () => {
    const ue = userEvent.setup();
    await screen.findByRole('grid');
    await ue.click(screen.getByRole('button', { name: 'ACTIONS.MENU_LABEL' }));
    return ue;
  };

  beforeEach(() => {
    mockCan.mockReset();
    mockCan.mockReturnValue(true);
  });

  async function menuItems(user: UserSummary) {
    renderList([user]);
    await openRowMenu();
    return screen.getAllByRole('menuitem').map((el) => el.textContent ?? '');
  }

  it('gates enable/disable on users:update, not activate/suspend', async () => {
    mockCan.mockImplementation((action: string) => action === 'update');
    const items = await menuItems(createUser());
    expect(items).toContain('USERS.DISABLE_USER');
    expect(mockCan).not.toHaveBeenCalledWith('activate', 'User');
    expect(mockCan).not.toHaveBeenCalledWith('suspend', 'User');
  });

  it('does not offer delete or disable on your own row', async () => {
    const items = await menuItems(createUser({ userId: 'usr-self' }));
    expect(items).not.toContain('USERS.DELETE_USER');
    expect(items).not.toContain('USERS.DISABLE_USER');
    expect(items).toContain('USERS.DETAILS.OPEN');
  });

  it('does not offer a password reset for disabled accounts', async () => {
    expect(await menuItems(createUser({ enabled: false }))).not.toContain('USERS.RESET_PASSWORD');
  });

  it('does not offer a password reset for SSO accounts and labels them', async () => {
    const items = await menuItems(createUser({ userStatus: 'EXTERNAL_PROVIDER' }));
    expect(items).not.toContain('USERS.RESET_PASSWORD');
    expect(screen.getByText('USERS.STATUS_SSO')).toBeInTheDocument();
  });

  it('names a user with only a first name by that name, not the email', async () => {
    renderList([createUser({ familyName: null })]);
    await waitFor(() => expect(screen.getByText('John')).toBeInTheDocument());
  });
});

describe('DeleteUserDialog — names its target', () => {
  it('shows the name and email of the user being deleted', () => {
    render(
      <DeleteUserDialog
        isOpen={true}
        onClose={vi.fn()}
        onConfirm={vi.fn()}
        isPending={false}
        user={createUser()}
      />
    );
    expect(screen.getByText('John Doe')).toBeInTheDocument();
    expect(screen.getByText(/test@example\.com/)).toBeInTheDocument();
  });
});

describe('CreateUserDialog — the role is the baseline access', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockUseAvailableTenants.mockReturnValue({ data: [], isLoading: false, isFetching: false });
  });

  const submit = () => {
    const buttons = screen.getAllByRole('button', { name: 'USERS.CREATE_USER' });
    fireEvent.click(buttons[buttons.length - 1]);
  };

  it('defaults to viewer and asks for no team', () => {
    const onSubmit = vi.fn();
    render(<CreateUserDialog isOpen onClose={vi.fn()} onSubmit={onSubmit} isPending={false} />);

    expect(screen.queryByLabelText('USERS.TEAM')).not.toBeInTheDocument();
    fireEvent.change(screen.getByRole('textbox', { name: 'USERS.EMAIL' }), {
      target: { value: 'new@example.com' },
    });
    submit();

    expect(onSubmit).toHaveBeenCalledWith({ email: 'new@example.com', role: 'viewer' });
  });

  it('offers no role (teams only) and sends it', () => {
    const onSubmit = vi.fn();
    render(<CreateUserDialog isOpen onClose={vi.fn()} onSubmit={onSubmit} isPending={false} />);

    const roles = screen.getByRole('combobox', { name: 'USERS.ROLE' });
    expect(
      within(roles)
        .getAllByRole('option')
        .map((o) => (o as HTMLOptionElement).value)
    ).toEqual(['viewer', 'editor', 'admin', 'none']);
    fireEvent.change(roles, { target: { value: 'none' } });
    fireEvent.change(screen.getByRole('textbox', { name: 'USERS.EMAIL' }), {
      target: { value: 'new@example.com' },
    });
    submit();

    expect(onSubmit).toHaveBeenCalledWith({ email: 'new@example.com', role: 'none' });
  });
});
