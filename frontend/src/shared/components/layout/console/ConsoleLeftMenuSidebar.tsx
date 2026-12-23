import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from 'react';
import { createPortal } from 'react-dom';
import { Link, useMatchRoute, useRouter } from '@tanstack/react-router';
import {
  Home as HomeIcon,
  Copyright as CopyrightIcon,
  Layers as RectangleStackIcon,
  Image as PhotoIcon,
  Box as CubeIcon,
  FileCheck as DocumentCheckIcon,
  Settings as CogIcon,
  Bot as BotIcon,
  RefreshCw as ArrowPathRoundedSquareIcon,
  CircleUser as UserCircleIcon,
  LogOut as ArrowRightOnRectangleIcon,
  Users as UsersIcon,
  UsersRound as UserGroupIcon,
  Search as MagnifyingGlassIcon,
  ShieldCheck as ShieldCheckIcon,
  Cpu as CpuChipIcon,
  Zap as BoltIcon,
  Link as LinkIcon,
  Palette as SwatchIcon,
  BookOpen as BookOpenIcon,
  Building2 as BuildingOfficeIcon,
  Globe as GlobeIcon,
  LayoutDashboard as LayoutDashboardIcon,
  MessageSquare as ChatBubbleIcon,
  LayoutTemplate as SquaresPlusIcon,
  Terminal as TerminalIcon,
  CircleDollarSign as CostIcon,
  ArrowLeftRight as ArrowsIcon,
  Flag as FlagIcon,
  KeyRound as KeyRoundIcon,
  Webhook as WebhookIcon,
  Database as DatabaseIcon,
  List as ListIcon,
  Boxes as BoxesIcon,
  LifeBuoy as LifeBuoyIcon,
  Sparkles as SparklesIcon,
  Server as ServerIcon,
  Activity as ActivityIcon,
  Inbox as InboxIcon,
  Play as PlayIcon,
  Puzzle as PuzzleIcon,
  ChevronLeft as ChevronLeftIcon,
  Bookmark as BookmarkIcon,
  ClipboardCheck as ClipboardCheckIcon,
  ListChecks as ListChecksIcon,
  Sun as SunIcon,
  Moon as MoonIcon,
  Scissors as ScissorsIcon,
} from 'lucide-react';
import { Avatar, Button, Menu, MenuItem } from '@/shared/components/ui/primitives';
import { BrandMark } from '@/shared/components/ui/BrandMark';
import { SettingsModal } from '@/shared/components/ui/SettingsModal';
import { ThemeToggle } from '@/shared/components/ui/ThemeToggle';
import { useAgentDockToggle } from '@/features/chat/dock/useAgentDockToggle';
import { LeftSidebar } from '@/shared/components/layout/LeftSidebar';
import { MenuScroller } from '@/shared/components/layout/MenuScroller';
import { useIsNarrowViewport } from '@/shared/components/layout/useIsNarrowViewport';
import { ConnectorsNavBadge } from '@/features/connectors/components/ConnectorsNavBadge';
import { useI18n } from '@/i18n';
import {
  COLLECTIONS_LIST_PATH,
  COLLECTIONS_ORPHANED_PATH,
  COLLECTION_TYPES_PATH,
} from '@/features/collections/paths';
import {
  useIsLeftSidebarOpen,
  useLeftSidebarContent,
  useActiveParentSection,
  useActiveSecondaryMenu,
  useLayoutActions,
} from '@/stores/layoutStore';
import { useCanWithTenantSettings } from '@/features/tenants/hooks/useApiKeysEnabled';
import type { Action, Subject } from '@/authorization';
import { useOnboardingActions } from '@/features/onboarding';
import { useProfile } from '@/features/me';
import { useAuthUser } from '@/features/auth';
import { getInitials } from '@/shared/utils';
import { useColorMode, useThemeActions } from '@/stores/themeStore';
import { clsx } from 'clsx';

interface NavItemType {
  id: string;
  labelKey: string;
  icon: React.ComponentType<{ className?: string }>;
  path: string;
  /**
   * The URL prefix that means "inside this section", when it is not `path` itself.
   * Metadata enters at `/metadata/entities` yet owns every `/metadata/...` route.
   */
  sectionPath?: string;
  permission?: { action: Action; subject: Subject };
  /**
   * Visible when the user can see at least one of the section's lane items, in place of a
   * permission of its own. For a section whose pages answer to different subjects.
   */
  laneGated?: boolean;
  /**
   * When exactly one lane item is visible, the rail shows that item (its label, icon and
   * path) in place of the section's own.
   */
  soloTakesOver?: boolean;
}

interface InlineSubItem {
  labelKey: string;
  icon: React.ComponentType<{ className?: string }>;
  path: string;
  /**
   * Lit when the route is inside the section and no item's own path matches it. The
   * collections list owns a collection's detail page this way.
   */
  sectionDefault?: boolean;
  permission?: { action: Action; subject: Subject };
}

/** Titled sub-section within a secondary lane (e.g. Pipelines / Agents / Library). */
interface InlineSubGroup {
  id: string;
  labelKey: string;
  /**
   * Render no header even beside other groups. For a lead group whose one item is the
   * section's own page: a title over it would restate the rail item. It cannot be
   * folded; `labelKey` is still the group's accessible name.
   */
  headerless?: boolean;
  items: InlineSubItem[];
}

const navItems: NavItemType[] = [
  { id: 'home', labelKey: 'HOME', icon: HomeIcon, path: '/' },
  {
    id: 'workflows',
    labelKey: 'WORKFLOWS',
    icon: ArrowPathRoundedSquareIcon,
    path: '/workflows',
    permission: { action: 'read', subject: 'Workflow' },
  },
  {
    id: 'assets',
    labelKey: 'ASSETS',
    icon: PhotoIcon,
    path: '/assets',
    permission: { action: 'read', subject: 'Asset' },
  },
  {
    // Standalone blank video editor — editors and admins (anyone who can edit
    // assets). Videos are added by dragging them from the asset bin.
    id: 'editor',
    labelKey: 'VIDEO_EDITOR',
    icon: ScissorsIcon,
    path: '/editor',
    permission: { action: 'update', subject: 'Asset' },
  },
  {
    id: 'collections',
    labelKey: 'COLLECTIONS',
    icon: RectangleStackIcon,
    path: COLLECTIONS_LIST_PATH,
    // Types and Orphaned are pages of this section, reached from its lane, not rail
    // items of their own. `laneGated`, not `read Collection`: each of the three pages
    // has its own gate, and someone who may open Types or Orphaned but not the list
    // must still reach them. The list is the section root, so `path` is the section's
    // prefix too.
    laneGated: true,
  },
  {
    // Entities and Schema are one section: both live under `/metadata`, and the schema
    // is what gives an entity its fields. It carries no permission of its own because
    // neither `Entity` nor `Schema` alone decides it: it shows when the user can open at
    // least one of its lane items (`laneGated`), each of which names the subject it
    // leads to. A user who can open exactly one of them (a `Viewers` user holding
    // `entities:read`) gets that item on the rail under its own name (`soloTakesOver`),
    // so nobody clicks "Metadata" to find one page.
    id: 'metadata',
    labelKey: 'METADATA',
    icon: DatabaseIcon,
    path: '/metadata/entities',
    sectionPath: '/metadata',
    laneGated: true,
    soloTakesOver: true,
  },
  {
    id: 'review',
    labelKey: 'REVIEW',
    icon: DocumentCheckIcon,
    path: '/review',
    // The person identity queue (`/review/identity`) is a page of this section: it is
    // opened from the Identity queue on the review home, and lights this item.
    permission: { action: 'read', subject: 'Review' },
  },
  {
    id: 'settings',
    labelKey: 'SETTINGS',
    icon: CogIcon,
    path: '/settings',
    permission: { action: 'read', subject: 'Setting' },
  },
  {
    id: 'platform',
    labelKey: 'PLATFORM',
    icon: ServerIcon,
    path: '/platform',
    // The observability permission, not `manage`/`Platform`: an observability-only
    // operator still gets the rail (and lands on a page they're authorized for).
    // A full platform admin qualifies too — `platform.*` expands to every platform
    // subject. Items inside the lane keep their own, stricter gates.
    permission: { action: 'read', subject: 'PlatformObservability' },
  },
];

