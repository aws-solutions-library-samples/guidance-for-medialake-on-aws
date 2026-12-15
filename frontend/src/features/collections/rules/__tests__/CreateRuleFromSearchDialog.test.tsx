import { beforeEach, describe, expect, it, vi } from 'vitest';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

const h = vi.hoisted(() => ({ list: vi.fn() }));

vi.mock('@/hooks/useDebouncedValue', () => ({ useDebouncedValue: <T,>(v: T) => v }));
vi.mock('../../api', () => ({ useInfiniteCollections: h.list }));
vi.mock('../RuleEditor', () => ({
  RuleEditor: (props: {
    collectionId: string;
    startFromCurrentSearch?: boolean;
    onCancel: () => void;
  }) => (
    <div
      data-testid="editor"
      data-collection={props.collectionId}
      data-from-search={String(props.startFromCurrentSearch)}
    >
      <button onClick={props.onCancel}>back</button>
    </div>
  ),
}));

import { makeCollection } from '../../__tests__/fixtures';
import { CreateRuleFromSearchDialog } from '../CreateRuleFromSearchDialog';

const withLevel = (id: string, level: string) =>
  makeCollection({
    id,
    name: `Name ${id}`,
    myPermission: { level, inherited: false, canDelete: false } as never,
  });

beforeEach(() => {
  vi.clearAllMocks();
  h.list.mockReturnValue({
    isLoading: false,
    isError: false,
    hasNextPage: false,
    isFetchingNextPage: false,
    fetchNextPage: vi.fn(),
    data: {
      pages: [
        {
          data: {
            items: [
              withLevel('viewer-1', 'viewer'),
              withLevel('editor-1', 'editor'),
              withLevel('own-1', 'owner'),
            ],
          },
        },
      ],
    },
  });
});

describe('CreateRuleFromSearchDialog', () => {
  it('offers only collections the caller can edit', () => {
    render(<CreateRuleFromSearchDialog isOpen onClose={vi.fn()} />);
    expect(screen.getByTestId('rule-collection-editor-1')).toBeInTheDocument();
    expect(screen.getByTestId('rule-collection-own-1')).toBeInTheDocument();
    expect(screen.queryByTestId('rule-collection-viewer-1')).toBeNull();
  });

  it('opens the rule editor for the chosen collection, filled from the search, and can go back', async () => {
    const user = userEvent.setup();
    render(<CreateRuleFromSearchDialog isOpen onClose={vi.fn()} />);
    await user.click(screen.getByTestId('rule-collection-editor-1'));
    const editor = screen.getByTestId('editor');
    expect(editor).toHaveAttribute('data-collection', 'editor-1');
    expect(editor).toHaveAttribute('data-from-search', 'true');
    await user.click(screen.getByText('back'));
    expect(screen.getByTestId('rule-collection-picker')).toBeInTheDocument();
  });

  it('searches by name through the list route', async () => {
    const user = userEvent.setup();
    render(<CreateRuleFromSearchDialog isOpen onClose={vi.fn()} />);
    await user.type(screen.getByTestId('rule-collection-search'), 'fin');
    expect(h.list).toHaveBeenLastCalledWith(expect.objectContaining({ search: 'fin' }));
  });
});
