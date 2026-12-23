import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { UserAssignmentPanel } from '../UserAssignmentPanel';
import { ApiError } from '@/shared/api';

/**
 * Access rule: the user-assignment surface mirrors the backend platform
 * self-escalation guard. Coverage gap filled by qa-generate-e2e-tests:
 *
 *   - a validated picker is offered for a non-platform set (no free-text);
 *   - a platform-granting set hides the assign affordance and shows the
 *     "requires platform authority" message (conservative mirror — never
 *     offers an assignment the backend would reject for lacking authority);
 *   - a server 403 is surfaced as that same clear message, not a raw error;
 *   - assign / unassign call the mutations with the identifiers from context.
 */

const mockAssignMutate = vi.fn();
const mockUnassignMutate = vi.fn();
let mockAssignedIds: string[] = [];
let mockUsersFailed = false;

vi.mock('../../hooks/useUserHooks', () => ({
  usePermissionSetUsers: () => ({ data: mockAssignedIds, isLoading: false }),
  useAssignUser: () => ({ mutate: mockAssignMutate, isPending: false }),
  useUnassignUser: () => ({ mutate: mockUnassignMutate, isPending: false }),
}));

const mockUsersResult = {
  data: {
    data: {
      items: [
        { userId: 'u1', givenName: 'Ada', familyName: 'Lovelace', email: 'ada@x.io' },
        { userId: 'u2', givenName: 'Alan', familyName: 'Turing', email: 'alan@x.io' },
      ],
    },
  },
};

vi.mock('@/features/users/api/usersHooks', () => ({
  useUsers: () => ({ ...mockUsersResult, isError: mockUsersFailed }),
  useAllTenantUsers: () => mockUsersResult,
}));

// Replace the RAC ComboBox with a deterministic native control and stub toast,
// keeping the rest of the primitives real. `vi.hoisted` keeps `mockToast`
// available to the hoisted `vi.mock` factory below.
const { mockToast } = vi.hoisted(() => ({
  mockToast: { success: vi.fn(), error: vi.fn() },
}));
vi.mock('@/shared/components/ui/primitives', async (importOriginal) => {
  const actual = await importOriginal<typeof import('@/shared/components/ui/primitives')>();
  return {
    ...actual,
    toast: mockToast,
    ComboBox: ({
      items,
      onSelectionChange,
      placeholder,
    }: {
      items: Array<{ userId: string }>;
      onSelectionChange: (key: string) => void;
      placeholder: string;
    }) => (
      <select
        aria-label={placeholder}
        onChange={(e) => onSelectionChange(e.target.value)}
        defaultValue=""
      >
        <option value="" disabled>
          {placeholder}
        </option>
        {items.map((item) => (
          <option key={item.userId} value={item.userId}>
            {item.userId}
          </option>
        ))}
      </select>
    ),
    ComboBoxItem: ({ children }: { children: React.ReactNode }) => <>{children}</>,
  };
});

function makeApiError(status: number): ApiError {
  return new ApiError({
    status,
    error: { code: 'FORBIDDEN', message: 'nope', correlationId: 'c', timestamp: 't' },
  } as never);
}

