/**
 * The reply's markdown: a table in its own scroll box with a sticky header row, and a code
 * block with a language label and a Copy button that really copies.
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
  useI18n: () => ({ t: (key: string, o?: { defaultValue?: string }) => o?.defaultValue ?? key }),
}));

import { loadSessionHistory } from '../sessionHistory';
import { AssistantThread } from '../AssistantThread';
import { CodeHeader } from '../MarkdownText';
import { ThreadQueryProvider } from './ThreadQueryProvider';

if (!('scrollTo' in Element.prototype)) {
  // @ts-expect-error test shim
  Element.prototype.scrollTo = () => {};
}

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

async function reply(markdown: string) {
  loadAgUiHistory.mockResolvedValue([
    { id: 'u1', role: 'user', content: 'show me' },
    { id: 'a1', role: 'assistant', content: markdown },
  ]);
  const view = render(<Harness />);
  await screen.findByText('show me');
  await waitFor(() => expect(view.container.querySelector('.aui-md *')).not.toBeNull());
  return view;
}

describe('CodeHeader', () => {
  const writeText = vi.fn(async (value: string) => void value);
  beforeEach(() => {
    writeText.mockClear();
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
  });

  it('labels the language and copies the code, then says Copied', async () => {
    render(<CodeHeader language="python" code={'print("hi")'} />);
    expect(screen.getByText('python')).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Copy code' }));
    expect(writeText).toHaveBeenCalledWith('print("hi")');
    expect(await screen.findByRole('button', { name: 'Copied' })).toBeInTheDocument();
  });

  it('says "text" when the fence has no language', () => {
    render(<CodeHeader language={undefined} code="x" />);
    expect(screen.getByText('text')).toBeInTheDocument();
  });

  it('stays on Copy when the browser refuses the clipboard', async () => {
    writeText.mockRejectedValueOnce(new Error('denied'));
    render(<CodeHeader language="sh" code="ls" />);
    await userEvent.click(screen.getByRole('button', { name: 'Copy code' }));
    expect(screen.getByRole('button', { name: 'Copy code' })).toBeInTheDocument();
  });
});

describe('a reply with markdown', () => {
  it('puts a table in a scroll box and keeps the header row sticky', async () => {
    const { container } = await reply('| id | name |\n|---|---|\n| 1 | a |\n| 2 | b |\n');
    const box = container.querySelector('[data-table-scroll]') as HTMLElement;
    expect(box).not.toBeNull();
    expect(box.className).toContain('overflow-auto');
    expect(box.className).toContain('[&_th]:sticky');
    expect(within(box).getByRole('table')).toBeInTheDocument();
    expect(within(box).getAllByRole('columnheader')).toHaveLength(2);
  });

  it('draws a fenced block with its language header and a Copy button', async () => {
    const { container } = await reply('```ts\nconst a = 1;\n```\n');
    const header = container.querySelector('[data-code-header]') as HTMLElement;
    expect(header).not.toBeNull();
    expect(header.textContent).toContain('ts');
    expect(within(header).getByRole('button', { name: 'Copy code' })).toBeInTheDocument();
    expect(container.querySelector('pre code')?.textContent).toContain('const a = 1;');
  });

  it('shares the app prose sheet, with no bubble around the reply', async () => {
    const { container } = await reply('plain **text**');
    const prose = container.querySelector('.aui-md') as HTMLElement;
    expect(prose.className).toContain('[&_a]:text-[var(--color-primary)]');
    expect(prose.closest('[data-message-id]')?.className).not.toMatch(/border|bg-/);
  });
});
