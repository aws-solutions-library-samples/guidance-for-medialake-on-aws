/**
 * The shell, rendered in a real browser without a login: the top bar, the profile button, the
 * launcher and the frames. Each has four stories, one per look (light and dark, glass and solid),
 * set through the preview's own toolbar globals.
 *
 * No network: the hooks read through TanStack Query, so the story seeds the cache under the keys
 * they use, and a stand-in sign-in context and user hold the entry permissions. The Console
 * frame is not here: it mounts the whole application (search, uploads, the assistant, the Bin).
 * Its look waits for the live checks on a deployment.
 */
import { useMemo, type ReactElement, type ReactNode } from 'react';
import type { Meta, StoryObj } from '@storybook/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import {
  Outlet,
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
import { SHELL_SPACE_ID } from '@/authorization/utils/spaceAccess';
import { TopBarSlot } from '@/shared/components/ui/primitives';

import { getChatState } from '@/features/chat/store/chatStore';
import { Launcher } from './Launcher';
import { ProfileButton } from './ProfileButton';
import { ShellFrame } from './ShellFrame';
import { ShellTopBar } from './ShellTopBar';
import { SpaceFrame } from './SpaceFrame';
import { SpaceNoAccess, NoSpacesAssigned } from './SpaceScreens';

const meta: Meta = {
  title: 'Spaces/Shell',
  parameters: { layout: 'fullscreen' },
};
export default meta;
type Story = StoryObj;

const MODES = {
  DarkGlass: { mode: 'dark', reduceEffects: 'off' },
  DarkSolid: { mode: 'dark', reduceEffects: 'on' },
  LightGlass: { mode: 'light', reduceEffects: 'off' },
  LightSolid: { mode: 'light', reduceEffects: 'on' },
} as const;

const USER: MediaLakeUser = {
  userId: 'u1',
  tenantId: 't1',
  email: 'ada@example.com',
  scopes: ['*:*'],
};

function Providers({
  initial,
  children,
  frame,
  pageContent,
  oneTenant = false,
}: {
  initial: string;
  /** A user with a single tenant: the bar names no tenant and shows no switcher. */
  oneTenant?: boolean;
  children?: ReactNode;
  /** A frame that is the root route's component; `pageContent` is the route below it. */
  frame?: () => ReactNode;
  pageContent?: () => ReactNode;
}) {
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
    c.setQueryData(meKeys.custom('tenants'), [
      { tenantId: 't1', name: 'Example News', role: 'admin', available: true },
      ...(oneTenant
        ? []
        : [{ tenantId: 't2', name: 'Example Sport', role: 'editor', available: true }]),
    ]);
    // The last-used Space: absent, as on a first sign-in.
    c.setQueryData(['space-preferences', 'item', SHELL_SPACE_ID, 'last-space'], { exists: false });
    return c;
  }, [oneTenant]);
  const router = useMemo(() => {
    const root = createRootRoute({ component: frame ?? Outlet });
    const page = createRoute({
      getParentRoute: () => root,
      path: '$',
      component: pageContent ?? (() => <>{children}</>),
    });
    return createRouter({
      routeTree: root.addChildren([page]),
      history: createMemoryHistory({ initialEntries: [initial] }),
    });
  }, [initial, children, frame, pageContent]);
  const auth = useMemo(() => ({ signOut: async () => undefined }) as never, []);
  return (
    <QueryClientProvider client={client}>
      <AuthContext.Provider value={auth}>
        <UserContext.Provider value={USER}>
          <RouterProvider router={router} />
        </UserContext.Provider>
      </AuthContext.Provider>
    </QueryClientProvider>
  );
}

function Page({ title }: { title: string }) {
  return (
    <div className="flex flex-1 items-center justify-center text-sm text-[var(--color-text-secondary)]">
      {title}
    </div>
  );
}

