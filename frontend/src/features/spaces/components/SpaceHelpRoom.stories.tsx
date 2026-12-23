/**
 * The bottom corners of a Space and the Help button in the top bar, in a real browser, without a
 * login: the real Space frame (Help is in its top bar) and profile button, and a stand-in Space
 * laid out like Agents (a session list, a conversation with its message box and Send at the
 * bottom, an optional results column). Boxes are measured by driving this story at several
 * widths: `[data-testid]` marks the message box, Send and the results column; Help is
 * `[data-onboarding="help-launcher"]`.
 *
 * Args: `results` opens the results column; `text` fills the message box.
 */
import { useMemo, useState } from 'react';
import type { Meta, StoryObj } from '@storybook/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import {
  RouterProvider,
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
} from '@tanstack/react-router';
import { UserContext } from '@/authorization';
import type { MediaLakeUser } from '@/authorization';
import { AuthContext } from '@/features/auth/context/AuthContext';
import { meKeys } from '@/shared/api';
import { SpaceFrame } from './SpaceFrame';

interface Args {
  results: boolean;
  text: string;
  tenants: 1 | 2;
}

const meta: Meta<Args> = {
  title: 'Spaces/Help room',
  parameters: { layout: 'fullscreen' },
  args: { results: false, text: '', tenants: 1 },
};
export default meta;
type Story = StoryObj<Args>;

const USER: MediaLakeUser = {
  userId: 'u1',
  tenantId: 't1',
  email: 'ada@example.com',
  scopes: ['*:*'],
};

function StandInAgents({ results, text }: Pick<Args, 'results' | 'text'>) {
  const [value, setValue] = useState(text);
  return (
    <div className="flex min-h-0 flex-1">
      <nav className="flex w-64 shrink-0 flex-col gap-1 overflow-y-auto border-r border-[var(--surface-border)] p-2 text-sm">
        {Array.from({ length: 30 }, (_, i) => (
          <div key={i} data-testid={i === 29 ? 'last-session' : undefined}>
            Session {i + 1}
          </div>
        ))}
      </nav>
      <section className="flex min-h-0 min-w-0 flex-1 flex-col">
        <div className="flex-1 overflow-y-auto p-4 text-sm">Conversation</div>
        <div className="flex items-end gap-2 p-3">
          <textarea
            data-testid="message-box"
            aria-label="Message"
            value={value}
            onChange={(e) => setValue(e.target.value)}
            rows={Math.min(8, Math.max(1, value.split('\n').length))}
            className="min-w-0 flex-1 resize-none rounded-md border border-[var(--surface-border)] bg-transparent p-2 text-sm"
          />
          <button
            type="button"
            data-testid="send"
            className="h-9 w-9 shrink-0 rounded-md bg-[var(--color-primary)] text-white"
          >
            ↑
          </button>
        </div>
      </section>
      {results && (
        <aside
          data-testid="results"
          className="flex w-[28rem] shrink-0 flex-col justify-end gap-2 border-l border-[var(--surface-border)] p-2 text-sm"
        >
          <div>Results</div>
          <button
            type="button"
            data-testid="results-last-button"
            className="self-end rounded-md border px-3 py-1"
          >
            Last button
          </button>
        </aside>
      )}
    </div>
  );
}

function Harness({ results, text, tenants }: Args) {
  const client = useMemo(() => {
    const c = new QueryClient({
      defaultOptions: { queries: { retry: false, staleTime: Infinity } },
    });
    c.setQueryData(meKeys.detail('profile'), {
      userId: 'u1',
      email: 'ada@example.com',
      displayName: 'Ada Lovelace',
      avatarUrl: null,
      mfaEnabled: false,
      groups: [],
    });
    c.setQueryData(meKeys.custom('active-tenant'), { tenantId: 't1', name: 'Example News' });
    c.setQueryData(
      meKeys.custom('tenants'),
      [
        { tenantId: 't1', name: 'Example News', role: 'admin', available: true },
        { tenantId: 't2', name: 'Example Sport', role: 'editor', available: true },
      ].slice(0, tenants)
    );
    return c;
  }, [tenants]);
  const router = useMemo(() => {
    const root = createRootRoute({
      component: () => <SpaceFrame />,
    });
    const page = createRoute({
      getParentRoute: () => root,
      path: '$',
      component: () => <StandInAgents results={results} text={text} />,
    });
    return createRouter({
      routeTree: root.addChildren([page]),
      history: createMemoryHistory({ initialEntries: ['/s/agents/'] }),
    });
  }, [results, text]);
  const auth = useMemo(() => ({ signOut: async () => undefined }) as never, []);
  return (
    <QueryClientProvider client={client}>
      <AuthContext.Provider value={auth}>
        <UserContext.Provider value={USER}>
          <div className="bg-[var(--color-background)]">
            <RouterProvider router={router} />
          </div>
        </UserContext.Provider>
      </AuthContext.Provider>
    </QueryClientProvider>
  );
}

export const BottomCorners: Story = { render: (args) => <Harness {...args} /> };