/**
 * Inline sub-groups keyed by parent nav id. Each group renders as a titled
 * sub-section in the secondary lane:
 *
 * - Pipelines — the automation surface (pipelines, their runs, node presets)
 * - Agents — the interactive surface (agents and their skills)
 * - Library — shared building blocks consumed by both pipelines and agents
 */
const inlineSubItems: Record<string, InlineSubGroup[]> = {
  workflows: [
    {
      id: 'pipelines',
      labelKey: 'SECONDARY_GROUPS.PIPELINES',
      items: [
        {
          labelKey: 'SECONDARY.PIPELINES',
          icon: ArrowsIcon,
          path: '/workflows/pipelines',
          permission: { action: 'read', subject: 'Workflow' },
        },
        {
          labelKey: 'SECONDARY.EXECUTIONS',
          icon: PlayIcon,
          path: '/workflows/executions',
          permission: { action: 'read', subject: 'Workflow' },
        },
        {
          labelKey: 'SECONDARY.PRESETS',
          icon: BookmarkIcon,
          // `Node`, matching the route's own gate in
          // routes/_layout/workflows/presets.tsx. The two must name the same
          // subject: they disagreed once (entry on `Workflow`, route on
          // `Pipeline`), so a principal holding one and not the other saw the
          // menu item and then hit the permission wall. Presets ride the node
          // catalog's capability — there is no separate preset subject.
          permission: { action: 'read', subject: 'Node' },
          path: '/workflows/presets',
        },
      ],
    },
    {
      id: 'agents',
      labelKey: 'SECONDARY_GROUPS.AGENTS',
      items: [
        {
          labelKey: 'SECONDARY.AGENTS',
          icon: TerminalIcon,
          path: '/workflows/agents',
          permission: { action: 'read', subject: 'Agent' },
        },
        {
          labelKey: 'SECONDARY.SKILLS',
          icon: PuzzleIcon,
          path: '/workflows/skills',
          permission: { action: 'read', subject: 'Agent' },
        },
      ],
    },
    {
      id: 'library',
      labelKey: 'SECONDARY_GROUPS.LIBRARY',
      items: [
        {
          // Gates on the existing Workflow subject — no new CASL subject in V1.
          // A dedicated `Template` subject is a later additive change and must
          // not be pre-built (owner-confirmed).
          labelKey: 'SECONDARY.TEMPLATES',
          icon: SquaresPlusIcon,
          path: '/workflows/templates',
          permission: { action: 'read', subject: 'Workflow' },
        },
        {
          labelKey: 'SECONDARY.PROMPTS',
          icon: ChatBubbleIcon,
          path: '/workflows/prompts',
          permission: { action: 'read', subject: 'Workflow' },
        },
        {
          labelKey: 'SECONDARY.AI_MODELS',
          icon: CpuChipIcon,
          path: '/workflows/ai-models',
          // Must match the route's own gate (routes/_layout/workflows/ai-models.tsx,
          // `read Model`, backend `models:read`). It gated on `Integration`, so
          // Viewers — who can read integrations but not models — got a menu item
          // that led straight to Access Denied.
          permission: { action: 'read', subject: 'Model' },
        },
        {
          // Node catalog moved here from Settings — it's workflow tooling.
          // `update Node` matches the route's own gate in
          // routes/_layout/workflows/nodes.tsx and the backend `nodes:update`
          // the page's writes require.
          labelKey: 'SECONDARY.NODES',
          icon: CubeIcon,
          path: '/workflows/nodes',
          permission: { action: 'update', subject: 'Node' },
        },
        {
          labelKey: 'SECONDARY.INTEGRATIONS',
          icon: KeyRoundIcon,
          path: '/workflows/integrations',
          permission: { action: 'read', subject: 'Integration' },
        },
      ],
    },
  ],
  // Collections — the list, then the two administration pages. Each item keeps the gate
  // of its route, so a user who may only read collections sees one item and gets no lane
  // (see `visibleLaneItemCount`).
  collections: [
    {
      id: 'collections-browse',
      labelKey: 'navigation:LANES.BROWSE',
      headerless: true,
      items: [
        {
          labelKey: 'navigation:SECONDARY.COLLECTIONS',
          icon: RectangleStackIcon,
          path: COLLECTIONS_LIST_PATH,
          sectionDefault: true,
          permission: { action: 'read', subject: 'Collection' },
        },
      ],
    },
    {
      id: 'collections-manage',
      labelKey: 'navigation:LANES.MANAGE',
      items: [
        {
          labelKey: 'navigation:SECONDARY.TYPES',
          icon: BoxesIcon,
          path: COLLECTION_TYPES_PATH,
          permission: { action: 'list', subject: 'CollectionType' },
        },
        {
          // Tenant admin view of collections whose owner left.
          labelKey: 'navigation:SECONDARY.ORPHANED',
          icon: InboxIcon,
          path: COLLECTIONS_ORPHANED_PATH,
          permission: { action: 'admin', subject: 'Collection' },
        },
      ],
    },
  ],
  // Settings (tenant plane) — same lane style as Workflows. Group labels stay
  // single words: the header's 10px/0.08em has to fit the 66px content box inside
  // the outlined header (72px stack, less 1px border and 2px padding per side).
  // Measured in Plus Jakarta Sans, the widest label we ship is "PIPELINES" at
  // 59.4px (6.6px clear); "DONNÉES" is 55.1px. For scale, the 10-character
  // "APPEARANCE" that drove commit 5078d4d4 is 78px and would still clip — hence
  // one short word, and hence Appearance living inside General.
  settings: [
    {
      id: 'general',
      labelKey: 'navigation:LANES.GENERAL',
      items: [
        {
          labelKey: 'navigation:OVERVIEW',
          icon: LayoutDashboardIcon,
          path: '/settings',
        },
        { labelKey: 'settings:GENERAL.TITLE', icon: CogIcon, path: '/settings/general' },
        // Appearance lives here rather than in a group of its own — a one-item
        // "APPEARANCE" header was both clipped and wasteful of lane height.
        { labelKey: 'settings:APPEARANCE.TITLE', icon: SwatchIcon, path: '/settings/appearance' },
        {
          labelKey: 'settings:API.TITLE',
          icon: KeyRoundIcon,
          path: '/settings/api',
          permission: { action: 'read', subject: 'ApiKey' },
        },
        // No gate: connecting an assistant grants nothing; it acts as the signed-in user.
        {
          labelKey: 'settings:AI_ASSISTANTS.TITLE',
          icon: BotIcon,
          path: '/settings/ai-assistants',
        },
        {
          labelKey: 'settings:WEBHOOKS.TITLE',
          icon: WebhookIcon,
          path: '/settings/webhooks',
          permission: { action: 'list', subject: 'Webhook' },
        },
      ],
    },
    {
      id: 'access',
      labelKey: 'navigation:LANES.ACCESS',
      items: [
        {
          labelKey: 'settings:USERS.TITLE',
          icon: UsersIcon,
          path: '/settings/users',
          // Same as the route guard: the page's list call needs users:list.
          permission: { action: 'list', subject: 'User' },
        },
        {
          labelKey: 'settings:TEAMS.TITLE',
          icon: UserGroupIcon,
          path: '/settings/teams',
          permission: { action: 'read', subject: 'Team' },
        },
        {
          labelKey: 'navigation:AGENTS_AND_TOOLS',
          icon: ShieldCheckIcon,
          path: '/settings/agents',
          permission: { action: 'manage', subject: 'Agent' },
        },
        {
          labelKey: 'settings:PERMISSIONS.TITLE',
          icon: ShieldCheckIcon,
          path: '/settings/permissions',
          permission: { action: 'read', subject: 'Permission' },
        },
        {
          // Activity sits with governance rather than in a group of its own:
          // "who did what" is the record of the access decisions made just
          // above it, and a one-item group spends a header + a group boundary
          // (~30px of lane height) to introduce a single 41px row.
          labelKey: 'settings:ACTIVITY.TITLE',
          icon: BoltIcon,
          path: '/settings/activity',
          permission: { action: 'list', subject: 'Activity' },
        },
      ],
    },
    {
      id: 'review',
      labelKey: 'navigation:LANES.REVIEW',
      items: [
        {
          labelKey: 'settings:REVIEW_TYPES.TITLE',
          icon: ListChecksIcon,
          path: '/settings/review-types',
          permission: { action: 'manage', subject: 'Review' },
        },
        {
          labelKey: 'settings:REVIEW_QUEUES.TITLE',
          icon: ClipboardCheckIcon,
          path: '/settings/review-queues',
          permission: { action: 'manage', subject: 'Review' },
        },
        {
          // Every reader keeps their own saved filters.
          labelKey: 'settings:REVIEW_FILTERS.TITLE',
          icon: ListChecksIcon,
          path: '/settings/review-filters',
          permission: { action: 'read', subject: 'Review' },
        },
      ],
    },
    {
      // Search profiles + connectors were two separate one-item groups ("SEARCH",
      // "SOURCES"). Both configure the data plane — how content gets in, and how
      // it gets found — so they read as one group, and Settings drops from six
      // group headers for twelve items to four.
      id: 'data',
      labelKey: 'navigation:LANES.DATA',
      items: [
        {
          labelKey: 'settings:SEARCH_PROFILES.TITLE',
          icon: MagnifyingGlassIcon,
          path: '/settings/search',
        },
        {
          labelKey: 'settings:CONNECTORS.TITLE',
          icon: LinkIcon,
          path: '/settings/connectors',
          permission: { action: 'list', subject: 'Connector' },
        },
        {
          // Tenant-wide register of the licensed images this tenant displays.
          // Gated on `read`/`Entity` rather than a Setting capability so the entry
          // matches what `GET /entities/art-credits` actually permits — the page
          // previously sat behind `manage`/`Platform`, which denied it to the
          // Editors who curate the art while the API served them 200.
          labelKey: 'settings:IMAGE_CREDITS.TITLE',
          icon: CopyrightIcon,
          path: '/settings/art-credits',
          permission: { action: 'read', subject: 'Entity' },
        },
      ],
    },
  ],
  // Platform (platform plane) — same lane style. `id` is 'platform' so the
  // section-detection `currentPath.startsWith('/platform')` works.
  platform: [
    {
      id: 'platform-identity',
      labelKey: 'navigation:LANES.IDENTITY',
      items: [
        {
          labelKey: 'navigation:OVERVIEW',
          icon: LayoutDashboardIcon,
          path: '/platform',
          permission: { action: 'manage', subject: 'Platform' },
        },
        {
          labelKey: 'settings:GLOBAL_USERS.TITLE',
          icon: UsersIcon,
          path: '/platform/users',
          permission: { action: 'manage', subject: 'Platform' },
        },
        {
          labelKey: 'settings:TENANTS.TITLE',
          icon: BuildingOfficeIcon,
          path: '/platform/tenants',
          permission: { action: 'manage', subject: 'Platform' },
        },
        {
          labelKey: 'settings:TENANT_CONFIG.TITLE',
          icon: CogIcon,
          path: '/platform/tenant-config',
          permission: { action: 'manage', subject: 'Platform' },
        },
        {
          labelKey: 'settings:RELEASE_FLAGS.TITLE',
          icon: FlagIcon,
          path: '/platform/release-flags',
          permission: { action: 'manage', subject: 'Platform' },
        },
        {
          labelKey: 'settings:PLATFORM_OVERVIEW.NAV_DELEGATION',
          icon: ArrowsIcon,
          path: '/platform/delegation',
          permission: { action: 'manage', subject: 'Platform' },
        },
      ],
    },
    {
      id: 'platform-health',
      labelKey: 'navigation:LANES.HEALTH',
      items: [
        {
          labelKey: 'settings:PLATFORM_OBSERVABILITY.TITLE',
          icon: ActivityIcon,
          path: '/platform/observability',
          permission: { action: 'read', subject: 'PlatformObservability' },
        },
        {
          labelKey: 'settings:PLATFORM_OBSERVABILITY.INBOX.TITLE',
          icon: InboxIcon,
          path: '/platform/observability/dlq',
          permission: { action: 'read', subject: 'PlatformObservability' },
        },
        {
          labelKey: 'settings:PLATFORM_OVERVIEW.NAV_ACTIVITY',
          icon: BoltIcon,
          path: '/platform/activity',
          permission: { action: 'list', subject: 'PlatformActivity' },
        },
        {
          // Cost attribution (added on main) — platform-wide operational spend.
          labelKey: 'settings:COST.TITLE',
          icon: CostIcon,
          path: '/platform/cost',
          permission: { action: 'manage', subject: 'Platform' },
        },
        {
          labelKey: 'navigation:AGENT_CATALOGUE',
          icon: TerminalIcon,
          path: '/platform/agent-catalogue',
          permission: { action: 'manage', subject: 'PlatformAgent' },
        },
        {
          labelKey: 'settings:SERVICE_CONSOLE.TITLE',
          icon: TerminalIcon,
          path: '/platform/console',
          permission: { action: 'manage', subject: 'Platform' },
        },
      ],
    },
    {
      id: 'platform-environment',
      labelKey: 'navigation:LANES.ENV',
      items: [
        {
          labelKey: 'settings:REGIONS.TITLE',
          icon: GlobeIcon,
          path: '/platform/regions',
          permission: { action: 'manage', subject: 'Setting' },
        },
        {
          labelKey: 'settings:SEARCH_INDEXES.TITLE',
          icon: MagnifyingGlassIcon,
          path: '/platform/search-indexes',
          permission: { action: 'manage', subject: 'Setting' },
        },
      ],
    },
  ],
  // The V2 authoring order IS the lane order: a field is referenced by a block, and a
  // block is published as majors. Reversing it would put the last step first.
  //
  // ONE schema group, not two. This briefly carried a `Registry` group holding the V1
  // typed-schema list, which is what made the word "registry" ambiguous: it named the legacy
  // surface while Fields and Blocks ARE the registry. The V1 list is gone, so the ambiguity
  // goes with it and there is one group describing one system.
  //
  // Entities leads the lane without a header: it is the section's own page, and the records
  // come before the schema that shapes them.
  metadata: [
    {
      id: 'metadata-records',
      labelKey: 'navigation:LANES.BROWSE',
      headerless: true,
      items: [
        {
          labelKey: 'navigation:SECONDARY.ENTITIES',
          icon: CubeIcon,
          path: '/metadata/entities',
          permission: { action: 'read', subject: 'Entity' },
        },
      ],
    },
    {
      id: 'metadata-schema',
      labelKey: 'navigation:LANES.SCHEMA',
      items: [
        {
          labelKey: 'navigation:SECONDARY.FIELDS',
          icon: ListIcon,
          path: '/metadata/schema/fields',
          // `/metadata/schema` renders the field catalog too, and no item path matches it.
          sectionDefault: true,
          permission: { action: 'read', subject: 'Schema' },
        },
        {
          labelKey: 'navigation:SECONDARY.BLOCKS',
          icon: BoxesIcon,
          path: '/metadata/schema/blocks',
          permission: { action: 'read', subject: 'Schema' },
        },
      ],
    },
  ],
};

