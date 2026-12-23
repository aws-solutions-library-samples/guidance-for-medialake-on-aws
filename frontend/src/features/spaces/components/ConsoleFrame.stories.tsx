/**
 * Console's frame in a real browser, without a login: the real `ConsoleFrame` (sidebar, shell
 * bar with Console's controls in the centre slot, the panels) over stub page content.
 *
 * No network, and no live assistant: the chat runtime is not mounted, so the prompt dock shows
 * (the environment counts as configured) and the chat panel opens on its own "not available"
 * text. The hooks read through TanStack Query, so the story seeds the cache under the keys
 * they use; a stand-in sign-in context and user hold the permissions. Calls that have no seed
 * (search profiles, entities, notifications list) fail quietly, as they would offline.
 *
 * One story per state, each in four looks (light and dark, glass and solid), set through the
 * preview's toolbar globals. The state is a story arg, so a viewport and a tenant count can be
 * changed from the URL (`&args=tenants:2;longName:true`):
 *
 * - `tenants` 1 or 2 (two shows the switcher chip)
 * - `longName` a very long tenant name
 * - `locale` `en` or `fr`
 * - `unread` the notification count (120 shows 99+)
 *
 * A unit test cannot measure layout. The bar is measured by driving these stories in a browser
 * at several widths (see the ticket 03 fix-pass notes).
 */
import { useEffect, useMemo, type ReactNode } from 'react';
import type { Meta, StoryObj } from '@storybook/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import {
  RouterProvider,
  createMemoryHistory,
  createRootRoute,
  createRoute,
  createRouter,
} from '@tanstack/react-router';
import { Settings } from 'lucide-react';
import { PermissionProvider } from '@/authorization';
import type { MediaLakeUser } from '@/authorization';
import { AuthContext } from '@/features/auth/context/AuthContext';
import { getAuthActions } from '@/features/auth/store/authStore';
import { meKeys } from '@/shared/api';
import { i18n } from '@/i18n';
import { notificationKeys } from '@/features/notifications/api/keys';
import { UploadManagerProvider } from '@/features/uploads';
import { useChatActions } from '@/features/chat';
import { useAssetBinActions } from '@/features/asset-bin';
import { useLayoutActions } from '@/stores/layoutStore';
import { ConsoleFrame } from '@/shared/components/layout/ConsoleFrame';

type State =
  | 'plain'
  | 'bin'
  | 'sidePanel'
  | 'chat'
  | 'banner'
  | 'bannerBin'
  | 'bannerSidePanel'
  | 'bannerChat'
  | 'mobileSearch';

interface Args {
  state: State;
  tenants: 1 | 2;
  longName: boolean;
  locale: 'en' | 'fr';
  unread: number;
  assistant: boolean;
}

const meta: Meta<Args> = {
  title: 'Spaces/Console frame',
  parameters: { layout: 'fullscreen' },
  args: { tenants: 2, longName: false, locale: 'en', unread: 4, assistant: true },
};
export default meta;
type Story = StoryObj<Args>;

const MODES = {
  DarkGlass: { mode: 'dark', reduceEffects: 'off' },
  DarkSolid: { mode: 'dark', reduceEffects: 'on' },
  LightGlass: { mode: 'light', reduceEffects: 'off' },
  LightSolid: { mode: 'light', reduceEffects: 'on' },
} as const;

const HOME = 't-home';
const SWITCHED = 't-sport';

/** Seeds the caches and the stand-in sign-in, then renders the real frame. */
function Harness({ state, tenants, longName, locale, unread, assistant }: Args) {
  const user = useMemo<MediaLakeUser>(
    () => ({
      userId: 'u1',
      // The banner shows for a platform administrator who has switched tenant.
      tenantId: state.startsWith('banner') ? SWITCHED : HOME,
      email: 'ada@example.com',
      scopes: assistant ? ['*:*', 'platform.*:*'] : ['assets:read', 'platform.*:*'],
    }),
    [state, assistant]
  );

  const client = useMemo(() => {
    const c = new QueryClient({
      defaultOptions: { queries: { retry: false, staleTime: Infinity } },
    });
    const name = longName
      ? 'The Example Broadcasting Corporation, Sports and Current Affairs Division'
      : 'Example News';
    c.setQueryData(meKeys.detail('profile'), {
      userId: 'u1',
      email: 'ada@example.com',
      displayName: 'Ada Lovelace',
      avatarUrl: null,
      mfaEnabled: false,
      groups: [],
    });
    c.setQueryData(meKeys.custom('active-tenant'), { tenantId: user.tenantId, name });
    c.setQueryData(
      meKeys.custom('tenants'),
      [
        { tenantId: user.tenantId, name, role: 'admin', available: true },
        { tenantId: 't-other', name: 'Example Sport', role: 'editor', available: true },
      ].slice(0, tenants)
    );
    c.setQueryData(notificationKeys.unreadCount(), { count: unread });
    return c;
  }, [tenants, longName, unread, user.tenantId]);

  const auth = useMemo(
    () =>
      ({
        signOut: async () => undefined,
        getAccessToken: async () => '',
        isAuthenticated: true,
      }) as never,
    []
  );

  useEffect(() => {
    void i18n.changeLanguage(locale);
  }, [locale]);

  useEffect(() => {
    getAuthActions().setUser({
      id: 'u1',
      email: 'ada@example.com',
      tenantId: user.tenantId,
      teams: [],
      roles: [],
      customClaims: { 'custom:home_tenant_id': HOME },
    });
  }, [user.tenantId]);

  const router = useMemo(() => {
    const root = createRootRoute({
      component: () => (
        // Help and the profile are in the shell top bar, which the frame draws.
        <ConsoleFrame />
      ),
    });
    const page = createRoute({ getParentRoute: () => root, path: '$', component: StubPage });
    return createRouter({
      routeTree: root.addChildren([page]),
      history: createMemoryHistory({ initialEntries: ['/assets'] }),
    });
  }, []);

  return (
    <QueryClientProvider client={client}>
      <AuthContext.Provider value={auth}>
        <PermissionProvider user={user}>
          <UploadManagerProvider>
            <div className="relative flex min-h-screen overflow-x-hidden bg-[var(--color-background)]">
              <RouterProvider router={router} />
              <Pose state={state} />
            </div>
          </UploadManagerProvider>
        </PermissionProvider>
      </AuthContext.Provider>
    </QueryClientProvider>
  );
}

