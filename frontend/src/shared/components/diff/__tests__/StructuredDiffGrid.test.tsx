/**
 * StructuredDiffGrid — Component Tests.
 *
 * The core is tested as a function; these pin the grid's behaviour on top of it:
 * one column per version, the baseline toggle changing what a cell says, the
 * changed-only filter, column reordering, and the text expansion for long fields.
 */
import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, cleanup, within, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';

vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, vars?: Record<string, unknown>) =>
      vars ? `${key} ${Object.values(vars).join(' ')}` : key,
  }),
}));
// Monaco is heavy and irrelevant here; the expansion just needs to mount.
vi.mock('../DiffViewer', () => ({
  DiffViewer: ({ original, modified }: { original: string; modified: string }) => (
    <div data-testid="monaco-stub">
      {original}|{modified}
    </div>
  ),
}));

import { StructuredDiffGrid } from '../StructuredDiffGrid';

type Meta = { label: string };
const v = (id: string, value: unknown): { id: string; value: unknown; meta: Meta } => ({
  id,
  value,
  meta: { label: `v${id}` },
});
const header = (m: Meta) => <span>{m.label}</span>;

const four = [
  v('1', { s: 'one', t: 'same', topics: ['a', 'b'] }),
  v('2', { s: 'two', t: 'same', topics: ['a', 'c'] }),
  v('3', { s: 'two', t: 'same', topics: ['a', 'c'] }),
  v('4', { s: 'one', t: 'same', topics: ['a', 'c'] }),
];

const statusOf = (path: string, col: number) => {
  const row = screen.getByTestId(`diff-row-${path}`);
  return within(row).getAllByRole('cell')[col].getAttribute('data-status');
};

describe('StructuredDiffGrid', () => {
  afterEach(cleanup);

  it('renders one column per version with its header', () => {
    render(<StructuredDiffGrid versions={four} renderHeader={header} />);
    for (const id of ['1', '2', '3', '4']) {
      expect(screen.getByTestId(`diff-col-${id}`)).toHaveTextContent(`v${id}`);
    }
  });

  it('defaults to step-by-step for 3+ columns, so a revert is visible', () => {
    render(<StructuredDiffGrid versions={four} renderHeader={header} />);
    expect(statusOf('s', 1)).toBe('modified'); // one → two
    expect(statusOf('s', 2)).toBe('unchanged'); // two → two
    expect(statusOf('s', 3)).toBe('modified'); // two → one (the revert)
  });

  it('switching to "since oldest" hides the revert, as that mode should', async () => {
    render(<StructuredDiffGrid versions={four} renderHeader={header} />);
    await userEvent.click(screen.getByTestId('diff-baseline-first'));
    expect(statusOf('s', 3)).toBe('unchanged'); // same as v1
    expect(statusOf('s', 2)).toBe('modified'); // differs from v1
  });

  it('defaults to since-oldest for two columns', () => {
    render(<StructuredDiffGrid versions={four.slice(0, 2)} renderHeader={header} />);
    expect(screen.getByTestId('diff-col-2')).toHaveTextContent('DIFF.VS_FIRST');
  });

  it('shows only changed rows by default and all rows when toggled off', async () => {
    render(<StructuredDiffGrid versions={four} renderHeader={header} />);
    expect(screen.queryByTestId('diff-row-t')).toBeNull(); // never changed
    await userEvent.click(screen.getByRole('switch', { name: /DIFF.CHANGED_ONLY/ }));
    expect(screen.getByTestId('diff-row-t')).toBeInTheDocument();
  });

  it('renders a primitive-array change as a set delta', () => {
    render(<StructuredDiffGrid versions={four.slice(0, 2)} renderHeader={header} />);
    const row = screen.getByTestId('diff-row-topics');
    // b removed (struck through), c added, a kept.
    expect(row).toHaveTextContent('b');
    expect(row).toHaveTextContent('c');
    expect(within(row).getAllByRole('cell')[1].getAttribute('data-status')).toBe('modified');
  });

  it('reorders columns and re-labels comparison as "vs. left"', async () => {
    const onReorder = vi.fn();
    render(<StructuredDiffGrid versions={four} renderHeader={header} onReorder={onReorder} />);
    const col4 = screen.getByTestId('diff-col-4');
    // Move v4 left three times so it becomes the baseline.
    for (let i = 0; i < 3; i++) {
      await userEvent.click(
        within(screen.getByTestId('diff-col-4')).getByLabelText('DIFF.MOVE_LEFT')
      );
    }
    expect(onReorder).toHaveBeenLastCalledWith(['4', '1', '2', '3']);
    const headers = screen.getAllByRole('columnheader').slice(1);
    expect(headers[0]).toHaveTextContent('v4');
    expect(headers[0]).toHaveTextContent('DIFF.IS_BASELINE');
    expect(headers[1]).toHaveTextContent('DIFF.VS_LEFT');
    void col4;
  });

  it('offers a character-level expansion for a long changed text', async () => {
    const long = 'x'.repeat(200);
    render(
      <StructuredDiffGrid
        versions={[v('1', { body: long }), v('2', { body: long + ' more' })]}
        renderHeader={header}
      />
    );
    await userEvent.click(screen.getByTestId('diff-expand-body-1'));
    const exp = screen.getByTestId('diff-text-expansion');
    expect(exp).toHaveTextContent('body');
    // The viewer is lazy-loaded; wait for the chunk to resolve.
    await waitFor(() => expect(within(exp).getByTestId('monaco-stub')).toHaveTextContent('more'));
  });

  it('does not offer expansion for short values', () => {
    render(<StructuredDiffGrid versions={four.slice(0, 2)} renderHeader={header} />);
    expect(screen.queryByTestId('diff-expand-s-1')).toBeNull();
  });

  it('marks a whitespace/case-only change as subtle and can hide it', async () => {
    render(
      <StructuredDiffGrid
        versions={[v('1', { s: 'Circle', u: 'x' }), v('2', { s: 'circle ', u: 'y' })]}
        renderHeader={header}
      />
    );
    expect(screen.getByTestId('diff-row-s')).toHaveTextContent('DIFF.STATUS.SUBTLE');
    await userEvent.click(screen.getByRole('switch', { name: 'DIFF.HIDE_SUBTLE' }));
    expect(screen.queryByTestId('diff-row-s')).toBeNull();
    expect(screen.getByTestId('diff-row-u')).toBeInTheDocument();
  });

  it('says so when there is nothing different', () => {
    render(
      <StructuredDiffGrid versions={[v('1', { a: 1 }), v('2', { a: 1 })]} renderHeader={header} />
    );
    expect(screen.getByText('DIFF.NO_CHANGES')).toBeInTheDocument();
  });

  it('can hide the status words when the rendered value already carries the meaning', () => {
    render(
      <StructuredDiffGrid
        versions={[
          v('1', { 'assets:read': true }),
          v('2', { 'assets:read': true, 'assets:write': true }),
        ]}
        renderHeader={header}
        renderValue={(value) => (value === true ? '✓' : '—')}
        hideStatusMarks
      />
    );
    const row = screen.getByTestId('diff-row-assets:write');
    expect(row).toHaveTextContent('✓');
    expect(row).not.toHaveTextContent('DIFF.STATUS.ADDED');
    // The colour still says it differs from the baseline.
    expect(within(row).getAllByRole('cell')[1].getAttribute('data-status')).toBe('added');
  });
});
