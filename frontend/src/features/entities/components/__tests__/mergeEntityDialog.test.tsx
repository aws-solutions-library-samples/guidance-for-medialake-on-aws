/** The merge confirmation: wording, gating, and the merge call. */

import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const mockEntities = vi.fn();
const mockMutate = vi.fn();
const mockToast = vi.hoisted(() => ({ success: vi.fn(), error: vi.fn() }));
let pendingMerge = false;

vi.mock('@/hooks/useDebouncedValue', () => ({ useDebouncedValue: (v: unknown) => v }));
vi.mock('../../api', () => ({
  useEntities: (...args: unknown[]) => mockEntities(...args),
  useMergeIdentity: () => ({ mutate: mockMutate, isPending: pendingMerge }),
}));
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key}|${Object.values(vars).join('|')}` : key,
  }),
}));
vi.mock('@/config/design-system', () => ({
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  Dialog: ({ children, isOpen }: any) => (isOpen ? <div role="dialog">{children}</div> : null),
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  Button: ({ children, onPress, isDisabled, ...rest }: any) => (
    <button disabled={isDisabled} onClick={onPress} data-testid={rest['data-testid']}>
      {children}
    </button>
  ),
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  Select: ({ label, items, onSelectionChange }: any) => (
    <div>
      <span>{label}</span>
      {/* eslint-disable-next-line @typescript-eslint/no-explicit-any */}
      {(items ?? []).map((it: any) => (
        <button key={it.id} onClick={() => onSelectionChange?.(it.id)}>
          {it.name}
        </button>
      ))}
    </div>
  ),
  SelectItem: ({ children }: { children: React.ReactNode }) => <span>{children}</span>,
  // eslint-disable-next-line @typescript-eslint/no-explicit-any
  TextField: ({ children, value, onChange }: any) => {
    // Named by its Label child, so the search and review fields are told apart.
    type Child = { props?: { children?: string } } | null;
    const label = ((Array.isArray(children) ? children : [children]) as Child[]).find(
      (c) => c?.props?.children
    )?.props?.children;
    return (
      <div data-value={value}>
        {/* eslint-disable-next-line @typescript-eslint/no-explicit-any */}
        <input aria-label={label} value={value} onChange={(e: any) => onChange(e.target.value)} />
      </div>
    );
  },
  Input: () => null,
  Label: ({ children }: { children: React.ReactNode }) => <label>{children}</label>,
  toast: mockToast,
}));

import { MergeEntityDialog } from '../MergeEntityDialog';

const loser = { id: 'e1', name: 'Ana', entityTypeId: 'person' };
const person = (id: string, name: string, over: Record<string, unknown> = {}) => ({
  id,
  name,
  entityTypeId: 'person',
  status: 'active',
  ...over,
});

function open(onClose = vi.fn()) {
  render(<MergeEntityDialog isOpen onClose={onClose} entity={loser} />);
  return onClose;
}

beforeEach(() => {
  vi.clearAllMocks();
  pendingMerge = false;
  mockEntities.mockReturnValue({
    data: [
      person('e1', 'Ana'),
      person('e2', 'Anna'),
      person('e3', 'Merged Ann', { lifecycleState: 'merged' }),
      person('e4', 'Trashed Ann', { status: 'deleted' }),
      { ...person('e5', 'A Place'), entityTypeId: 'location' },
    ],
  });
});

describe('MergeEntityDialog', () => {
  it('offers only live entities of the same type, never itself or a merged one', () => {
    open();
    const dialog = screen.getByRole('dialog');
    expect(within(dialog).getByText('Anna')).toBeInTheDocument();
    for (const hidden of ['Merged Ann', 'Trashed Ann', 'A Place']) {
      expect(within(dialog).queryByText(hidden)).not.toBeInTheDocument();
    }
    expect(within(dialog).queryAllByText('Ana')).toHaveLength(0);
  });

  it('states the four consequences, naming both entities, once a survivor is chosen', async () => {
    open();
    expect(screen.queryByTestId('merge-statements')).not.toBeInTheDocument();
    await userEvent.click(screen.getByText('Anna'));
    const statements = screen.getByTestId('merge-statements').textContent ?? '';
    expect(statements).toContain('MERGE.STATEMENT_NAMES|Ana|Anna');
    expect(statements).toContain('MERGE.STATEMENT_SURVIVES|Anna');
    expect(statements).toContain('MERGE.STATEMENT_LINKS|Ana|Anna');
    expect(statements).toContain('MERGE.STATEMENT_IRREVERSIBLE');
  });

  it('cannot merge without both a survivor and a review id', async () => {
    open();
    expect(screen.getByTestId('merge-confirm')).toBeDisabled();
    await userEvent.click(screen.getByText('Anna'));
    expect(screen.getByTestId('merge-confirm')).toBeDisabled();
    await userEvent.type(screen.getByLabelText('MERGE.REVIEW_LABEL'), '   ');
    expect(screen.getByTestId('merge-confirm')).toBeDisabled();
    await userEvent.type(screen.getByLabelText('MERGE.REVIEW_LABEL'), 'R-82');
    expect(screen.getByTestId('merge-confirm')).toBeEnabled();
  });

  it('merges the path entity into the chosen survivor with the review id', async () => {
    mockMutate.mockImplementation((_input, options) => options.onSuccess());
    const onClose = open();
    await userEvent.click(screen.getByText('Anna'));
    await userEvent.type(screen.getByLabelText('MERGE.REVIEW_LABEL'), ' R-82 ');
    await userEvent.click(screen.getByTestId('merge-confirm'));
    expect(mockMutate).toHaveBeenCalledWith(
      { mergedInto: 'e2', authorization: { reviewId: 'R-82' } },
      expect.any(Object)
    );
    expect(mockToast.success).toHaveBeenCalledWith('MERGE.SUCCESS|Ana|Anna');
    expect(onClose).toHaveBeenCalled();
  });

  it('keeps the dialog open and reports a failed merge', async () => {
    mockMutate.mockImplementation((_input, options) => options.onError(new Error('422')));
    const onClose = open();
    await userEvent.click(screen.getByText('Anna'));
    await userEvent.type(screen.getByLabelText('MERGE.REVIEW_LABEL'), 'R-1');
    await userEvent.click(screen.getByTestId('merge-confirm'));
    expect(mockToast.error).toHaveBeenCalledWith('MERGE.ERROR');
    expect(onClose).not.toHaveBeenCalled();
  });

  it('searches the server for the survivor, beyond the first page', async () => {
    open();
    mockEntities.mockImplementation((filters: { q?: string }) => ({
      data:
        filters?.q === 'zed' ? [person('e99', 'Zed Far Down The List')] : [person('e2', 'Anna')],
    }));
    await userEvent.type(screen.getByLabelText('MERGE.SEARCH_LABEL'), 'zed');
    expect(mockEntities).toHaveBeenLastCalledWith({ type: 'person', q: 'zed' }, { enabled: true });
    await userEvent.click(await screen.findByText('Zed Far Down The List'));
    expect(screen.getByTestId('merge-statements')).toHaveTextContent('Zed Far Down The List');
  });

  it('keeps the chosen survivor when the search moves on', async () => {
    open();
    await userEvent.click(screen.getByText('Anna'));
    mockEntities.mockImplementation((filters: { q?: string }) => ({
      data: filters?.q ? [] : [person('e2', 'Anna')],
    }));
    await userEvent.type(screen.getByLabelText('MERGE.SEARCH_LABEL'), 'nobody');
    expect(screen.getByTestId('merge-statements')).toHaveTextContent('Anna');
  });

  it('says no entity matches the search', async () => {
    open();
    mockEntities.mockImplementation((filters: { q?: string }) => ({
      data: filters?.q ? [] : [person('e2', 'Anna')],
    }));
    await userEvent.type(screen.getByLabelText('MERGE.SEARCH_LABEL'), 'qq');
    expect(screen.getByTestId('merge-no-candidates')).toHaveTextContent('MERGE.NO_MATCHES|qq');
  });

  it('says so when there is nothing to merge into', () => {
    mockEntities.mockReturnValue({ data: [person('e1', 'Ana')] });
    open();
    expect(screen.getByTestId('merge-no-candidates')).toBeInTheDocument();
    expect(screen.getByTestId('merge-confirm')).toBeDisabled();
  });

  it('disables the merge button while a merge is running', async () => {
    pendingMerge = true;
    open();
    await userEvent.click(screen.getByText('Anna'));
    await userEvent.type(screen.getByLabelText('MERGE.REVIEW_LABEL'), 'R-1');
    expect(screen.getByTestId('merge-confirm')).toBeDisabled();
  });

  it('Cancel closes without merging', async () => {
    const onClose = open();
    await userEvent.click(screen.getByText('common:ACTIONS.CANCEL'));
    expect(onClose).toHaveBeenCalled();
    expect(mockMutate).not.toHaveBeenCalled();
  });
});