/** Puts the frame in the state the story is about, the way a user would. */
function Pose({ state }: { state: State }) {
  const { toggleBin } = useAssetBinActions();
  const { openLeftSidebar } = useLayoutActions();
  const { openChat } = useChatActions();
  useEffect(() => {
    const timer = setTimeout(() => {
      if (state === 'bin' || state === 'bannerBin') toggleBin();
      if (state === 'sidePanel' || state === 'bannerSidePanel') {
        openLeftSidebar({
          title: 'Settings',
          menuItems: [
            { id: 'a', label: 'Users', icon: Settings, path: '/settings/users' },
            { id: 'b', label: 'Connectors', icon: Settings, path: '/settings/connectors' },
          ],
        });
      }
      if (state === 'chat' || state === 'bannerChat') openChat();
      if (state === 'mobileSearch') {
        document.querySelector<HTMLElement>('[data-testid="topbar-search-open"]')?.click();
      }
    }, 400);
    return () => clearTimeout(timer);
  }, [state, toggleBin, openLeftSidebar, openChat]);
  return null;
}

function StubPage(): ReactNode {
  return (
    <div className="flex flex-col gap-3 pt-4">
      <h1 className="text-xl font-semibold text-[var(--color-text)]">Assets</h1>
      {Array.from({ length: 24 }, (_, i) => (
        <p key={i} className="text-sm text-[var(--color-text-secondary)]">
          Stand-in page content, line {i + 1}. It scrolls inside the main area, under the bar.
        </p>
      ))}
    </div>
  );
}

function make(state: State, extra: Partial<Args> = {}): Record<keyof typeof MODES, Story> {
  return Object.fromEntries(
    Object.entries(MODES).map(([mode, globals]) => [
      mode,
      {
        args: { state, ...extra },
        render: (args) => <Harness {...args} />,
        globals,
      } satisfies Story,
    ])
  ) as unknown as Record<keyof typeof MODES, Story>;
}

const plain = make('plain');
export const PlainDarkGlass = plain.DarkGlass;
export const PlainDarkSolid = plain.DarkSolid;
export const PlainLightGlass = plain.LightGlass;
export const PlainLightSolid = plain.LightSolid;

const bin = make('bin');
export const BinOpenDarkGlass = bin.DarkGlass;
export const BinOpenDarkSolid = bin.DarkSolid;
export const BinOpenLightGlass = bin.LightGlass;
export const BinOpenLightSolid = bin.LightSolid;

const side = make('sidePanel');
export const SidePanelDarkGlass = side.DarkGlass;
export const SidePanelDarkSolid = side.DarkSolid;
export const SidePanelLightGlass = side.LightGlass;
export const SidePanelLightSolid = side.LightSolid;

const chat = make('chat');
export const ChatAndDockDarkGlass = chat.DarkGlass;
export const ChatAndDockDarkSolid = chat.DarkSolid;
export const ChatAndDockLightGlass = chat.LightGlass;
export const ChatAndDockLightSolid = chat.LightSolid;

const banner = make('banner');
export const TenantBannerDarkGlass = banner.DarkGlass;
export const TenantBannerDarkSolid = banner.DarkSolid;
export const TenantBannerLightGlass = banner.LightGlass;
export const TenantBannerLightSolid = banner.LightSolid;

const bannerBin = make('bannerBin');
export const BannerAndBinDarkGlass = bannerBin.DarkGlass;
export const BannerAndBinDarkSolid = bannerBin.DarkSolid;
export const BannerAndBinLightGlass = bannerBin.LightGlass;
export const BannerAndBinLightSolid = bannerBin.LightSolid;

const bannerSide = make('bannerSidePanel');
export const BannerAndSidePanelDarkGlass = bannerSide.DarkGlass;
export const BannerAndSidePanelDarkSolid = bannerSide.DarkSolid;
export const BannerAndSidePanelLightGlass = bannerSide.LightGlass;
export const BannerAndSidePanelLightSolid = bannerSide.LightSolid;

const bannerChat = make('bannerChat');
export const BannerAndChatDarkGlass = bannerChat.DarkGlass;
export const BannerAndChatDarkSolid = bannerChat.DarkSolid;
export const BannerAndChatLightGlass = bannerChat.LightGlass;
export const BannerAndChatLightSolid = bannerChat.LightSolid;

const mobileSearch = make('mobileSearch');
export const MobileSearchOpenDarkGlass = mobileSearch.DarkGlass;
export const MobileSearchOpenDarkSolid = mobileSearch.DarkSolid;
export const MobileSearchOpenLightGlass = mobileSearch.LightGlass;
export const MobileSearchOpenLightSolid = mobileSearch.LightSolid;
