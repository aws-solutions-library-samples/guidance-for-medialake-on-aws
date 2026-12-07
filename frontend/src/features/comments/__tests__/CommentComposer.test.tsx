/**
 * CommentComposer — mention popover: eager load + keyboard navigation.
 */
import { describe, it, expect, vi, afterEach } from 'vitest';
import { render, screen, cleanup, fireEvent } from '@testing-library/react';

vi.mock('@/i18n', () => ({ useI18n: () => ({ t: (k: string) => k }) }));

const useMentionableMock = vi.fn();
vi.mock('../api/commentHooks', () => ({
  useMentionable: (...a: unknown[]) => useMentionableMock(...a),
}));

import { CommentComposer } from '../components/CommentComposer';

const CANDIDATES = [
  { kind: 'user' as const, id: 'u1', displayName: 'Alice Chen', secondary: 'alice@example.com' },
  { kind: 'user' as const, id: 'u2', displayName: 'Ben Okafor', secondary: 'ben@example.com' },
  { kind: 'team' as const, id: 'Editors', displayName: 'Editors', secondary: 'Content editors' },
];

afterEach(() => {
  cleanup();
  useMentionableMock.mockReset();
});

function setup() {
  useMentionableMock.mockReturnValue({ data: CANDIDATES, isLoading: false });
  const onSubmit = vi.fn();
  render(<CommentComposer onSubmit={onSubmit} />);
  return { onSubmit, textarea: screen.getAllByRole('textbox')[0] };
}

describe('mention directory is loaded eagerly', () => {
  it('queries with an empty query and enabled=true before any @ is typed', () => {
    setup();
    expect(useMentionableMock).toHaveBeenCalledWith('', true);
  });

  it('shows suggestions immediately on the first @ keystroke (no request round-trip)', () => {
    const { textarea } = setup();
    fireEvent.change(textarea, { target: { value: '@' } });
    expect(screen.getByTestId('mention-suggestions')).toBeInTheDocument();
    expect(screen.getAllByRole('option')).toHaveLength(3);
  });

  it('filters the cached list locally as the user types', () => {
    const { textarea } = setup();
    fireEvent.change(textarea, { target: { value: '@ben' } });
    const opts = screen.getAllByRole('option');
    expect(opts).toHaveLength(1);
    expect(opts[0]).toHaveTextContent('Ben Okafor');
  });
});

describe('keyboard navigation', () => {
  it('highlights the first option by default', () => {
    const { textarea } = setup();
    fireEvent.change(textarea, { target: { value: '@' } });
    expect(screen.getAllByRole('option')[0]).toHaveAttribute('aria-selected', 'true');
  });

  it('ArrowDown moves the highlight down', () => {
    const { textarea } = setup();
    fireEvent.change(textarea, { target: { value: '@' } });
    fireEvent.keyDown(textarea, { key: 'ArrowDown' });
    const opts = screen.getAllByRole('option');
    expect(opts[0]).toHaveAttribute('aria-selected', 'false');
    expect(opts[1]).toHaveAttribute('aria-selected', 'true');
  });

  it('ArrowUp wraps to the last option', () => {
    const { textarea } = setup();
    fireEvent.change(textarea, { target: { value: '@' } });
    fireEvent.keyDown(textarea, { key: 'ArrowUp' });
    const opts = screen.getAllByRole('option');
    expect(opts[opts.length - 1]).toHaveAttribute('aria-selected', 'true');
  });

  it('Enter inserts the highlighted option instead of a newline', () => {
    const { textarea } = setup();
    fireEvent.change(textarea, { target: { value: '@' } });
    fireEvent.keyDown(textarea, { key: 'ArrowDown' }); // -> Ben Okafor
    fireEvent.keyDown(textarea, { key: 'Enter' });
    expect((textarea as HTMLTextAreaElement).value).toContain('@Ben Okafor');
    expect((textarea as HTMLTextAreaElement).value).not.toContain('\n');
  });

  it('exposes the highlighted option via aria-activedescendant', () => {
    const { textarea } = setup();
    fireEvent.change(textarea, { target: { value: '@' } });
    expect(textarea).toHaveAttribute('aria-activedescendant', 'mention-opt-0');
    fireEvent.keyDown(textarea, { key: 'ArrowDown' });
    expect(textarea).toHaveAttribute('aria-activedescendant', 'mention-opt-1');
  });
});

describe('mention pruning on submit', () => {
  it('submits a mention that is still present in the body', () => {
    const { onSubmit, textarea } = setup();
    fireEvent.change(textarea, { target: { value: '@' } });
    fireEvent.keyDown(textarea, { key: 'Enter' }); // inserts @Alice Chen
    fireEvent.click(screen.getByRole('button', { name: /SUBMIT/i }));
    expect(onSubmit).toHaveBeenCalledWith('@Alice Chen', [{ kind: 'user', id: 'u1' }]);
  });

  it('does NOT submit a mention the user deleted from the body', () => {
    const { onSubmit, textarea } = setup();
    fireEvent.change(textarea, { target: { value: '@' } });
    fireEvent.keyDown(textarea, { key: 'Enter' }); // inserts @Alice Chen
    // user changes their mind and removes the mention text
    fireEvent.change(textarea, { target: { value: 'never mind' } });
    fireEvent.click(screen.getByRole('button', { name: /SUBMIT/i }));
    expect(onSubmit).toHaveBeenCalledWith('never mind', []);
  });

  it('keeps only the mentions still referenced when several were inserted', () => {
    const { onSubmit, textarea } = setup();
    fireEvent.change(textarea, { target: { value: '@' } });
    fireEvent.keyDown(textarea, { key: 'Enter' }); // @Alice Chen
    fireEvent.change(textarea, { target: { value: '@Alice Chen @' } });
    fireEvent.keyDown(textarea, { key: 'ArrowDown' });
    fireEvent.keyDown(textarea, { key: 'Enter' }); // @Ben Okafor
    // drop Alice, keep Ben
    fireEvent.change(textarea, { target: { value: 'ping @Ben Okafor' } });
    fireEvent.click(screen.getByRole('button', { name: /SUBMIT/i }));
    expect(onSubmit).toHaveBeenCalledWith('ping @Ben Okafor', [{ kind: 'user', id: 'u2' }]);
  });
});
