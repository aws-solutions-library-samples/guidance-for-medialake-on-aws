/**
 * Shared structured views — Unit Tests.
 *
 * Pins the two things every consumer relies on: a secret never reaches the DOM,
 * and a payload that cannot be serialized says so rather than printing
 * "[object Object]".
 */

import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (key: string) => key }),
}));

import { JsonView } from '../JsonView';
import { LogViewer } from '../LogViewer';
import { formatBytes, formatStructured } from '../formatStructured';
import { maskSecrets } from '../maskSecrets';

describe('maskSecrets', () => {
  it('masks secret-looking keys at every depth and inside arrays', () => {
    expect(
      maskSecrets({
        name: 'n',
        apiKey: 'k',
        nested: { Authorization: 'Bearer x', ok: 1 },
        list: [{ password: 'p' }, { fine: true }],
      })
    ).toEqual({
      name: 'n',
      apiKey: '***',
      nested: { Authorization: '***', ok: 1 },
      list: [{ password: '***' }, { fine: true }],
    });
  });

  it('does not mutate its input', () => {
    const input = { token: 't' };
    maskSecrets(input);
    expect(input.token).toBe('t');
  });
});

describe('formatStructured', () => {
  it('pretty-prints with secrets masked', () => {
    expect(formatStructured({ a: 1, secret: 's' })).toBe('{\n  "a": 1,\n  "secret": "***"\n}');
  });

  it('names an unserializable payload instead of printing [object Object]', () => {
    const circular: Record<string, unknown> = {};
    circular.self = circular;
    expect(formatStructured(circular)).toBe('<unrenderable payload>');
  });
});

describe('formatBytes', () => {
  it('keeps bytes as bytes and scales above 1 KB', () => {
    expect(formatBytes(0)).toBe('0 B');
    expect(formatBytes(2048)).toBe('2.0 KB');
    expect(formatBytes(null)).toBeNull();
    expect(formatBytes(-1)).toBeNull();
  });
});

describe('JsonView', () => {
  it('renders an object as a tree and never shows a masked value', () => {
    render(<JsonView value={{ visible: 'yes', apiKey: 'sk-live-123' }} />);
    const tree = screen.getByTestId('json-view');
    expect(tree).toHaveTextContent('visible');
    expect(tree).toHaveTextContent('***');
    expect(tree).not.toHaveTextContent('sk-live-123');
  });

  it('opens only as many levels as asked', () => {
    render(<JsonView value={{ outer: { inner: 'deep' } }} expandDepth={1} />);
    expect(screen.getByTestId('json-view')).not.toHaveTextContent('deep');
  });

  it('opens every level when asked for all of it', () => {
    render(<JsonView value={{ outer: { inner: { leaf: 'deep' } } }} expandDepth="all" />);
    expect(screen.getByTestId('json-view')).toHaveTextContent('deep');
  });

  it('masks by default, and shows the value as written only when told to', () => {
    // The mask goes by key NAME, so `next_token` reads as a secret to it. A view
    // that always showed its values unmasked opts out rather than hiding them.
    const value = { next_token: 'page-2' };
    const { unmount } = render(<JsonView value={value} />);
    expect(screen.getByTestId('json-view')).not.toHaveTextContent('page-2');
    unmount();

    render(<JsonView value={value} mask={false} />);
    expect(screen.getByTestId('json-view')).toHaveTextContent('page-2');
  });

  it('renders a bare scalar as itself', () => {
    render(<JsonView value="just text" />);
    expect(screen.getByTestId('json-view-scalar')).toHaveTextContent('"just text"');
  });
});

describe('LogViewer', () => {
  const line = (level: string, message: string, timestamp = 0) => ({
    timestamp,
    message: JSON.stringify({ level, message }),
  });

  it('shows the empty state when there are no lines, and no list', () => {
    render(<LogViewer lines={[]} emptyState={<p data-testid="empty">nothing</p>} />);
    expect(screen.getByTestId('empty')).toBeInTheDocument();
    expect(screen.queryByTestId('log-lines')).not.toBeInTheDocument();
  });

  it('hides metrics datapoints until asked', async () => {
    const metrics = { timestamp: 0, message: JSON.stringify({ _aws: {}, Duration: 1 }) };
    render(<LogViewer lines={[line('INFO', 'hello'), metrics]} />);
    expect(screen.getAllByTestId('log-row')).toHaveLength(1);

    await userEvent.click(screen.getByTestId('log-metrics-toggle'));
    expect(screen.getAllByTestId('log-row')).toHaveLength(2);
  });

  it('disables a level that no loaded line has', () => {
    render(<LogViewer lines={[line('INFO', 'a')]} />);
    expect(screen.getByTestId('log-level-info')).toBeEnabled();
    expect(screen.getByTestId('log-level-error')).toBeDisabled();
  });

  it('says how many loaded lines a level filter hides', async () => {
    render(<LogViewer lines={[line('INFO', 'a'), line('ERROR', 'b'), line('ERROR', 'c')]} />);
    expect(screen.queryByTestId('log-showing')).not.toBeInTheDocument();

    await userEvent.click(screen.getByTestId('log-level-error'));
    expect(screen.getAllByTestId('log-row')).toHaveLength(2);
    expect(screen.getByTestId('log-showing')).toBeInTheDocument();
  });

  it('shows each record of a multi-record event as its own row, with its own level', () => {
    // The shape a deployed stack returned: one event, a warning then an error.
    const event = {
      timestamp: 0,
      message: `${JSON.stringify({ level: 'WARNING', message: 'retrying' })}\n${JSON.stringify({
        level: 'ERROR',
        message: 'failed',
      })}`,
    };
    render(<LogViewer lines={[event]} />);
    const rows = screen.getAllByTestId('log-row');
    expect(rows.map((row) => row.dataset.level)).toEqual(['warning', 'error']);
    expect(rows.map((row) => row.dataset.kind)).toEqual(['structured', 'structured']);
  });

  it('windows a long list instead of mounting every row', () => {
    const many = Array.from({ length: 1000 }, (_, i) => line('INFO', `line ${i}`, i));
    render(<LogViewer lines={many} />);
    // jsdom has no layout, so the virtualizer renders few or no rows; the
    // point is that it is NOT all 1000.
    expect(screen.queryAllByTestId('log-row').length).toBeLessThan(200);
  });
});