const KNOWN_LANE_GROUP_KEYS = new Set(
  Object.entries(inlineSubItems).flatMap(([sectionId, groups]) =>
    groups.map((group) => `${sectionId}:${group.id}`)
  )
);

/** Retain only current, namespaced lane-group boolean preferences. */
// Pure helpers are exported so focused tests cover hydration and route semantics.
// eslint-disable-next-line react-refresh/only-export-components
export function sanitizeLaneCollapseState(value: unknown): Record<string, boolean> {
  if (
    value === null ||
    typeof value !== 'object' ||
    Array.isArray(value) ||
    (Object.getPrototypeOf(value) !== Object.prototype && Object.getPrototypeOf(value) !== null)
  ) {
    return {};
  }

  return Object.fromEntries(
    Object.entries(value).filter(
      ([key, collapsed]) => KNOWN_LANE_GROUP_KEYS.has(key) && typeof collapsed === 'boolean'
    )
  );
}

/** Match a route exactly at an item's path boundary, never at a near prefix. */
// Pure helpers are exported so focused tests cover hydration and route semantics.
// eslint-disable-next-line react-refresh/only-export-components
export function isPathWithinBoundary(currentPath: string, itemPath: string): boolean {
  return currentPath === itemPath || currentPath.startsWith(`${itemPath}/`);
}

