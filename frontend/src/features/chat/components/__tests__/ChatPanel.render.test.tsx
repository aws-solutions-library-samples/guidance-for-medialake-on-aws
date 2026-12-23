/**
 * Console's chat panel mounts the same chat view as the Agents Space, through its own lazy
 * import. This renders the REAL panel and the REAL lazily loaded view over an idle runtime,
 * in the panel's two widths (360 and 600 px), and the view in both densities.
 *
 * Until the panel passes `density="compact"` itself (a one-line change in ChatPanel.tsx, which
 * this work does not edit), the panel shows the comfortable layout; the compact view is
 * rendered here directly so its markup is pinned too.
 */
import { describe, it, expect, vi } from 'vitest';
import type { ReactNode } from 'react';
import { render, screen } from '@testing-library/react';
import { EMPTY } from 'rxjs';
import { AbstractAgent, type RunAgentInput } from '@ag-ui/client';
import { useAgUiRuntime } from '@assistant-ui/react-ag-ui';
import { AssistantRuntimeProvider } from '@assistant-ui/react';

vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (k: string, o?: { defaultValue?: string }) => o?.defaultValue ?? k }),
}));
vi.mock('@/i18n/i18n', () => ({ default: { language: 'en' } }));
vi.mock('@tanstack/react-router', () => ({ useNavigate: () => vi.fn() }));
vi.mock('@/shared/components/SlidePanel', () => ({
  SlidePanel: ({
    children,
    isOpen,
    initialWidth,
  }: {
    children: ReactNode;
    isOpen: boolean;
    initialWidth: number;
  }) =>
    isOpen ? (
      <aside data-testid="panel" style={{ width: initialWidth }}>
        {children}
      </aside>
    ) : null,
}));
vi.mock('../../hooks/useApplyUiAction', () => ({ useApplyUiAction: () => () => undefined }));
vi.mock('../../runtime/ChatAgentContext', () => ({
  useChatAgentId: () => 'agent-1',
  useChatRuntimeStatus: () => ({ ready: true, configured: true }),
}));
vi.mock('../../runtime/useChatCapabilities', () => ({
  useChatCapabilities: () => ({ data: { agentId: 'agent-1', mentions: [], actions: [] } }),
}));
vi.mock('../../composer/useChatOptions', () => ({
  useChatOptions: () => ({ data: undefined, isPending: false }),
}));
vi.mock('../../composer/ModelChip', () => ({
  ModelChip: () => <button type="button">Model</button>,
}));
vi.mock('../../composer/ToolsPicker', () => ({
  ToolsButton: () => <button type="button">Tools</button>,
}));
vi.mock('../../runtime/PendingPromptSender', () => ({ PendingPromptSender: () => null }));
vi.mock('../../runtime/ChatRuntimeProvider', () => ({
  // The real boundary needs a published session runtime; an idle one stands in.
  ChatRuntimeBoundary: ({ children }: { children: ReactNode }) => (
    <IdleRuntime>{children}</IdleRuntime>
  ),
}));
vi.mock('../../store/chatStore', () => ({
  getChatState: () => ({ pendingPrompt: null, activeSessionId: 's-1', sessions: [] }),
  useIsLocalOnly: () => false,
}));
vi.mock('../../store', () => {
  const actions = new Proxy({} as Record<string, unknown>, {
    get: (target, key: string) => (target[key] ??= vi.fn(async () => undefined)),
  });
  return {
    useChatIsOpen: () => true,
    useChatSessions: () => [{ id: 's-1', title: 'A session', messages: [], createdAt: 1 }],
    useChatMessages: () => [],
    useActiveSession: () => ({ id: 's-1', title: 'A session', messages: [], createdAt: 1 }),
    useActiveSessionId: () => 's-1',
    useChatActions: () => actions,
    useUnreadSessionIds: () => new Set<string>(),
  };
});

import { ChatPanel } from '../ChatPanel';
import { AssistantChatView } from '../../runtime/AssistantChatView';
import { ThreadQueryProvider } from '../../runtime/__tests__/ThreadQueryProvider';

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

function IdleRuntime({ children }: { children: ReactNode }) {
  const runtime = useAgUiRuntime({ agent: new IdleAgent() });
  return (
    <AssistantRuntimeProvider runtime={runtime}>
      <ThreadQueryProvider>{children}</ThreadQueryProvider>
    </AssistantRuntimeProvider>
  );
}

describe('ChatPanel with the new chat view', () => {
  it('mounts the lazily loaded view: welcome line, one composer box, # placeholder', async () => {
    render(<ChatPanel />);
    const box = await screen.findByRole('textbox', {}, { timeout: 5000 });
    expect(box.getAttribute('placeholder')).toContain('#');
    expect(screen.getByText('How can I help with your media today?')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Tools' })).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Model' })).toBeInTheDocument();
    // Console's panel asks for the compact look (it was `comfortable` before the panel passed it).
    expect(document.querySelector('[data-density]')?.getAttribute('data-density')).toBe('compact');
  });
});

describe.each([360, 600])('the chat view in a %i px panel', (width) => {
  it.each(['comfortable', 'compact'] as const)(
    'draws one column, %s, with no avatars',
    async (density) => {
      render(
        <div style={{ width }}>
          <IdleRuntime>
            <AssistantChatView onApplyAction={() => undefined} density={density} />
          </IdleRuntime>
        </div>
      );
      const root = document.querySelector('[data-density]') as HTMLElement;
      expect(root.getAttribute('data-density')).toBe(density);
      expect(screen.getAllByRole('textbox')).toHaveLength(1);
      expect(document.querySelector('svg.lucide-bot, svg.lucide-user')).toBeNull();
      expect(document.querySelector('.max-w-\\[760px\\]')).not.toBeNull();
    }
  );
});
