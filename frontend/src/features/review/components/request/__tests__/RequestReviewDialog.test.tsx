/**
 * RequestReviewDialog tests.
 *
 * Covers: the asset owner is excluded from the assignee picker;
 * required-field validation blocks submit; a 409 DUPLICATE_REVIEW opens the
 * duplicate dialog and "Create anyway" resubmits with allowDuplicate: true
 * the SELF_REVIEW_FORBIDDEN backstop surfaces a friendly message.
 */
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, cleanup, fireEvent } from '@testing-library/react';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

// Auth: current user is the requester.
vi.mock('@/features/auth', () => ({
  useAuthUser: () => ({ id: 'requester-1' }),
}));

// Directory: owner + two others, and two teams (GET reviews/directory).
const mockDirectory = {
  data: {
    users: [
      { id: 'owner-1', email: 'owner@x.co', displayName: 'Olive Owner' },
      { id: 'rev-1', email: 'rev1@x.co', displayName: 'Rae One' },
      { id: 'rev-2', email: 'rev2@x.co', displayName: 'Ravi Two' },
    ],
    teams: [
      { id: 'team-1', name: 'Editorial' },
      { id: 'team-2', name: 'Localization' },
    ],
  } as unknown,
  isLoading: false,
  isError: false,
};

const createMutate = vi.fn();
vi.mock('../../../api', () => ({
  useReviewTypes: () => ({
    data: [
      {
        typeId: 'general',
        name: 'General',
        isActive: true,
        defaultPriority: 'normal',
        defaultSlaHours: 24,
      },
    ],
    isLoading: false,
  }),
  useCreateReviewRequest: () => ({ mutate: createMutate, isPending: false }),
  useReviewDirectory: () => mockDirectory,
  useReviewQueues: () => ({ data: [{ queueId: 'legal', name: 'Legal' }] }),
}));

import { RequestReviewDialog } from '../RequestReviewDialog';

/** Open a RAC Select by its trigger text and click the listbox option. */
function selectOption(triggerText: string, optionText: string) {
  fireEvent.click(screen.getByText(triggerText));
  const matches = screen.getAllByText(optionText);
  const option = matches.find((el) => el.closest('[role="option"]'));
  fireEvent.click(option ?? matches[matches.length - 1]);
}

/** Toggle a checkbox by its accessible name. */
function clickCheckbox(label: string) {
  fireEvent.click(screen.getByRole('checkbox', { name: label }));
}

beforeEach(() => createMutate.mockReset());
afterEach(() => cleanup());

const baseProps = {
  isOpen: true,
  onClose: vi.fn(),
  assetId: 'asset-1',
  assetType: 'video',
  ownerId: 'owner-1',
};