const Bar = () => (
  <Providers initial="/spaces">
    <div className="bg-[var(--color-background)]">
      <ShellTopBar />
    </div>
  </Providers>
);
const Profile = () => (
  <Providers initial="/spaces">
    <div className="relative h-72 bg-[var(--color-background)]">
      <ProfileButton />
    </div>
  </Providers>
);
/** Stand-in chats for the launcher's recent sessions: one with a preview, one untitled. */
function seedChats() {
  const now = Date.now();
  getChatState().actions.setSessions([
    {
      id: 'c1',
      title: 'Harbor redevelopment package',
      createdAt: now,
      updatedAt: now - 2 * 3600_000,
      messageCount: 8,
      preview: 'Checked the loudness of the evening report and listed what to fix',
    },
    {
      id: 'c2',
      title: 'Season four episode notes',
      createdAt: now,
      updatedAt: now - 26 * 3600_000,
      messageCount: 3,
    },
    { id: 'c3', title: '', createdAt: now, updatedAt: now - 3 * 86_400_000, messageCount: 0 },
    {
      id: 'c4',
      title: 'A very long title that goes on and on and on until it has to be cut off by the row',
      createdAt: now,
      updatedAt: now - 9 * 86_400_000,
      messageCount: 1,
    },
    {
      id: 'c5',
      title: 'Older chat that is not shown',
      createdAt: now,
      updatedAt: now - 20 * 86_400_000,
      messageCount: 1,
    },
  ]);
}
const LauncherPage = () => {
  seedChats();
  return (
    <Providers initial="/spaces">
      <div className="min-h-[34rem] bg-[var(--color-background)]">
        <ShellFrame>
          <Launcher />
        </ShellFrame>
      </div>
    </Providers>
  );
};
const LauncherOneTenantPage = () => {
  seedChats();
  return (
    <Providers initial="/spaces" oneTenant>
      <div className="min-h-[34rem] bg-[var(--color-background)]">
        <ShellFrame>
          <Launcher />
        </ShellFrame>
      </div>
    </Providers>
  );
};
const ShellBarAlone = () => (
  <Providers initial="/me">
    <ShellFrame>
      <Page title="A page under the shell bar alone (/me, /help, /chat/<id>)" />
    </ShellFrame>
  </Providers>
);
const SpaceFrameStory = () => (
  <Providers initial="/s/agents/">
    <SpaceFrame />
  </Providers>
);
/** Any Space may put anything in the slot; this is far wider than any bar. */
function WideContent() {
  return (
    <TopBarSlot>
      <div
        data-testid="wide-standin"
        className="flex shrink-0 items-center gap-2 rounded-md border border-dashed border-[var(--color-primary)] px-2"
        style={{ width: 3000 }}
      >
        {Array.from({ length: 30 }, (_, i) => (
          <button key={i} type="button" className="h-8 shrink-0 rounded border px-3 text-xs">
            Stand-in {i + 1}
          </button>
        ))}
      </div>
    </TopBarSlot>
  );
}
const WideSlot = () => (
  <Providers initial="/s/agents/" frame={SpaceFrame} pageContent={WideContent} />
);
const Screens = () => (
  <Providers initial="/spaces">
    <div className="grid h-[28rem] grid-cols-2 bg-[var(--color-background)]">
      <div className="flex">
        <SpaceNoAccess />
      </div>
      <div className="flex">
        <NoSpacesAssigned />
      </div>
    </div>
  </Providers>
);

type Maker = () => ReactElement;
function fourLooks(name: string, Component: Maker): Record<string, Story> {
  return Object.fromEntries(
    Object.entries(MODES).map(([mode, globals]) => [
      `${name}${mode}`,
      { render: () => <Component />, globals } satisfies Story,
    ])
  );
}

const launcherOneTenant = fourLooks('LauncherOneTenant', LauncherOneTenantPage);
export const LauncherOneTenantDarkGlass = launcherOneTenant.LauncherOneTenantDarkGlass;
export const LauncherOneTenantLightSolid = launcherOneTenant.LauncherOneTenantLightSolid;

const shellBar = fourLooks('ShellBar', Bar);
export const ShellBarDarkGlass = shellBar.ShellBarDarkGlass;
export const ShellBarDarkSolid = shellBar.ShellBarDarkSolid;
export const ShellBarLightGlass = shellBar.ShellBarLightGlass;
export const ShellBarLightSolid = shellBar.ShellBarLightSolid;

const profile = fourLooks('ProfileButton', Profile);
export const ProfileButtonDarkGlass = profile.ProfileButtonDarkGlass;
export const ProfileButtonDarkSolid = profile.ProfileButtonDarkSolid;
export const ProfileButtonLightGlass = profile.ProfileButtonLightGlass;
export const ProfileButtonLightSolid = profile.ProfileButtonLightSolid;

const launcher = fourLooks('Launcher', LauncherPage);
export const LauncherDarkGlass = launcher.LauncherDarkGlass;
export const LauncherDarkSolid = launcher.LauncherDarkSolid;
export const LauncherLightGlass = launcher.LauncherLightGlass;
export const LauncherLightSolid = launcher.LauncherLightSolid;

const shellFrame = fourLooks('ShellBarAlone', ShellBarAlone);
export const ShellBarAloneDarkGlass = shellFrame.ShellBarAloneDarkGlass;
export const ShellBarAloneDarkSolid = shellFrame.ShellBarAloneDarkSolid;
export const ShellBarAloneLightGlass = shellFrame.ShellBarAloneLightGlass;
export const ShellBarAloneLightSolid = shellFrame.ShellBarAloneLightSolid;

const spaceFrame = fourLooks('SpaceFrame', SpaceFrameStory);
export const SpaceFrameDarkGlass = spaceFrame.SpaceFrameDarkGlass;
export const SpaceFrameDarkSolid = spaceFrame.SpaceFrameDarkSolid;
export const SpaceFrameLightGlass = spaceFrame.SpaceFrameLightGlass;
export const SpaceFrameLightSolid = spaceFrame.SpaceFrameLightSolid;

const wideSlot = fourLooks('SpaceFrameWideSlot', WideSlot);
export const SpaceFrameWideSlotDarkGlass = wideSlot.SpaceFrameWideSlotDarkGlass;
export const SpaceFrameWideSlotDarkSolid = wideSlot.SpaceFrameWideSlotDarkSolid;
export const SpaceFrameWideSlotLightGlass = wideSlot.SpaceFrameWideSlotLightGlass;
export const SpaceFrameWideSlotLightSolid = wideSlot.SpaceFrameWideSlotLightSolid;

const screens = fourLooks('NoAccessAndEmpty', Screens);
export const NoAccessAndEmptyDarkGlass = screens.NoAccessAndEmptyDarkGlass;
export const NoAccessAndEmptyDarkSolid = screens.NoAccessAndEmptyDarkSolid;
export const NoAccessAndEmptyLightGlass = screens.NoAccessAndEmptyLightGlass;
export const NoAccessAndEmptyLightSolid = screens.NoAccessAndEmptyLightSolid;