/**
 * The one item path a route belongs to: the longest path the route sits within.
 *
 * Longest wins so the most specific owner takes a route: `/collections/types` lights
 * Types in the collections lane and not All, while `/review/<id>` and `/review/identity`
 * both light Review on the rail.
 */
// eslint-disable-next-line react-refresh/only-export-components
export function longestMatchingPath(
  currentPath: string,
  itemPaths: readonly string[]
): string | undefined {
  return itemPaths
    .filter((path) => isPathWithinBoundary(currentPath, path))
    .sort((a, b) => b.length - a.length)[0];
}

/** A lane with fewer items than this restates its rail item, so the section gets none. */
const MIN_LANE_ITEMS = 2;

/** The lane items of a section this user may see, in lane order. */
function visibleLaneItems(
  sectionId: string,
  can: (action: Action, subject: Subject) => boolean
): InlineSubItem[] {
  return (inlineSubItems[sectionId] ?? [])
    .flatMap((group) => group.items)
    .filter((item) => !item.permission || can(item.permission.action, item.permission.subject));
}

/** How many of a section's lane items this user may see. */
// eslint-disable-next-line react-refresh/only-export-components
export function visibleLaneItemCount(
  sectionId: string,
  can: (action: Action, subject: Subject) => boolean
): number {
  return visibleLaneItems(sectionId, can).length;
}

/**
 * The sections that get a secondary lane for this user: those with at least two visible
 * items. With one item the lane would only repeat the rail item beside it.
 */
// eslint-disable-next-line react-refresh/only-export-components
export function laneSectionIdsFor(can: (action: Action, subject: Subject) => boolean): string[] {
  return Object.keys(inlineSubItems).filter(
    (sectionId) => visibleLaneItemCount(sectionId, can) >= MIN_LANE_ITEMS
  );
}

/**
 * The lane item a route lights: the longest item path the route sits within, else the
 * section's default item.
 */
// eslint-disable-next-line react-refresh/only-export-components
export function activeLaneItemPath(
  activeRoute: string,
  items: ReadonlyArray<{ path: string; sectionDefault?: boolean }>
): string | undefined {
  return (
    longestMatchingPath(
      activeRoute,
      items.map((item) => item.path)
    ) ?? items.find((item) => item.sectionDefault)?.path
  );
}

/** The URL prefix a rail item owns. */
function sectionPathOf(item: NavItemType): string {
  return item.sectionPath ?? item.path;
}

/** One rail item as this user sees it. `labelKey` is namespace-qualified. */
export interface RailItem {
  id: string;
  labelKey: string;
  icon: React.ComponentType<{ className?: string }>;
  path: string;
  sectionPath: string;
}

/**
 * The rail for this user: which items show, and under which label, icon and path.
 *
 * An item shows when its permission allows it, or, for a `laneGated` section, when at
 * least one of its lane items does. A `laneGated` item links to the first lane item the
 * user may open, never to a page they may not: a user who can read Schema and not
 * Entities gets a Metadata link that opens Fields. A `soloTakesOver` section with exactly
 * one visible lane item is shown as that item, so the rail names the one page it leads to.
 */
// eslint-disable-next-line react-refresh/only-export-components
export function railItemsFor(can: (action: Action, subject: Subject) => boolean): RailItem[] {
  return navItems.flatMap((item) => {
    const laneItems = visibleLaneItems(item.id, can);
    const visible = item.laneGated
      ? laneItems.length > 0
      : !item.permission || can(item.permission.action, item.permission.subject);
    if (!visible) return [];
    const first = item.laneGated ? laneItems[0] : undefined;
    const solo = item.soloTakesOver && laneItems.length === 1 ? laneItems[0] : undefined;
    return [
      {
        id: item.id,
        labelKey: solo ? solo.labelKey : `navigation:${item.labelKey}`,
        icon: solo ? solo.icon : item.icon,
        path: first ? first.path : item.path,
        sectionPath: sectionPathOf(item),
      },
    ];
  });
}

// ── Lane-split rail dimensions ──────────────────────────────────────────────
// Expanded: icon + label rail. When a secondary lane opens, the primary rail
// compacts (labels shrink but stay visible) and a secondary lane + hairline
// rule appear beside it.
const RAIL_EXPANDED = 70; // primary rail width with labels
const RAIL_COMPACT = 56; // primary rail width when compacted (icon + condensed label)
// Hairline divider + collapse handle gutter. 24 px so the handle can be a 24×24 target
// (WCAG 2.2 2.5.8); at 16 px the neighbouring lane clipped a 24 px button.
const RULE_WIDTH = 24;
const LANE_WIDTH = 76; // secondary lane width when open

const LANE_TRANSITION = 'width 0.35s cubic-bezier(0.22, 1, 0.36, 1)';

export interface ConsoleLeftMenuSidebarProps {
  onSignOutClick?: () => void;
}

// The lane-split secondary column. Renders titled sub-sections (groups) of
// icon + text items for the active parent section. Vertically anchored so its
// middle lines up with the parent icon (`top` is computed by the parent from
// live measurements).

/**
 * localStorage key persisting which secondary-lane groups the user has collapsed.
 * Separate from `medialake:settings-menu-collapsed` (the settings panel) so the two
 * menus cannot fight over one another's group ids.
 */
const LANE_COLLAPSE_STORAGE_KEY = 'medialake:lane-groups-collapsed';

// eslint-disable-next-line react-refresh/only-export-components
export function getLaneCollapseStorageKey(userId?: string, tenantId?: string): string | null {
  const normalizedUserId = userId?.trim();
  const normalizedTenantId = tenantId?.trim();
  return normalizedUserId && normalizedTenantId
    ? `${LANE_COLLAPSE_STORAGE_KEY}:${encodeURIComponent(normalizedUserId)}:${encodeURIComponent(normalizedTenantId)}`
    : null;
}

// eslint-disable-next-line react-refresh/only-export-components
export function loadLaneCollapseState(
  storage: Pick<Storage, 'getItem' | 'removeItem'>,
  storageKey: string | null
): Record<string, boolean> {
  try {
    storage.removeItem(LANE_COLLAPSE_STORAGE_KEY);
    if (!storageKey) return {};
    const raw = storage.getItem(storageKey);
    return raw ? sanitizeLaneCollapseState(JSON.parse(raw)) : {};
  } catch {
    return {};
  }
}

interface SecondaryLaneProps {
  groups: InlineSubGroup[];
  activeRoute: string;
  open: boolean;
  top: number;
  stackRef: React.RefObject<HTMLDivElement | null>;
  onSelect: () => void;
  /** Parent nav id, used to namespace persisted collapse state per section. */
  sectionId: string;
  /** Exact user+tenant persistence key; null while no scoped identity exists. */
  storageKey: string | null;
}