describe('RequestReviewDialog', () => {
  it('says the user list failed to load instead of blaming the asset owner', () => {
    const saved = mockDirectory.data;
    Object.assign(mockDirectory, { data: undefined, isError: true });
    try {
      render(<RequestReviewDialog {...baseProps} />);
      expect(screen.getByRole('alert')).toHaveTextContent('REQUEST.FORM.USERS_LOAD_FAILED');
      expect(screen.queryByText('REQUEST.FORM.NO_ASSIGNABLE_USERS')).not.toBeInTheDocument();
    } finally {
      Object.assign(mockDirectory, { data: saved, isError: false });
    }
  });

  it('excludes the asset owner (and requester) from the assignee picker', () => {
    render(<RequestReviewDialog {...baseProps} />);
    expect(screen.queryByText('Olive Owner')).toBeNull();
    expect(screen.getByText('Rae One')).toBeInTheDocument();
    expect(screen.getByText('Ravi Two')).toBeInTheDocument();
  });

  it('blocks submit until a review type is chosen', () => {
    render(<RequestReviewDialog {...baseProps} />);
    fireEvent.click(screen.getByRole('button', { name: 'REQUEST.SUBMIT' }));
    expect(createMutate).not.toHaveBeenCalled();
    expect(screen.getByTestId('request-form-error')).toBeInTheDocument();
  });

  it('with nobody named, the review goes to the type’s default queue to be claimed', () => {
    render(<RequestReviewDialog {...baseProps} />);
    selectOption('REQUEST.FORM.TYPE_PLACEHOLDER', 'General');
    fireEvent.click(screen.getByRole('button', { name: 'REQUEST.SUBMIT' }));
    expect(createMutate).toHaveBeenCalledTimes(1);
    const payload = createMutate.mock.calls[0][0];
    expect(payload.assignees).toEqual([]);
    expect(payload.queueId).toBeNull();
    expect(payload).not.toHaveProperty('assignmentType');
    expect(payload).not.toHaveProperty('teamId');
  });

  it('submits a valid direct-assignment payload', () => {
    render(<RequestReviewDialog {...baseProps} />);
    selectOption('REQUEST.FORM.TYPE_PLACEHOLDER', 'General');
    clickCheckbox('Rae One');
    fireEvent.click(screen.getByRole('button', { name: 'REQUEST.SUBMIT' }));

    expect(createMutate).toHaveBeenCalledTimes(1);
    const payload = createMutate.mock.calls[0][0];
    expect(payload.typeId).toBe('general');
    expect(payload.assignees).toEqual(['rev-1']);
    expect(payload.allowDuplicate).toBe(false);
    expect(payload.assets[0].assetId).toBe('asset-1');
  });

  it('sends fixed subjects as given and hands the created review to onCreated', async () => {
    const onCreated = vi.fn();
    const onClose = vi.fn();
    createMutate.mockImplementation((_payload, opts) => {
      void opts?.onSuccess?.({ reviewId: 'rev-new' });
    });
    const subject = {
      ref: {
        kind: 'asset_segment' as const,
        assetId: 'asset-1',
        extent: { kind: 'time_range' as const, timeRange: { startMs: 0, endMs: 1000 } },
      },
      label: 'Crop plan 9:16 v3',
      metadata: { include: 'all' as const, versions: { 'reframe.crop.9x16': 3 } },
    };
    render(
      <RequestReviewDialog
        {...baseProps}
        onClose={onClose}
        fixedSubjects={[subject as never]}
        onCreated={onCreated}
      />
    );
    // The segment picker is hidden: the caller decided the subjects.
    expect(screen.queryByText('REQUEST.SEGMENTS.TOGGLE')).toBeNull();
    selectOption('REQUEST.FORM.TYPE_PLACEHOLDER', 'General');
    clickCheckbox('Rae One');
    fireEvent.click(screen.getByRole('button', { name: 'REQUEST.SUBMIT' }));

    expect(createMutate.mock.calls[0][0].assets[0].subjects).toEqual([subject]);
    await vi.waitFor(() => expect(onClose).toHaveBeenCalled());
    expect(onCreated).toHaveBeenCalledWith({ reviewId: 'rev-new' });
  });

  it('sends the queue that was picked', () => {
    render(<RequestReviewDialog {...baseProps} />);
    selectOption('REQUEST.FORM.TYPE_PLACEHOLDER', 'General');
    // The default label shows in the trigger and in the hidden native select.
    fireEvent.click(screen.getAllByText('REQUEST.FORM.QUEUE_DEFAULT')[0]);
    const legal = screen.getAllByText('Legal').find((el) => el.closest('[role="option"]'));
    fireEvent.click(legal ?? screen.getAllByText('Legal')[0]);
    fireEvent.click(screen.getByRole('button', { name: 'REQUEST.SUBMIT' }));
    expect(createMutate.mock.calls[0][0].queueId).toBe('legal');
  });

  it('opens the duplicate dialog on 409 and resubmits with allowDuplicate on Create anyway', () => {
    createMutate.mockImplementation((_payload, opts) => {
      opts?.onError?.({ status: 409, code: 'CONFLICT', details: { reviewIds: ['rev-existing'] } });
    });

    render(<RequestReviewDialog {...baseProps} />);
    selectOption('REQUEST.FORM.TYPE_PLACEHOLDER', 'General');
    clickCheckbox('Rae One');
    fireEvent.click(screen.getByRole('button', { name: 'REQUEST.SUBMIT' }));

    // Duplicate dialog surfaced with the existing review id.
    expect(screen.getByText('rev-existing')).toBeInTheDocument();

    // Create anyway → resubmits with allowDuplicate: true.
    fireEvent.click(screen.getByRole('button', { name: 'REQUEST.DUPLICATE.CREATE_ANYWAY' }));
    expect(createMutate).toHaveBeenCalledTimes(2);
    expect(createMutate.mock.calls[1][0].allowDuplicate).toBe(true);
  });

  it('surfaces a friendly message on SELF_REVIEW_FORBIDDEN (backstop)', () => {
    createMutate.mockImplementation((_payload, opts) => {
      opts?.onError?.({ status: 422, code: 'SELF_REVIEW_FORBIDDEN' });
    });
    render(<RequestReviewDialog {...baseProps} />);
    selectOption('REQUEST.FORM.TYPE_PLACEHOLDER', 'General');
    clickCheckbox('Rae One');
    fireEvent.click(screen.getByRole('button', { name: 'REQUEST.SUBMIT' }));

    expect(screen.getByTestId('request-form-error').textContent).toContain('SELF_REVIEW_FORBIDDEN');
  });
});