describe('UserAssignmentPanel (guard mirror)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    mockAssignedIds = [];
    mockUsersFailed = false;
  });

  it('offers a validated picker for a non-platform set and assigns the chosen user', async () => {
    const user = userEvent.setup();
    render(<UserAssignmentPanel permissionSetId="ps-1" isPlatformGranting={false} />);

    // Picker is present (validated — options come from the real users list).
    const picker = screen.getByLabelText('Search users by name or email...');
    expect(picker).toBeInTheDocument();

    await user.selectOptions(picker, 'u1');
    await user.click(screen.getByRole('button', { name: 'Assign user' }));

    expect(mockAssignMutate).toHaveBeenCalledWith(
      { permissionSetId: 'ps-1', userId: 'u1' },
      expect.objectContaining({ onSuccess: expect.any(Function), onError: expect.any(Function) })
    );
  });

  it('reports the user chosen in the picker before they are assigned', async () => {
    const user = userEvent.setup();
    const onCandidateChange = vi.fn();
    render(<UserAssignmentPanel permissionSetId="ps-1" onCandidateChange={onCandidateChange} />);
    expect(onCandidateChange).toHaveBeenLastCalledWith(null);

    await user.selectOptions(screen.getByLabelText('Search users by name or email...'), 'u2');
    expect(onCandidateChange).toHaveBeenLastCalledWith('u2');
    expect(mockAssignMutate).not.toHaveBeenCalled();
  });

  it('assigns to the set that beforeAssign resolves, not to the one it was given', async () => {
    const user = userEvent.setup();
    const beforeAssign = vi.fn().mockResolvedValue('ps-made');
    render(<UserAssignmentPanel permissionSetId="" beforeAssign={beforeAssign} />);
    await user.selectOptions(screen.getByLabelText('Search users by name or email...'), 'u1');
    await user.click(screen.getByRole('button', { name: 'Assign user' }));
    await vi.waitFor(() =>
      expect(mockAssignMutate).toHaveBeenCalledWith(
        { permissionSetId: 'ps-made', userId: 'u1' },
        expect.anything()
      )
    );
    expect(beforeAssign).toHaveBeenCalledTimes(1);
  });

  it('assigns nothing when beforeAssign is rejected', async () => {
    const user = userEvent.setup();
    const beforeAssign = vi.fn().mockRejectedValue(new Error('no set'));
    render(<UserAssignmentPanel permissionSetId="" beforeAssign={beforeAssign} />);
    await user.selectOptions(screen.getByLabelText('Search users by name or email...'), 'u1');
    await user.click(screen.getByRole('button', { name: 'Assign user' }));
    await vi.waitFor(() => expect(beforeAssign).toHaveBeenCalled());
    expect(mockAssignMutate).not.toHaveBeenCalled();
  });

  it('says so in place of the picker when the user list could not be read', () => {
    mockUsersFailed = true;
    render(<UserAssignmentPanel permissionSetId="ps-1" pickerError="Could not load users." />);
    expect(screen.getByRole('alert').textContent).toBe('Could not load users.');
  });

  it('shows no picker error when the list loaded', () => {
    render(<UserAssignmentPanel permissionSetId="ps-1" pickerError="Could not load users." />);
    expect(screen.queryByRole('alert')).toBeNull();
  });

  it('hides the assign affordance and explains why for a platform-granting set', () => {
    render(<UserAssignmentPanel permissionSetId="ps-plat" isPlatformGranting />);

    // No picker, no assign button — the mirror never offers a guarded assignment.
    expect(screen.queryByLabelText('Search users by name or email...')).toBeNull();
    expect(screen.queryByRole('button', { name: 'Assign user' })).toBeNull();
    // The clear "requires platform authority" message is shown instead.
    expect(screen.getByText(/requires that you already hold that authority/i)).toBeInTheDocument();
  });

  it('surfaces a server 403 as the platform-authority message, not a raw error', async () => {
    const user = userEvent.setup();
    // Non-platform in the UI, but the backend still rejects (defense in depth).
    mockAssignMutate.mockImplementation((_vars, opts) => opts.onError(makeApiError(403)));

    render(<UserAssignmentPanel permissionSetId="ps-1" isPlatformGranting={false} />);
    await user.selectOptions(screen.getByLabelText('Search users by name or email...'), 'u2');
    await user.click(screen.getByRole('button', { name: 'Assign user' }));

    expect(mockToast.error).toHaveBeenCalledWith(
      'This set grants platform authority. Assigning it requires that you already hold that authority.'
    );
  });

  it('surfaces a non-403 assign failure as the generic assign error', async () => {
    const user = userEvent.setup();
    mockAssignMutate.mockImplementation((_vars, opts) => opts.onError(makeApiError(500)));

    render(<UserAssignmentPanel permissionSetId="ps-1" isPlatformGranting={false} />);
    await user.selectOptions(screen.getByLabelText('Search users by name or email...'), 'u1');
    await user.click(screen.getByRole('button', { name: 'Assign user' }));

    expect(mockToast.error).toHaveBeenCalledWith('Failed to assign user');
  });

  it('lists assigned users and unassigns via the row button', async () => {
    const user = userEvent.setup();
    mockAssignedIds = ['u1'];
    render(<UserAssignmentPanel permissionSetId="ps-1" isPlatformGranting={false} />);

    // Assigned user is rendered with its resolved label.
    expect(screen.getByText('Ada Lovelace (ada@x.io)')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: /unassign/i }));
    expect(mockUnassignMutate).toHaveBeenCalledWith(
      { permissionSetId: 'ps-1', userId: 'u1' },
      expect.objectContaining({ onSuccess: expect.any(Function), onError: expect.any(Function) })
    );
  });

  it('shows the empty state when no users are assigned', () => {
    mockAssignedIds = [];
    render(<UserAssignmentPanel permissionSetId="ps-1" isPlatformGranting={false} />);
    expect(screen.getByText('No users assigned')).toBeInTheDocument();
  });
});