function SecondaryLane({
  groups,
  activeRoute,
  open,
  top,
  stackRef,
  onSelect,
  sectionId,
  storageKey,
}: SecondaryLaneProps) {
  const { t } = useI18n('navigation');
  // Also hides the API keys entry while the tenant has API keys off.
  const can = useCanWithTenantSettings();

  // Per-group collapsed state, persisted so a lane the user folded down stays
  // folded across reloads. Same shape and failure handling as the settings panel.
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>(() =>
    typeof window === 'undefined' ? {} : loadLaneCollapseState(window.localStorage, storageKey)
  );

  useEffect(() => {
    if (!storageKey) return;
    try {
      window.localStorage.setItem(storageKey, JSON.stringify(collapsed));
    } catch {
      // Ignore persistence failures (e.g. private browsing).
    }
  }, [collapsed, storageKey]);

  const toggleGroup = useCallback((key: string) => {
    setCollapsed((prev) => ({ ...prev, [key]: !prev[key] }));
  }, []);

  // Permission-filter items; groups with nothing visible disappear entirely.
  const visibleGroups = groups
    .map((group) => ({
      ...group,
      items: group.items.filter(
        (item) => !item.permission || can(item.permission.action, item.permission.subject)
      ),
    }))
    .filter((group) => group.items.length > 0);

  if (visibleGroups.length === 0) return null;

  // Determine the SINGLE active item via longest-prefix match. A section-root
  // item (e.g. Overview at '/settings' or '/platform') is a path prefix of every
  // sub-route, so a naive `startsWith` kept Overview highlighted everywhere.
  // Picking the most specific matching path fixes that: Overview lights up only
  // on the exact root, and each sub-page lights up its own item.
  const activeItemPath = activeLaneItemPath(
    activeRoute,
    visibleGroups.flatMap((g) => g.items)
  );

  // One group needs no header. The lane only ever opens for the section you are
  // already in, so a lone label restates the rail item you just clicked — the
  // same redundancy that got the parent heading removed below. Covers both a
  // single-group section (Schema) and a multi-group one that permissions have
  // narrowed to one. The `aria-label` stays either way, so the grouping is still
  // announced.
  const showGroupHeaders = visibleGroups.length > 1;

  return (
    <div
      ref={stackRef}
      className={clsx(
        // gap-5 (20px) between groups against gap-0.5 (2px) within one. Proximity
        // is the strongest grouping cue available at this width, and it was
        // originally spending only 8px vs 2px to make the distinction.
        //
        // left-0.5 rather than left-1: the outlined header (below) spends 3px per
        // side on border + padding, and widening the stack from 68px to 72px is
        // what keeps the longest label clear of it.
        'absolute left-0.5 right-0.5 flex flex-col gap-5 transition-[opacity,transform] duration-300 ease-out',
        // pb-2 keeps the last item off the bottom edge once the lane is scrolled
        // to the end (the lane is the scroll container; padding on an absolutely
        // positioned child is the part that reliably lands in its scroll extent).
        'pb-2',
        open ? 'opacity-100 translate-x-0' : 'pointer-events-none opacity-0 -translate-x-2'
      )}
      style={{ top }}
    >
      {/* No parent heading: the lane only ever opens for the section you're
          already in, so repeating its name above the first group ("Workflows"
          over "Pipelines") was redundant. */}
      {visibleGroups.map((group) => {
        const groupKey = `${sectionId}:${group.id}`;
        const holdsActiveItem = group.items.some((i) => i.path === activeItemPath);
        // The group containing the current page is always shown expanded, so the
        // page you are on can never be hidden inside a folded group. Derived from
        // the route, so no state has to be corrected when you navigate.
        const showHeader = showGroupHeaders && !group.headerless;
        const isCollapsed = showHeader && !!collapsed[groupKey] && !holdsActiveItem;
        const contentId = `lane-group-${groupKey.replace(/[^a-zA-Z0-9]/g, '-')}`;
        return (
          <div
            key={group.id}
            role="group"
            aria-label={t(group.labelKey)}
            className="flex flex-col gap-0.5"
          >
            {/* The header IS the divider, and now also the collapse control. A thin
                rounded outline reads as one object — "this is a section, and it
                starts here" — where a separate rule plus a label were two marks
                doing one job, and the rule had to be suppressed on the first group
                so the lane opened with an unexplained line-less header.

                Making it a real <button> resolves what was otherwise a false
                affordance: an outlined, rounded, accent-coloured box looks
                clickable, and in this codebase the settings panel's section
                headers genuinely are collapse toggles. Now it matches. It also
                gives the densest lanes (Settings, Platform — 12 items each) a way
                to fold away the groups you don't use, which is the original
                complaint this whole change set is about.

                There is deliberately NO chevron: the content box is 66px and the
                widest label, "PIPELINES", is 59.4px, so an inline 8px+gap icon
                would clip it. Collapsed state is carried by the header dropping
                from accent to secondary ink, plus `aria-expanded` for AT, plus the
                obvious absence of the rows.

                Colour comes from `--color-primary-text`, not `--color-primary`:
                that token is derived per theme as
                ensureTextContrast(primary, background), so it clears AA as TEXT in
                all 28 theme x mode combinations — raw `--color-primary` is a fill
                colour and measured below 4.5:1 in 5 of them. The border stays
                neutral so the outline frames the accent instead of competing with
                it, and so it cannot be mistaken for a selected row.

                The outline uses `--color-border`, NOT `--surface-border`: measured
                across all 56 theme x mode x reduceEffects combinations, the surface
                token flattens to 1.00:1 against the background in aurora, waves and
                silk (all light + glass) — a white hairline on a white background, so
                the box silently disappeared in three themes. `--color-border` is
                equally neutral and never drops below 1.17:1. Both are subtle by
                design; the section's identity is carried by the AA-compliant accent
                label, with the outline as reinforcement. */}
            {showHeader && (
              <button
                type="button"
                onClick={() => toggleGroup(groupKey)}
                aria-expanded={!isCollapsed}
                aria-controls={contentId}
                className={clsx(
                  'mb-1 w-full cursor-pointer truncate rounded-md border px-0.5 py-0.5',
                  'text-center text-[0.625rem] font-semibold uppercase tracking-[0.08em]',
                  'border-[var(--color-border)] transition-colors duration-200',
                  isCollapsed
                    ? 'text-text-secondary hover:text-[var(--color-primary-text)]'
                    : 'text-[var(--color-primary-text)] hover:border-[var(--color-primary)]'
                )}
              >
                {t(group.labelKey)}
              </button>
            )}
            {!isCollapsed && (
              <div id={contentId} className="flex flex-col gap-0.5">
                {group.items.map((item) => {
                  const Icon = item.icon;
                  const isActive = item.path === activeItemPath;
                  const label = t(item.labelKey);
                  return (
                    <Link
                      key={item.path}
                      to={item.path}
                      onClick={onSelect}
                      // Tour anchor from the path: /workflows/pipelines -> lane-workflows-pipelines.
                      data-onboarding={`lane${item.path.replace(/\//g, '-')}`}
                      aria-current={isActive ? 'page' : undefined}
                      // `line-clamp-2` silently drops the tail of a long label
                      // ("Observability", "Search Indexes") with no way to recover
                      // it. Native `title` is the recovery path already used for
                      // truncated text elsewhere (PermissionMatrixHeader,
                      // TraceTimeline, and the ConnectorsNavBadge in this very
                      // lane). AT is unaffected either way — the full label is the
                      // accessible name.
                      title={label}
                      className={clsx(
                        'group flex flex-col items-center gap-0.5 rounded-md px-1 py-1.5',
                        'text-center text-[0.6rem] leading-tight transition-all duration-300',
                        // Selected = primary ink + glow, like the primary rail (no
                        // filled box), PLUS the underline on the label below. The
                        // underline is not decoration: with the fill and the left
                        // bar both gone, colour was carrying the whole "you are
                        // here" signal, and WCAG 1.4.1 asks that colour not be the
                        // only means of conveying information. Presence/absence of
                        // a line is a geometric cue that survives any colour-vision
                        // deficiency or a washed-out display.
                        //
                        // Ink is `--color-primary-text` (AA in all 28 theme x mode
                        // combinations) rather than raw `--color-primary`, which
                        // measures 3.45–4.31:1 in five of them — below AA for text
                        // this size.
                        //
                        // Inactive rows are NOT dimmed with `opacity-70` (which is
                        // what the primary rail does). At this size that is an
                        // accessibility bug, not a style: textSecondary under 70%
                        // alpha measures 2.67–4.4:1 and fails AA in 20 of the 28
                        // theme x mode combinations, where full-strength
                        // textSecondary passes all 28 at a 4.66:1 floor. The token
                        // docs in tailwind.config.ts make the same point about
                        // `text-tertiary` — textSecondary at 75% alpha, declared
                        // "NOT usable below text-xs" — and these labels are 9.6px,
                        // where WCAG grants no large-text exemption. De-emphasis
                        // here comes from the colour difference alone.
                        isActive
                          ? 'font-medium text-[var(--color-primary-text)]'
                          : 'text-text-secondary hover:text-[var(--color-primary-text)]'
                      )}
                    >
                      <Icon
                        className={clsx(
                          'w-[15px] h-[15px] shrink-0 transition-all duration-300',
                          // Same `drop-shadow-[0_0_Npx_var(--color-primary)]`
                          // construction the rail already uses, at 10px rather than
                          // its 14px: these icons are 15px against the rail's 20px,
                          // so the rail's radius blooms out of a 76px lane. It has
                          // to be a class, not a style prop — `Icon` is typed
                          // ComponentType<{ className?: string }>, which is why the
                          // rail wraps its icon in a div to carry the filter.
                          isActive
                            ? 'drop-shadow-[0_0_10px_var(--color-primary)]'
                            : 'group-hover:drop-shadow-[0_0_8px_var(--color-primary)]'
                        )}
                      />
                      {/* The underline hangs off the LABEL, not the row, so it is as
                          wide as the text instead of a fixed stub. `w-fit` survives
                          `line-clamp-2`'s `display:-webkit-box` — measured, 29 of
                          the 32 lane labels are single-line and the box matches
                          their text width exactly (Nodes 27.8px, Observability
                          55.5px). The three that wrap (Review Queues, Search
                          Profiles, Search Indexes) resolve to the full 64px, which
                          is close to their natural width anyway since they are the
                          longest labels we have.

                          Border width and padding are applied in BOTH states, with
                          only the colour changing, so selecting a row cannot shift
                          the lane's layout by the 3.5px the rule occupies.

                          Raw `--color-primary` is correct here where it would not be
                          for the text: a rule is a graphical object, so the 3:1
                          non-text threshold applies and primary clears that in all
                          28 theme x mode combinations. */}
                      <span
                        className={clsx(
                          'line-clamp-2 w-fit max-w-full border-b-[1.5px] pb-0.5',
                          isActive ? 'border-[var(--color-primary)]' : 'border-transparent'
                        )}
                      >
                        {label}
                      </span>
                      {item.path === '/settings/connectors' && <ConnectorsNavBadge />}
                    </Link>
                  );
                })}
              </div>
            )}
          </div>
        );
      })}
    </div>
  );
}

