/**
 * The expanded chat route must establish the assistant-ui provider itself.
 *
 * `/chat/$sessionId` rendered `AssistantChatView` bare. The view consumes the
 * assistant-ui runtime context, and `ChatRuntimeMount` above the router outlet only
 * CREATES the per-session runtime — it does not provide that context — so assistant-ui
 * threw "requires an AuiProvider" and the whole route showed "ExpandedChat Error". The
 * identical view inside `ChatPanel` worked, because the panel wraps it in
 * `ChatRuntimeBoundary`.
 *
 * These assert the structure rather than the error, because the error only appears once a
 * real assistant-ui thread mounts: that the page gates on the same readiness hook the
 * panel uses, and that the view it renders is inside the boundary.
 */
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen } from '@testing-library/react';

const state = vi.hoisted(() => ({ ready: true, insideBoundary: [] as boolean[] }));

vi.mock('../../runtime/ChatAgentContext', () => ({
  useChatRuntimeStatus: () => ({ ready: state.ready, configured: true }),
}));

// The real boundary needs a published runtime; this records whether the view was rendered
// within it, which is the structural fact under test.
vi.mock('../../runtime/ChatRuntimeProvider', () => ({
  ChatRuntimeBoundary: ({ children }: { children: React.ReactNode }) => (
    <div data-testid="runtime-boundary">{children}</div>
  ),
}));

vi.mock('../../runtime/AssistantChatView', () => ({
  AssistantChatView: () => <div data-testid="chat-view">thread</div>,
}));

vi.mock('../../hooks/useApplyUiAction', () => ({ useApplyUiAction: () => () => undefined }));
vi.mock('../../store', () => ({
  useChatSessions: () => [{ id: 's-1', title: 'A session', messages: [] }],
  useActiveSessionId: () => 's-1',
  useChatActions: () => ({
    closeChat: () => undefined,
    openChat: () => undefined,
    loadSessions: () => Promise.resolve(),
    selectSession: () => undefined,
  }),
}));
vi.mock('@tanstack/react-router', () => ({
  Link: ({ children }: { children: React.ReactNode }) => <a href="#">{children}</a>,
  useNavigate: () => () => undefined,
  useRouter: () => ({ history: { back: () => undefined } }),
}));
vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (_k: string, o?: { defaultValue?: string }) => o?.defaultValue ?? 'x' }),
}));

import { ExpandedChatPage } from '../ExpandedChatPage';

describe('ExpandedChatPage runtime provider', () => {
  beforeEach(() => {
    state.ready = true;
  });

  it('renders the thread inside the assistant-ui boundary when the runtime is ready', () => {
    render(<ExpandedChatPage sessionId="s-1" />);
    const boundary = screen.getByTestId('runtime-boundary');
    expect(boundary).toBeTruthy();
    // The view must be a DESCENDANT of the boundary, not a sibling: a sibling is exactly
    // what threw "requires an AuiProvider".
    expect(boundary.contains(screen.getByTestId('chat-view'))).toBe(true);
  });

  it('renders the view without the boundary while the runtime is not ready', () => {
    state.ready = false;
    render(<ExpandedChatPage sessionId="s-1" />);
    expect(screen.queryByTestId('runtime-boundary')).toBeNull();
    // Still rendered, so the view can show its own "not configured" status, which is the
    // panel's behaviour too.
    expect(screen.getByTestId('chat-view')).toBeTruthy();
  });
});
