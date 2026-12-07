/**
 * AgentPromptDock — the "Ask the assistant" box, and ⌘I / Ctrl+I.
 */
import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

const i18nStub = {
  t: (key: string, vars?: Record<string, unknown>) =>
    vars ? `${key} ${Object.values(vars).join(' ')}` : key,
};
vi.mock('@/i18n', () => ({ useI18n: () => i18nStub }));
vi.mock('@/config/design-system', () => ({
  Tooltip: ({ children }: { children: React.ReactNode }) => <>{children}</>,
  toast: { error: vi.fn() },
}));

// The real composer is covered by MentionComposer.test.tsx; a plain textarea stands in so
// these tests are about the dock.
vi.mock('../../components/MentionComposer', () => ({
  MentionComposer: (props: {
    value: string;
    onValueChange: (v: string) => void;
    onSend: (text: string, mentions: unknown[]) => void;
    onEscape?: () => void;
    inputId?: string;
    placeholder?: string;
    trailing?: React.ReactNode;
  }) => (
    <div>
      <textarea
        id={props.inputId}
        aria-label="message"
        placeholder={props.placeholder}
        value={props.value}
        onChange={(e) => props.onValueChange(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === 'Enter') {
            e.preventDefault();
            props.onSend(props.value.trim(), [{ id: 'a-1' }]);
          }
          if (e.key === 'Escape') props.onEscape?.();
        }}
      />
      {props.trailing}
    </div>
  ),
}));

let pathname = '/';
vi.mock('@tanstack/react-router', () => ({
  useLocation: () => ({ pathname, searchStr: '' }),
}));
vi.mock('@tanstack/react-query', () => ({ useQueryClient: () => ({ getQueryData: () => null }) }));

let pageContext: Record<string, unknown> | null = null;
vi.mock('../../hooks/useContextPayload', () => ({ derivePageContext: () => pageContext }));

let dockPref: boolean | undefined;
const setEnabled = vi.fn();
vi.mock('@/features/me/hooks/useAgentDockPreference', () => ({
  useAgentDockPreference: () => ({
    enabled: dockPref,
    shown: dockPref !== false,
    noticeSeen: true,
    setEnabled,
  }),
}));

let chatOpen = false;
const startConversation = vi.fn();
const openChat = vi.fn();
vi.mock('../../store', () => ({
  useChatIsOpen: () => chatOpen,
  useChatActions: () => ({ startConversation, openChat }),
}));
vi.mock('../../runtime/ChatAgentContext', () => ({
  useChatRuntimeStatus: () => ({ ready: true, configured: true }),
}));

import { AgentPromptDock, AgentPromptShortcut } from '../AgentPromptDock';
import { __resetShortcutsForTest } from '@/hooks/useGlobalShortcuts';

const inset = { marginLeft: '70px', marginRight: '0px' };

beforeEach(() => {
  pathname = '/';
  pageContext = null;
  dockPref = undefined;
  chatOpen = false;
  startConversation.mockReset();
  startConversation.mockResolvedValue(true);
  openChat.mockReset();
  setEnabled.mockReset();
  __resetShortcutsForTest();
});

describe('AgentPromptDock', () => {
  it('starts a new conversation with the text and its mentions, then clears', async () => {
    const user = userEvent.setup();
    render(<AgentPromptDock inset={inset} />);
    await user.type(screen.getByLabelText('message'), 'Summarise my week{Enter}');
    expect(startConversation).toHaveBeenCalledWith('Summarise my week', {
      mentions: [{ id: 'a-1' }],
      omitPageContext: false,
    });
    await waitFor(() => expect(screen.getByLabelText('message')).toHaveValue(''));
  });

  it('keeps the text and reports it when the conversation could not start', async () => {
    const { toast } = await import('@/config/design-system');
    startConversation.mockResolvedValue(false);
    const user = userEvent.setup();
    render(<AgentPromptDock inset={inset} />);
    await user.type(screen.getByLabelText('message'), 'Hello{Enter}');
    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('DOCK.START_FAILED'));
    expect(screen.getByLabelText('message')).toHaveValue('Hello');
  });

  it('names the page it asks about, and leaves it out once removed', async () => {
    pageContext = { type: 'search', query: 'election' };
    const user = userEvent.setup();
    render(<AgentPromptDock inset={inset} />);
    expect(screen.getByTestId('agent-prompt-dock-context')).toHaveTextContent(
      'DOCK.CONTEXT_SEARCH election'
    );
    await user.click(screen.getByRole('button', { name: 'DOCK.CONTEXT_REMOVE' }));
    expect(screen.queryByTestId('agent-prompt-dock-context')).toBeNull();
    await user.type(screen.getByLabelText('message'), 'Why so few?{Enter}');
    expect(startConversation).toHaveBeenCalledWith('Why so few?', {
      mentions: [{ id: 'a-1' }],
      omitPageContext: true,
    });
  });

  it('shows the platform shortcut and can be hidden', async () => {
    const user = userEvent.setup();
    render(<AgentPromptDock inset={inset} />);
    expect(screen.getByText(/^(⌘I|Ctrl\+I)$/)).toBeInTheDocument();
    await user.click(screen.getByTestId('agent-prompt-dock-hide'));
    // Notice already seen in this mock, so nothing extra is recorded.
    expect(setEnabled).toHaveBeenCalledWith(false, { markNoticeSeen: false });
  });

  it('Escape clears the text first', async () => {
    const user = userEvent.setup();
    render(<AgentPromptDock inset={inset} />);
    const box = screen.getByLabelText('message');
    await user.type(box, 'draft');
    await user.keyboard('{Escape}');
    expect(box).toHaveValue('');
  });

  it.each([
    ['turned off', () => (dockPref = false)],
    ['the chat panel is open', () => (chatOpen = true)],
    ['on the video editor', () => (pathname = '/editor')],
  ])('is not rendered when %s', (_label, arrange) => {
    arrange();
    render(<AgentPromptDock inset={inset} />);
    expect(screen.queryByTestId('agent-prompt-dock')).toBeNull();
  });
});

describe('⌘I / Ctrl+I', () => {
  const press = () =>
    act(() => {
      document.dispatchEvent(new KeyboardEvent('keydown', { key: 'i', ctrlKey: true }));
    });

  it('focuses the dock when it shows', () => {
    render(
      <>
        <AgentPromptDock inset={inset} />
        <AgentPromptShortcut />
      </>
    );
    press();
    expect(screen.getByLabelText('message')).toHaveFocus();
    expect(openChat).not.toHaveBeenCalled();
  });

  it('opens the chat panel where the dock is hidden', () => {
    pathname = '/editor';
    render(<AgentPromptShortcut />);
    press();
    expect(openChat).toHaveBeenCalledTimes(1);
  });
});