// Hairline divider between the primary rail and the secondary lane, with a
// circular collapse handle. Only interactive/visible while the lane is open.

interface LaneRuleProps {
  open: boolean;
  onCollapse: () => void;
  label: string;
}

function LaneRule({ open, onCollapse, label }: LaneRuleProps) {
  return (
    <div
      className="relative my-8 flex shrink-0 justify-center self-stretch"
      style={{
        width: open ? RULE_WIDTH : 0,
        opacity: open ? 1 : 0,
        transition: `${LANE_TRANSITION}, opacity 0.3s ease`,
      }}
      aria-hidden={!open}
    >
      <div className="h-full w-px bg-gradient-to-b from-transparent via-[var(--surface-border)] to-transparent" />
      <button
        type="button"
        onClick={onCollapse}
        aria-label={label}
        tabIndex={open ? 0 : -1}
        className={clsx(
          'absolute left-1/2 top-1/2 flex h-6 w-6 -translate-x-1/2 -translate-y-1/2 items-center justify-center rounded-full',
          'border border-[var(--surface-border)] bg-[var(--surface-bg)] text-text-secondary transition-colors duration-150',
          'hover:text-primary hover:border-[var(--color-primary)]',
          !open && 'pointer-events-none'
        )}
      >
        <ChevronLeftIcon className="h-3.5 w-3.5" />
      </button>
    </div>
  );
}

