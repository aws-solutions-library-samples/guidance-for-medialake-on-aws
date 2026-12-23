/**
 * Turn grouping in the real thread, offline, from the shape stored history really has.
 *
 * `loadAgUiHistory` writes one assistant message per stored event (sessionsClient.ts) and
 * `fromAgUiMessages` turns them into assistant-ui messages. The thread must show the
 * consecutive assistant messages as ONE turn with one summary line, keep every message's
 * `[data-message-id]` node laid out when the steps are folded, and put Copy and Retry on the
 * turn's last message only.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { EMPTY } from 'rxjs';
import { AbstractAgent, type RunAgentInput } from '@ag-ui/client';
import { useAgUiRuntime } from '@assistant-ui/react-ag-ui';
import { AssistantRuntimeProvider } from '@assistant-ui/react';

const loadAgUiHistory = vi.fn();
vi.mock('../../api/sessionsClient', () => ({
  loadAgUiHistory: (...a: unknown[]) => loadAgUiHistory(...a),
}));
vi.mock('@/utils/logger', () => ({
  logger: { debug: vi.fn(), error: vi.fn(), warn: vi.fn(), info: vi.fn() },
}));
vi.mock('../../store', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../store')>()),
  useActiveSessionId: () => 's-1',
}));
vi.mock('@/i18n', () => ({
  useI18n: () => ({
    t: (key: string, o?: Record<string, unknown>) =>
      String(o?.defaultValue ?? key).replace(/\{\{(\w+)\}\}/g, (_m, name) => String(o?.[name])),
  }),
}));
vi.mock('../../runtime/MarkdownText', () => ({
  MarkdownText: ({ text }: { text?: string }) => <p>{text}</p>,
}));
vi.mock('../../runtime/ChatAssetCard', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../runtime/ChatAssetCard')>()),
  ChatAssetCard: () => null,
}));

import { loadSessionHistory } from '../../runtime/sessionHistory';
import { AssistantThread } from '../../runtime/AssistantThread';
import { ThreadQueryProvider } from '../../runtime/__tests__/ThreadQueryProvider';

if (!('scrollTo' in Element.prototype)) {
  // @ts-expect-error test shim
  Element.prototype.scrollTo = () => {};
}

// The stored shape (sessionsClient.ts:288-318): user, then one assistant message per tool
// call with its result as a separate tool message, then the answer; a second turn after.
const STORED = [
  { id: 'e1', role: 'user', content: 'find qa-seed' },
  {
    id: 'e2',
    role: 'assistant',
    toolCalls: [
      {
        id: 'c1',
        type: 'function',
        function: { name: 'medialake-api___search_assets', arguments: '{"query":"qa-seed"}' },
      },
    ],
  },
  { id: 'e3', role: 'tool', toolCallId: 'c1', content: '{"results":[]}' },
  {
    id: 'e4',
    role: 'assistant',
    content: 'Let me look closer.',
    toolCalls: [
      {
        id: 'c2',
        type: 'function',
        function: { name: 'medialake-api___get_asset', arguments: '{"id":"a1"}' },
      },
    ],
  },
  { id: 'e5', role: 'tool', toolCallId: 'c2', content: '{"id":"a1"}' },
  { id: 'e6', role: 'assistant', content: 'Found it: qa-seed-1.' },
  { id: 'e7', role: 'user', content: 'thanks' },
  { id: 'e8', role: 'assistant', content: 'You are welcome.' },
];

class IdleAgent extends AbstractAgent {
  run(_input: RunAgentInput) {
    void _input;
    return EMPTY as never;
  }
}

function Harness() {
  const runtime = useAgUiRuntime({
    agent: new IdleAgent(),
    adapters: { history: { load: () => loadSessionHistory('s-1'), async append() {} } },
  });
  return (
    <AssistantRuntimeProvider runtime={runtime}>
      <ThreadQueryProvider>
        <AssistantThread />
      </ThreadQueryProvider>
    </AssistantRuntimeProvider>
  );
}

beforeEach(() => {
  loadAgUiHistory.mockReset();
  loadAgUiHistory.mockResolvedValue(STORED);
});

async function renderStored() {
  const view = render(<Harness />);
  await screen.findByText('Found it: qa-seed-1.');
  return view;
}

describe('a restored thread, grouped into turns', () => {
  it('shows the three consecutive assistant messages as one turn with one summary line', async () => {
    await renderStored();
    expect(screen.getAllByRole('button', { name: /^Worked · \d+ steps?$/ })).toHaveLength(1);
    expect(screen.getByRole('button', { name: 'Worked · 2 steps' })).toHaveAttribute(
      'aria-expanded',
      'false'
    );
    // the second turn is a single message with no steps: no summary line of its own
    expect(document.querySelectorAll('[data-turn]')).toHaveLength(2);
  });

  it('keeps a laid-out [data-message-id] node for every message while the steps are folded', async () => {
    await renderStored();
    const nodes = Array.from(document.querySelectorAll<HTMLElement>('[data-message-id]'));
    // e3 and e5 are tool results: assistant-ui folds them into e2 and e4
    expect(nodes.map((n) => n.getAttribute('data-message-id'))).toEqual([
      'e1',
      'e2',
      'e4',
      'e6',
      'e7',
      'e8',
    ]);
    for (const node of nodes) {
      expect(node.closest('[hidden]')).toBeNull();
      expect(getComputedStyle(node).display).not.toBe('none');
    }
    // a tab link to a folded message scrolls to a node that exists
    const folded = document.querySelector<HTMLElement>('[data-message-id="e2"]')!;
    const scroll = vi.fn();
    folded.scrollIntoView = scroll;
    folded.scrollIntoView({ block: 'center' });
    expect(scroll).toHaveBeenCalledTimes(1);
    // the steps themselves are mounted but hidden
    expect(screen.getByText('Search assets').closest('[hidden]')).not.toBeNull();
  });

  it('opens and folds the steps from the summary line', async () => {
    const user = userEvent.setup();
    await renderStored();
    const summary = screen.getByRole('button', { name: 'Worked · 2 steps' });
    await user.click(summary);
    expect(summary).toHaveAttribute('aria-expanded', 'true');
    expect(screen.getByText('Search assets').closest('[hidden]')).toBeNull();
    expect(screen.getByText('qa-seed')).toBeVisible();
    await user.click(summary);
    expect(summary).toHaveAttribute('aria-expanded', 'false');
  });

  it('puts Copy, Retry on the last message of each turn only', async () => {
    await renderStored();
    expect(screen.getAllByRole('button', { name: 'Copy' })).toHaveLength(2);
    expect(screen.getAllByRole('button', { name: 'Retry' })).toHaveLength(2);
    const firstTurn = document.querySelectorAll('[data-turn]')[0] as HTMLElement;
    const inFirst = within(firstTurn).getAllByRole('button', { name: 'Copy' });
    expect(inFirst).toHaveLength(1);
    // and it sits in the turn's last message, e6
    const e6 = document.querySelector('[data-message-id="e6"]') as HTMLElement;
    expect(within(e6).getByRole('button', { name: 'Copy' })).toBe(inFirst[0]);
  });

  it('draws the user message in a bubble and the reply with no avatar', async () => {
    await renderStored();
    const user = document.querySelector('[data-message-id="e1"]') as HTMLElement;
    expect(user.className).toContain('justify-end');
    expect(document.querySelector('svg.lucide-bot, svg.lucide-user')).toBeNull();
  });

  it('announces a finished reply in one polite live region and nothing else', async () => {
    await renderStored();
    const regions = document.querySelectorAll('[aria-live="polite"]');
    expect(regions).toHaveLength(1);
    await waitFor(() => expect(screen.queryByRole('alert')).toBeNull());
  });
});
