/**
 * The Agents start box against the real chat store and the real `PendingPromptSender` (the
 * join check's REAL cases, notes N1 and N2). Only the server create, the session list read and
 * assistant-ui are stubbed. The frame is keyed by the session's tenant, as AppLayout keys it.
 *
 * N1: after the create settles, the first message was either sent once in the new
 * conversation, or it is in the start box, marked as not sent. Never both, never hidden.
 * N2: after a tenant switch, the list never shows the conversation a running create made for
 * the old tenant.
 */
import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { readFileSync } from 'node:fs';
import { dirname, join } from 'node:path';
import { fileURLToPath } from 'node:url';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { SpaceContext, type SpaceContextValue } from '../context';
import { registerSpaceStrings } from '../strings';
import type { SpaceManifest } from '../types';

const h = vi.hoisted(() => ({
  appended: [] as [string | null, string][],
  /** The thread is still loading its history, so the parked message waits. */
  loading: { v: false },
  creates: [] as { id: string; resolve: () => void; reject: (e: Error) => void }[],
  listed: [] as {
    id: string;
    title: string;
    createdAt: number;
    updatedAt: number;
    messageCount: number;
  }[],
}));
vi.mock('@assistant-ui/react', async () => {
  const { getChatState } = await import('@/features/chat/store/chatStore');
  return {
    useAui: () => ({
      thread: () => ({
        append: (t: string) => h.appended.push([getChatState().activeSessionId, t]),
      }),
      composer: () => ({ setText: vi.fn() }),
    }),
    useAuiState: (select: (s: unknown) => unknown) =>
      select({ thread: { isLoading: h.loading.v, isDisabled: false } }),
  };
});
vi.mock('@/features/chat/api/sessionsClient', () => ({
  ensureServerSession: (id: string) =>
    new Promise<void>((resolve, reject) => h.creates.push({ id, resolve, reject })),
  listServerSessions: async () => h.listed.map((s) => ({ ...s })),
  forgetServerSession: vi.fn(),
  deleteServerSession: vi.fn(async () => undefined),
}));
vi.mock('@/i18n', () => ({
  useI18n: () => ({ t: (k: string) => k }),
  i18n: { t: (k: string) => k },
}));
vi.mock('@/spaces/agents/src/useThreadHistory', () => ({
  useThreadHistory: () => ({ history: [], ready: true }),
}));
vi.mock('@/shared/api', async (orig) => ({
  ...(await orig<typeof import('@/shared/api')>()),
  api: {
    get: vi.fn(async () => {
      throw Object.assign(new Error('nf'), { status: 404 });
    }),
    put: vi.fn(),
    delete: vi.fn(),
    post: vi.fn(),
  },
}));
vi.mock('@/features/chat/hooks/useCanUseAssistant', () => ({ useCanUseAssistant: () => true }));
vi.mock('@/features/chat/hooks/useApplyUiAction', () => ({ useApplyUiAction: () => vi.fn() }));
vi.mock('@/features/chat/runtime/ChatRuntimeProvider', async (orig) => ({
  ...(await orig<typeof import('@/features/chat/runtime/ChatRuntimeProvider')>()),
  ChatRuntimeBoundary: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));
vi.mock('@/features/chat/runtime/AssistantChatView', async () => {
  const { PendingPromptSender } = await import('@/features/chat/runtime/PendingPromptSender');
  const { useActiveSessionId } = await import('@/features/chat/store');
  return {
    AssistantChatView: function View() {
      const id = useActiveSessionId();
      return (
        <div data-testid="conversation">
          {id}
          <PendingPromptSender sessionId={id} optionsSettled />
        </div>
      );
    },
  };
});
import AgentsSpace from '@/spaces/agents/src/index';
import { getChatState } from '@/features/chat/store/chatStore';
import { UserContext } from '@/authorization';
import { getAuthActions, getAuthSession, useAuthUser } from '@/features/auth/store/authStore';
import {
  beginTenantChange,
  drainInFlightWork,
  noteSessionTenant,
} from '@/shared/utils/inFlightWork';

const SOURCE = join(
  dirname(fileURLToPath(import.meta.url)),
  '../../../../../extensions/spaces/agents/1.0.0'
);
const rl = (l: string) => JSON.parse(readFileSync(join(SOURCE, 'locales', `${l}.json`), 'utf8'));
const EN = rl('en');

const signIn = (tenantId: string) =>
  getAuthActions().refreshAuthenticated(
    { id: 'u1', email: 'u1@example.com', tenantId, teams: [], roles: [] } as never,
    { accessToken: `token-${tenantId}`, expiresIn: 3600, tokenType: 'Bearer', issuedAt: 0 }
  );

let navigate: ReturnType<typeof vi.fn<(subpath: string) => void>>;
const manifest = JSON.parse(
  readFileSync(join(SOURCE, 'space-manifest.json'), 'utf8')
) as SpaceManifest;

/** The Space frame as AppLayout mounts it: keyed by the session's tenant. */
function Frame() {
  const user = useAuthUser();
  const value: SpaceContextValue = {
    id: 'agents',
    manifest,
    subpath: '',
    navigate,
    missingScopes: [],
  };
  return (
    <UserContext.Provider value={user ? ({ tenantId: user.tenantId } as never) : null}>
      <SpaceContext.Provider value={value} key={user?.tenantId}>
        <AgentsSpace />
      </SpaceContext.Provider>
    </UserContext.Provider>
  );
}

function renderAgents() {
  render(
    <QueryClientProvider client={new QueryClient()}>
      <Frame />
    </QueryClientProvider>
  );
}

const OLD = { id: 's1', title: 'Old', createdAt: 1, updatedAt: 1, messageCount: 1 };
const NEW_ROW = /^chat:SESSIONS\.DEFAULT_TITLE/;
const box = () => screen.queryByRole('textbox') as HTMLTextAreaElement | null;
const SEND = { name: /send/i };
const rail = () => screen.getByRole('navigation', { name: 'chat:SESSIONS.TITLE' });
/** Opens the "Old" session's row. With a newer conversation listed it sits behind "Show N older sessions". */
const openOld = async () => {
  const fold = within(rail()).queryByRole('button', { name: /^Show 1 older sessions/ });
  if (fold) await userEvent.click(fold);
  await userEvent.click(within(rail()).getByRole('button', { name: /^Old/ }));
};
const type = async (t: string) => {
  await userEvent.type(box()!, t);
  await userEvent.click(screen.getByRole('button', SEND));
};
const settle = (i = 0) => act(async () => h.creates[i]!.resolve());
const fail = (i = 0) => act(async () => h.creates[i]!.reject(new Error('403')));

/** A tenant switch as useTenantSwitch runs it, around a body. */
async function tenantSwitch(to: string | null, body?: () => Promise<void>) {
  const end = beginTenantChange(getAuthSession().user?.tenantId);
  try {
    // Step 0 of the real switch: it drains in-flight work, while the body (a create) settles.
    const drained = act(async () => {
      await drainInFlightWork(1_000);
    });
    await body?.();
    await drained;
    if (to) {
      await act(async () => {
        signIn(to);
        noteSessionTenant(to);
      });
      await act(async () => getChatState().actions.clearActiveSession());
    }
  } finally {
    end();
  }
}

// A fresh pair of tenants per test: a message kept as not sent is kept per tenant, page-wide.
let run = 0;
let A = 'A0';
let B = 'B0';
beforeEach(() => {
  run += 1;
  A = `A${run}`;
  B = `B${run}`;
  registerSpaceStrings('agents', { en: EN, fr: rl('fr') });
  signIn(A);
  getChatState().actions.clearActiveSession();
  getChatState().actions.setSessions([]);
  h.appended = [];
  h.loading.v = false;
  h.creates = [];
  h.listed = [];
  navigate = vi.fn((n: string) => {
    if (n) getChatState().actions.selectSession(n);
    else getChatState().actions.clearActiveSession();
  });
});

describe('N1: a parked first message is never hidden', () => {
  it('REAL1 (kept): no other move: sent once in the new conversation', async () => {
    renderAgents();
    await type('hello real');
    await settle();
    await waitFor(() => expect(h.appended).toEqual([[h.creates[0]!.id, 'hello real']]));
    expect(getChatState().pendingPrompt).toBeNull();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('REAL3: another conversation opened during the create: not sent, and shown as not sent', async () => {
    h.listed = [OLD];
    getChatState().actions.setSessions([OLD as never]);
    renderAgents();
    await type('mid');
    await openOld();
    await settle();
    await act(async () => {});
    expect(h.appended).toEqual([]);
    expect(getChatState().pendingPrompt).toBeNull(); // nothing left parked to send unseen
    expect(getChatState().activeSessionId).toBe('s1');
    // The person sees it: a notice beside the conversation they chose.
    expect(screen.getByRole('alert')).toHaveTextContent(EN.START.NOT_SENT);
    await userEvent.click(screen.getByRole('button', { name: EN.START.BACK_TO_MESSAGE }));
    expect(box()).toHaveValue('mid');
    expect(screen.getByRole('alert')).toHaveTextContent(EN.START.NOT_SENT);
    // And can send it: once, in a fresh conversation.
    await userEvent.click(screen.getByRole('button', SEND));
    await settle(1);
    await waitFor(() => expect(h.appended).toEqual([[h.creates[1]!.id, 'mid']]));
    await act(async () => {});
    expect(h.appended).toHaveLength(1);
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });

  it('REAL3 then they come back to the new conversation: nothing is sent there behind their back', async () => {
    h.listed = [OLD];
    getChatState().actions.setSessions([OLD as never]);
    renderAgents();
    await type('mid');
    await openOld();
    await settle();
    const created = h.creates[0]!.id;
    await act(async () => getChatState().actions.selectSession(created));
    await act(async () => {});
    expect(h.appended).toEqual([]);
    expect(screen.getByRole('alert')).toHaveTextContent(EN.START.NOT_SENT);
  });

  it('the create fails: the text stays in the box with the failure notice, nothing parked', async () => {
    renderAgents();
    await type('keep');
    await fail();
    expect(await screen.findByRole('alert')).toHaveTextContent(EN.START.FAILED);
    expect(box()).toHaveValue('keep');
    expect(getChatState().pendingPrompt).toBeNull();
    expect(h.appended).toEqual([]);
  });

  it('two sends in a row: two conversations, each message once in its own', async () => {
    renderAgents();
    await type('first');
    await settle();
    await waitFor(() => expect(h.appended).toHaveLength(1));
    await userEvent.click(screen.getByRole('button', { name: EN.SESSIONS.NEW_CONVERSATION }));
    await type('second');
    await settle(1);
    await waitFor(() => expect(h.appended).toHaveLength(2));
    expect(h.appended).toEqual([
      [h.creates[0]!.id, 'first'],
      [h.creates[1]!.id, 'second'],
    ]);
  });

  it('a switch that is refused while the create runs: not sent, shown as not sent in the same tenant', async () => {
    renderAgents();
    await type('during a refused switch');
    await tenantSwitch(null, async () => {
      await settle(); // the switch drains the create first
    });
    await act(async () => {});
    expect(h.appended).toEqual([]);
    expect(getChatState().pendingPrompt).toBeNull();
    expect(box()).toHaveValue('during a refused switch');
    expect(screen.getByRole('alert')).toHaveTextContent(EN.START.NOT_SENT);
  });

  it('A to B and back to A during the create: the message comes back in A, marked not sent; B never sees it', async () => {
    renderAgents();
    await type('for the first tenant');
    await tenantSwitch(B);
    expect(box()).toHaveValue('');
    await settle(); // the create settles after the switch ended
    await act(async () => {});
    expect(box()).toHaveValue(''); // not in B
    expect(h.appended).toEqual([]);
    await tenantSwitch(A);
    expect(box()).toHaveValue('for the first tenant');
    expect(screen.getByRole('alert')).toHaveTextContent(EN.START.NOT_SENT);
    expect(h.appended).toEqual([]);
  });
});

const signInAs = (id: string, tenantId: string | undefined) =>
  getAuthActions().refreshAuthenticated(
    { id, email: `${id}@example.com`, tenantId, teams: [], roles: [] } as never,
    { accessToken: `token-${id}`, expiresIn: 3600, tokenType: 'Bearer', issuedAt: 0 }
  );

/** u1 leaves a message marked not sent (another conversation opened during the create). */
async function leaveUnsent(text: string) {
  h.listed = [OLD];
  getChatState().actions.setSessions([OLD as never]);
  const view = render(
    <QueryClientProvider client={new QueryClient()}>
      <Frame />
    </QueryClientProvider>
  );
  await type(text);
  await openOld();
  await settle();
  await act(async () => {});
  expect(screen.getByRole('alert')).toHaveTextContent(EN.START.NOT_SENT);
  return view;
}
const startBoxIsClean = () => {
  expect(box()).toHaveValue('');
  expect(screen.queryByRole('alert')).not.toBeInTheDocument();
};

describe('B1: typed text never reaches another person on this browser', () => {
  it('sign-out, then another user in the same tenant: empty box, no notice', async () => {
    signInAs('u1', A);
    const view = await leaveUnsent('u1 secret');
    await act(async () => getAuthActions().reset()); // sign-out does not reload the page
    view.unmount();
    signInAs('u2', A);
    getChatState().actions.clearActiveSession();
    renderAgents();
    startBoxIsClean();
  });

  it('no tenant id (one-tenant setup), user change: empty box, no notice', async () => {
    signInAs('u1', undefined);
    const view = await leaveUnsent('u1 secret 2');
    view.unmount();
    signInAs('u2', undefined);
    getChatState().actions.clearActiveSession();
    renderAgents();
    startBoxIsClean();
  });

  it('user change plus tenant change: empty box, no notice', async () => {
    signInAs('u1', A);
    const view = await leaveUnsent('u1 secret 3');
    view.unmount();
    signInAs('u2', B);
    getChatState().actions.clearActiveSession();
    renderAgents();
    startBoxIsClean();
  });

  it('the same user signs out and in again: the box starts clean (sign-out ends what was kept)', async () => {
    signInAs('u1', A);
    const view = await leaveUnsent('mine');
    await act(async () => getAuthActions().reset());
    view.unmount();
    signInAs('u1', A);
    getChatState().actions.clearActiveSession();
    renderAgents();
    startBoxIsClean();
  });

  it('another user signs in while the view stays up: the box empties at once and stays empty', async () => {
    signInAs('u1', A);
    const view = await leaveUnsent('u1 on screen');
    await userEvent.click(screen.getByRole('button', { name: EN.START.BACK_TO_MESSAGE }));
    expect(box()).toHaveValue('u1 on screen');
    await act(async () => signInAs('u2', A)); // same tenant: the frame is not remounted
    startBoxIsClean();
    view.unmount();
    renderAgents();
    startBoxIsClean();
  });

  it('a token refresh that keeps the user keeps the not-sent message', async () => {
    signInAs('u1', A);
    const view = await leaveUnsent('still mine');
    view.unmount();
    signInAs('u1', A); // the refresh stores the same user again
    getChatState().actions.clearActiveSession();
    renderAgents();
    expect(box()).toHaveValue('still mine');
    expect(screen.getByRole('alert')).toHaveTextContent(EN.START.NOT_SENT);
  });
});

describe('N-a: a parked first message never vanishes unseen', () => {
  it('create settled, thread still loading, then a switch: never sent in B, back in A as not sent', async () => {
    h.loading.v = true;
    renderAgents();
    await type('slow thread');
    await settle();
    await act(async () => {});
    expect(getChatState().pendingPrompt).not.toBeNull(); // parked, waiting for the thread
    await tenantSwitch(B);
    await act(async () => {});
    startBoxIsClean();
    expect(getChatState().pendingPrompt).toBeNull();
    await tenantSwitch(A);
    expect(box()).toHaveValue('slow thread');
    expect(screen.getByRole('alert')).toHaveTextContent(EN.START.NOT_SENT);
    expect(h.appended).toEqual([]);
  });

  it('the same, and the switch is refused: the text is in the box at once, marked not sent', async () => {
    h.loading.v = true;
    navigate = vi.fn((n: string) => {
      if (n) getChatState().actions.selectSession(n); // the address only; it clears nothing
    });
    renderAgents();
    await type('slow, refused');
    await settle();
    await tenantSwitch(null);
    await act(async () => {});
    expect(box()).toHaveValue('slow, refused');
    expect(screen.getByRole('alert')).toHaveTextContent(EN.START.NOT_SENT);
    expect(getChatState().activeSessionId).toBeNull();
    expect(getChatState().pendingPrompt).toBeNull();
    expect(h.appended).toEqual([]);
  });

  it('"New conversation" while the thread still loads: the text comes back, marked not sent', async () => {
    h.loading.v = true;
    renderAgents();
    await type('wait for me');
    await settle();
    await act(async () => {});
    await userEvent.click(screen.getByRole('button', { name: EN.SESSIONS.NEW_CONVERSATION }));
    expect(box()).toHaveValue('wait for me');
    expect(screen.getByRole('alert')).toHaveTextContent(EN.START.NOT_SENT);
    expect(getChatState().pendingPrompt).toBeNull();
  });

  it('another conversation opened while the thread still loads: not sent there later, notice shown', async () => {
    h.loading.v = true;
    h.listed = [OLD];
    getChatState().actions.setSessions([OLD as never]);
    renderAgents();
    await type('not here');
    await settle();
    await act(async () => {});
    await openOld();
    await act(async () => {});
    expect(getChatState().pendingPrompt).toBeNull();
    expect(screen.getByRole('alert')).toHaveTextContent(EN.START.NOT_SENT);
  });

  it('a thread that sends before any switch: sent once, nothing comes back after the switch', async () => {
    renderAgents();
    await type('sent in A');
    await settle();
    await waitFor(() => expect(h.appended).toHaveLength(1));
    await tenantSwitch(B);
    await tenantSwitch(A);
    startBoxIsClean();
    expect(h.appended).toEqual([[h.creates[0]!.id, 'sent in A']]);
  });
});

describe("the checker's uncaught breaks (M2, M3, M6, M9)", () => {
  it('M2: a not-sent message, once shown again and sent, does not come back on the next visit', async () => {
    renderAgents();
    await type('once only');
    await tenantSwitch(B);
    await settle(); // after the switch: kept for A, not sent
    await tenantSwitch(A);
    expect(box()).toHaveValue('once only');
    await userEvent.click(screen.getByRole('button', SEND));
    await settle(1);
    await waitFor(() => expect(h.appended).toEqual([[h.creates[1]!.id, 'once only']]));
    await tenantSwitch(B);
    await tenantSwitch(A);
    startBoxIsClean();
  });

  it('M3: a refused switch while on the new conversation clears it, with an address change that clears nothing', async () => {
    navigate = vi.fn((n: string) => {
      if (n) getChatState().actions.selectSession(n);
    });
    renderAgents();
    await type('refused here');
    await tenantSwitch(null, async () => {
      await settle();
    });
    await act(async () => {});
    expect(getChatState().activeSessionId).toBeNull();
    expect(box()).toHaveValue('refused here');
  });

  it('M6: after a switch, the old conversation selected again in B (an address): the create opens nothing', async () => {
    renderAgents();
    await type('late');
    await tenantSwitch(B);
    const created = h.creates[0]!.id;
    await act(async () => getChatState().actions.selectSession(created)); // e.g. its URL in B
    navigate.mockClear();
    await settle();
    await act(async () => {});
    expect(navigate).not.toHaveBeenCalled();
    expect(h.appended).toEqual([]);
  });

  it('M9: a create that fails after the frame went away: back in A the text is there, marked', async () => {
    renderAgents();
    await type('failed late');
    await tenantSwitch(B);
    await fail();
    await tenantSwitch(A);
    expect(box()).toHaveValue('failed late');
    expect(screen.getByRole('alert')).toBeInTheDocument();
  });
});

describe('N2: no old-tenant conversation in the list after a switch', () => {
  it('a create running at the switch: its row is gone at once, after it settles, and after a reload of the list', async () => {
    renderAgents();
    await type('A only');
    expect(within(rail()).getByRole('button', { name: NEW_ROW })).toBeInTheDocument();
    await tenantSwitch(B);
    expect(within(rail()).queryByRole('button', { name: NEW_ROW })).not.toBeInTheDocument();
    await settle();
    await act(async () => {});
    expect(within(rail()).queryByRole('button', { name: NEW_ROW })).not.toBeInTheDocument();
    await act(async () => getChatState().actions.loadSessions());
    expect(within(rail()).queryByRole('button', { name: NEW_ROW })).not.toBeInTheDocument();
    expect(h.appended).toEqual([]);
  });

  it('the create settles after a switch ended: it opens nothing in B', async () => {
    renderAgents();
    await type('late');
    await tenantSwitch(B);
    navigate.mockClear();
    await settle();
    await act(async () => {});
    expect(navigate).not.toHaveBeenCalled();
    expect(getChatState().activeSessionId).toBeNull();
    expect(getChatState().pendingPrompt).toBeNull();
  });

  it('a create that fails after the switch: no row in B either', async () => {
    renderAgents();
    await type('late fail');
    await tenantSwitch(B);
    await fail();
    await act(async () => {});
    expect(within(rail()).queryByRole('button', { name: NEW_ROW })).not.toBeInTheDocument();
    expect(screen.queryByRole('alert')).not.toBeInTheDocument();
  });
});