export function ConsoleLeftMenuSidebar({ onSignOutClick }: ConsoleLeftMenuSidebarProps) {
  const { t } = useI18n(['common', 'navigation', 'chat']);
  const agentDock = useAgentDockToggle();
  const authUser = useAuthUser();
  const laneStorageKey = getLaneCollapseStorageKey(authUser?.id, authUser?.tenantId);
  const [isSettingsModalOpen, setIsSettingsModalOpen] = useState(false);
  const [stackTop, setStackTop] = useState(0);
  const laneRef = useRef<HTMLElement | null>(null);
  const stackRef = useRef<HTMLDivElement | null>(null);
  const navRef = useRef<HTMLElement | null>(null);
  const itemRefs = useRef<Record<string, HTMLElement | null>>({});
  const matchRoute = useMatchRoute();
  const router = useRouter();
  const isNarrow = useIsNarrowViewport();

  const isLeftSidebarOpen = useIsLeftSidebarOpen();
  const leftSidebarContent = useLeftSidebarContent();
  const activeParentSection = useActiveParentSection();
  const activeSecondaryMenu = useActiveSecondaryMenu();

  // Also hides the API keys entry while the tenant has API keys off.
  const can = useCanWithTenantSettings();

  const { openTours } = useOnboardingActions();
  const { data: profile } = useProfile();
  const colorMode = useColorMode();
  const { toggleColorMode } = useThemeActions();
  const colorModeLabel =
    colorMode === 'dark'
      ? t('NAVIGATION.SWITCH_TO_LIGHT_MODE')
      : t('NAVIGATION.SWITCH_TO_DARK_MODE');

  const visibleNavItems = railItemsFor(can);

  const {
    closeLeftSidebar,
    setLeftMenuSidebarWidth,
    setActiveSecondaryMenu,
    setActiveParentSection,
    setActiveLeftSidebarItem,
  } = useLayoutActions();

  const currentPath = router.state.location.pathname;
  // Every item's path, not only the visible ones: a route owned by an item this user
  // cannot see must not fall through to that item's parent.
  const activeRailPath = longestMatchingPath(currentPath, navItems.map(sectionPathOf));

  // Which sections have a lane for THIS user. Joined to a string so the effects below
  // re-run when the set changes (permissions arriving) and not on every render.
  const laneIdsKey = laneSectionIdsFor(can).join('|');

  /**
   * The URL prefix that means "inside section X", taken from the nav item's own `path`.
   *
   * Previously this was assumed to be `/${parentId}`, which quietly required a section's
   * id to equal its first URL segment. Every section that had a lane happened to satisfy that
   * (`settings` → `/settings`), so the assumption held — but it is why SCHEMA could not have
   * one: its path is `/metadata/schema`, and `'/metadata/schema'.startsWith('/schema')` is
   * false, so the lane would never auto-open on navigation and never auto-collapse on
   * leaving. Reading the prefix off the item removes the coupling instead of renaming routes
   * to satisfy it.
   */
  const laneSectionPrefixes = useMemo<Array<{ parentId: string; prefix: string }>>(
    () =>
      (laneIdsKey === '' ? [] : laneIdsKey.split('|')).map((parentId) => {
        const item = navItems.find((candidate) => candidate.id === parentId);
        return { parentId, prefix: item ? sectionPathOf(item) : `/${parentId}` };
      }),
    [laneIdsKey]
  );
  const hasLane = (sectionId: string) =>
    laneSectionPrefixes.some(({ parentId }) => parentId === sectionId);

  // ── Lane-split derived state ───────────────────────────────────────────
  // The lane is only open for sections that define secondary items (workflows).
  const laneSection =
    activeSecondaryMenu && hasLane(activeSecondaryMenu) ? activeSecondaryMenu : null;
  const laneOpen = laneSection !== null;
  const laneGroups = laneSection ? inlineSubItems[laneSection] : [];

  const planeWidth = laneOpen ? RAIL_COMPACT : RAIL_EXPANDED;
  const shellWidth = laneOpen ? RAIL_COMPACT + RULE_WIDTH + LANE_WIDTH : RAIL_EXPANDED;

  // Keep the layout store in sync so the main content margin tracks the shell.
  useEffect(() => {
    setLeftMenuSidebarWidth(shellWidth);
  }, [shellWidth, setLeftMenuSidebarWidth]);

  // Auto-open the lane when navigating within a section that has one. Runs only
  // on route change, so an explicit collapse (handle / Esc / re-click) sticks.
  //
  // Longest prefix first: `/metadata/schema` and `/metadata/entities` share a parent
  // segment, so a shorter prefix could otherwise claim a path that belongs to a sibling.
  useEffect(() => {
    const ordered = [...laneSectionPrefixes].sort((a, b) => b.prefix.length - a.prefix.length);
    for (const { parentId, prefix } of ordered) {
      if (isPathWithinBoundary(currentPath, prefix)) {
        setActiveParentSection(parentId);
        // On a phone the lane stays folded; the highlighted parent item opens it.
        if (!isNarrow) setActiveSecondaryMenu(parentId);
        return;
      }
    }
  }, [currentPath, isNarrow, laneSectionPrefixes, setActiveParentSection, setActiveSecondaryMenu]);

  // Dismiss the Settings/Platform Config panel whenever the route leaves those
  // sections (command palette, in-page links, browser back/forward, …). Guarded
  // by a path-change check so opening the panel without navigating (Settings
  // opens in place) doesn't immediately close it.
  // Collapse the secondary lane when navigation leaves every section that has
  // one (command palette, in-page links, browser back/forward).
  //
  // This used to be gated on `isLeftSidebarOpen`, which was correct while
  // Settings/Platform opened the wide LeftSidebar panel. They now use the inline
  // lane and nothing calls `openLeftSidebar`, so that flag is permanently false
  // and the cleanup never ran: the previous section's lane stayed visible — and
  // the content margin stayed narrowed — after navigating to, say, Assets.
  // Keyed off the ROUTE instead, which is what actually determines whether a lane
  // should be showing.
  const prevPathRef = useRef(currentPath);
  useEffect(() => {
    if (prevPathRef.current === currentPath) return;
    prevPathRef.current = currentPath;

    const inLaneSection = laneSectionPrefixes.some(({ prefix }) =>
      isPathWithinBoundary(currentPath, prefix)
    );
    if (!inLaneSection) {
      setActiveSecondaryMenu(null);
      setActiveParentSection(null);
      // Harmless if already closed; keeps the legacy panel from being left open
      // by anything that still opens it.
      closeLeftSidebar();
    }
  }, [
    currentPath,
    laneSectionPrefixes,
    closeLeftSidebar,
    setActiveParentSection,
    setActiveSecondaryMenu,
  ]);

  // Anchor the secondary stack so its vertical middle aligns with the middle of
  // the PRIMARY MENU as a whole (previously it centred on the active parent
  // icon, so the lane jumped up and down as you moved between sections).
  // Recompute on open, when the active section/route changes, on resize, and
  // after the compaction transition settles (label shrink can nudge rows).
  //
  // On short viewports the stack is taller than the lane, so `maxTop` pins it
  // near the top and the lane itself scrolls — see `MenuScroller`, which also
  // reveals the active item so it is never left off-screen below the fold.
  useLayoutEffect(() => {
    if (!laneOpen) return;

    const compute = () => {
      const lane = laneRef.current;
      const stack = stackRef.current;
      const nav = navRef.current;
      if (!lane || !stack || !nav) return;

      const laneRect = lane.getBoundingClientRect();
      const navRect = nav.getBoundingClientRect();
      const navCenterY = navRect.top - laneRect.top + navRect.height / 2;
      const stackHeight = stack.offsetHeight;
      const maxTop = Math.max(8, laneRect.height - stackHeight - 8);
      setStackTop(Math.min(Math.max(navCenterY - stackHeight / 2, 8), maxTop));
    };

    const raf = requestAnimationFrame(compute);
    const settleTimer = setTimeout(compute, 400);
    window.addEventListener('resize', compute);

    // The stack's own height now changes at runtime — collapsing a group removes
    // its rows — and that is not a route change, a section change, or a window
    // resize, so none of the other triggers above would fire and the stack would
    // stay centred for its old height until the next navigation. Observing the
    // stack itself covers group collapse and anything else that reflows it.
    const stackObserver =
      typeof ResizeObserver === 'undefined' ? null : new ResizeObserver(compute);
    if (stackRef.current) stackObserver?.observe(stackRef.current);

    return () => {
      cancelAnimationFrame(raf);
      clearTimeout(settleTimer);
      window.removeEventListener('resize', compute);
      stackObserver?.disconnect();
    };
  }, [laneOpen, laneSection, currentPath]);

  return (
    <aside
      data-onboarding="sidebar"
      className="fixed left-0 top-0 z-20 flex h-screen flex-col py-6"
      style={{ width: shellWidth, transition: LANE_TRANSITION }}
    >
      {/* Brand — favicon mark + wordmark, aligned under the primary rail. The
          rail is only ~70px wide (56px compacted), so the wordmark wraps to
          two lines rather than being clipped. */}
      <Link
        to="/"
        aria-label={t('APP.TITLE')}
        className="group mb-4 flex shrink-0 cursor-pointer flex-col items-center gap-1 px-1"
        style={{ width: planeWidth, transition: LANE_TRANSITION }}
      >
        <BrandMark
          className={clsx(
            'text-primary transition-all duration-300 group-hover:scale-110 group-hover:drop-shadow-[0_0_10px_var(--color-primary-glow)]',
            laneOpen ? 'h-6 w-6' : 'h-7 w-7'
          )}
        />
        <span
          className={clsx(
            'w-full break-words text-center font-semibold leading-tight text-text transition-all duration-300',
            laneOpen ? 'text-[0.55rem]' : 'text-[0.7rem]'
          )}
        >
          {t('APP.TITLE')}
        </span>
      </Link>

      {/* Lanes — primary rail | hairline rule | secondary lane */}
      <div className="flex min-h-0 flex-1 flex-row items-center">
        {/* Primary rail (compacts to icon-only when a lane is open) */}
        <MenuScroller
          as="nav"
          scrollRef={navRef}
          className="flex max-h-full shrink-0 flex-col items-center gap-1"
          style={{ width: planeWidth, transition: LANE_TRANSITION }}
        >
          {visibleNavItems.map((item) => {
            const hasInlineSub = hasLane(item.id);
            const sectionPath = item.sectionPath;
            // A section without a lane owns its sub-routes too. An exact match left the
            // rail with nothing highlighted on every detail page (an entity, an asset, a
            // review), so the reader lost where they were.
            const isActive = hasInlineSub
              ? sectionPath !== item.path
                ? isPathWithinBoundary(currentPath, sectionPath)
                : matchRoute({ to: item.path, fuzzy: true })
              : sectionPath === activeRailPath;
            const isParentActive = activeParentSection === item.id;
            const isHighlighted = !!(isActive || isParentActive);
            const subItems = hasInlineSub
              ? inlineSubItems[item.id].flatMap((group) => group.items)
              : [];

            const handleItemClick = (e: React.MouseEvent) => {
              if (hasInlineSub) {
                // Click-to-open lane. Re-clicking the active parent toggles it
                // closed (staying on the current page).
                e.preventDefault();
                if (activeSecondaryMenu === item.id) {
                  setActiveSecondaryMenu(null);
                } else {
                  setActiveSecondaryMenu(item.id);
                  setActiveParentSection(item.id);
                  // Enter the section if we're not already in it.
                  if (!isPathWithinBoundary(currentPath, sectionPath)) {
                    const firstVisible = subItems.find(
                      (si) => !si.permission || can(si.permission.action, si.permission.subject)
                    );
                    router.navigate({ to: firstVisible ? firstVisible.path : item.path });
                  }
                }
              } else {
                // Leaf item (Home, Assets, Review, …) — collapse any open lane
                // and dismiss the Settings/Platform Config panel.
                closeLeftSidebar();
                setActiveParentSection(null);
                setActiveLeftSidebarItem(null);
                setActiveSecondaryMenu(null);
              }
            };

            return (
              <div
                key={item.id}
                ref={(el) => {
                  itemRefs.current[item.id] = el;
                }}
                className="flex w-full justify-center"
              >
                {/* Nav icon + label — look preserved (glow when active, no box) */}
                <Link
                  to={item.path}
                  onClick={handleItemClick}
                  // Tour anchor: guided tours point at a section by its nav id.
                  data-onboarding={`nav-${item.id}`}
                  // Keyed off the ROUTE (`isActive`), not `isHighlighted`: the
                  // latter also covers `isParentActive`, which tracks which lane
                  // is open and can point at a section you are not on. This is
                  // also what lets `MenuScroller` find the current rail item and
                  // scroll it into view when the rail overflows.
                  aria-current={isActive ? 'page' : undefined}
                  className="group relative z-[2] flex w-full cursor-pointer flex-col items-center px-1 py-2 transition-all duration-300"
                  aria-label={t(item.labelKey)}
                >
                  {/* Icon container */}
                  <div
                    className="p-1.5 transition-all duration-300"
                    style={
                      isHighlighted
                        ? {
                            color: 'var(--color-primary)',
                            filter:
                              'drop-shadow(0 0 14px color-mix(in srgb, var(--color-primary) 80%, transparent))',
                          }
                        : undefined
                    }
                  >
                    <item.icon
                      className={clsx(
                        'w-[20px] h-[20px] transition-all duration-300',
                        isHighlighted
                          ? ''
                          : 'text-text-secondary group-hover:text-primary group-hover:drop-shadow-[0_0_8px_var(--color-primary)] group-hover:scale-110'
                      )}
                    />
                  </div>
                  <span
                    className={clsx(
                      'mt-0.5 w-full line-clamp-2 break-words text-center leading-tight transition-all duration-300',
                      laneOpen ? 'text-[0.5rem]' : 'text-[0.6rem]',
                      isHighlighted
                        ? 'opacity-100 font-medium'
                        : 'text-text-secondary opacity-70 group-hover:opacity-100'
                    )}
                    style={{
                      color: isHighlighted ? 'var(--color-primary)' : undefined,
                    }}
                  >
                    {t(item.labelKey)}
                  </span>
                </Link>
              </div>
            );
          })}
        </MenuScroller>

        {/* Hairline rule + collapse handle */}
        <LaneRule
          open={laneOpen}
          onCollapse={() => setActiveSecondaryMenu(null)}
          label={t('navigation:MENU.CLOSE')}
        />

        {/* Secondary lane — scrolls independently so tall sections (Settings,
            Platform) stay fully reachable on short viewports. */}
        <MenuScroller
          scrollRef={laneRef}
          className="relative shrink-0 self-stretch"
          style={{ width: laneOpen ? LANE_WIDTH : 0, transition: LANE_TRANSITION }}
        >
          {laneSection && (
            <SecondaryLane
              key={laneStorageKey ?? 'unscoped'}
              groups={laneGroups}
              activeRoute={currentPath}
              open={laneOpen}
              top={stackTop}
              stackRef={stackRef}
              sectionId={laneSection}
              storageKey={laneStorageKey}
              onSelect={() => {
                setActiveParentSection(laneSection);
                // A pick on a phone folds the lane back so the page gets the width.
                if (isNarrow) setActiveSecondaryMenu(null);
              }}
            />
          )}
        </MenuScroller>
      </div>

      {/* Dynamic LeftSidebar (Settings panel) */}
      {leftSidebarContent && (
        <LeftSidebar
          isOpen={isLeftSidebarOpen}
          onClose={closeLeftSidebar}
          title={leftSidebarContent.title}
          menuItems={leftSidebarContent.menuItems}
        />
      )}

      {/* Bottom Controls — kept aligned under the primary rail. The top margin keeps
          a gap after the last nav item: on a short screen the rail scrolls, and
          without it the last label (Settings) ran into the theme toggle. */}
      <div
        className="relative z-[2] mt-3 flex shrink-0 flex-col items-center gap-3"
        style={{ width: planeWidth, transition: LANE_TRANSITION }}
      >
        <div data-onboarding="theme-toggle">
          <ThemeToggle />
        </div>
        <Menu
          placement="top start"
          menuChildren={
            <>
              <MenuItem
                id="profile"
                textValue={t('NAVIGATION.PROFILE')}
                onAction={() => router.navigate({ to: '/me' })}
              >
                <UserCircleIcon className="w-4 h-4 mr-2" />
                {t('NAVIGATION.PROFILE')}
              </MenuItem>
              {/*
                No separate "Appearance" item: the appearance settings live in
                the profile page itself, so this menu offers one way in rather
                than two. (The old item navigated to /me with a `tab` search
                param that nothing read, so it landed on the profile view
                anyway.)
              */}
              <MenuItem
                id="color-mode"
                textValue={colorModeLabel}
                onAction={() => toggleColorMode()}
              >
                {colorMode === 'dark' ? (
                  <SunIcon className="w-4 h-4 mr-2" />
                ) : (
                  <MoonIcon className="w-4 h-4 mr-2" />
                )}
                {colorModeLabel}
              </MenuItem>
              {/*
                One of the ways back to the "Ask the assistant" box after hiding it (with ⌘K and
                the profile page). Its label says what it will do, like the colour-mode item.
              */}
              <MenuItem
                id="agent-dock"
                textValue={t(agentDock.shown ? 'chat:DOCK.HIDE_ACTION' : 'chat:DOCK.SHOW_ACTION')}
                onAction={agentDock.toggle}
              >
                <SparklesIcon className="w-4 h-4 mr-2" />
                {t(agentDock.shown ? 'chat:DOCK.HIDE_ACTION' : 'chat:DOCK.SHOW_ACTION')}
              </MenuItem>
              {/*
                The user guide sits with the other "help me use this" entries rather than
                on the rail: it is something you reach for occasionally, not a place you
                work in, and the rail is for places you work in.
              */}
              <MenuItem
                id="help-guide"
                textValue={t('onboarding:MENU.GUIDE_AND_SETUP')}
                onAction={() => router.navigate({ to: '/help' })}
              >
                <BookOpenIcon className="w-4 h-4 mr-2" />
                {t('onboarding:MENU.GUIDE_AND_SETUP')}
              </MenuItem>
              <MenuItem id="help-tours" textValue={t('onboarding:MENU.TOURS')} onAction={openTours}>
                <LifeBuoyIcon className="w-4 h-4 mr-2" />
                {t('onboarding:MENU.TOURS')}
              </MenuItem>
              <MenuItem id="logout" textValue={t('NAVIGATION.LOG_OUT')} onAction={onSignOutClick}>
                <ArrowRightOnRectangleIcon className="w-4 h-4 mr-2" />
                {t('NAVIGATION.LOG_OUT')}
              </MenuItem>
            </>
          }
        >
          <Button
            size="sm"
            variant="ghost"
            className="w-10 h-10 min-w-10 p-0 transition-all duration-300 rounded-full hover:bg-[var(--color-text)]/[0.08]"
            aria-label={t('ACCESSIBILITY.USER_MENU')}
            data-onboarding="user-menu"
          >
            <Avatar size="md" className="bg-primary/20 text-primary" aria-hidden="true">
              {profile?.avatarUrl ? <Avatar.Image src={profile.avatarUrl} alt="" /> : null}
              <Avatar.Fallback>
                {profile ? (
                  getInitials(profile.displayName, profile.email)
                ) : (
                  <UserCircleIcon className="w-6 h-6 text-text-secondary" />
                )}
              </Avatar.Fallback>
            </Avatar>
          </Button>
        </Menu>
      </div>

      {/* Settings Modal */}
      {createPortal(
        <SettingsModal
          isOpen={isSettingsModalOpen}
          onClose={() => setIsSettingsModalOpen(false)}
        />,
        document.body
      )}
    </aside>
  );
}
