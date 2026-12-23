/**
 * PlatformOverview — the platform-plane home (`/platform`).
 *
 * An aggregate landing for the platform operator: at-a-glance Users and Tenants
 * counts plus a navigable grid over every platform-plane surface (identity,
 * health & monitoring, audit, troubleshooting, environment). Unlike the former
 * PlatformConsoleShell it links ONLY to platform-native routes — no deep-links
 * into tenant `/settings/*` (global users live at `/platform/users`).
 *
 * The whole `/platform` subtree is gated by the parent layout's platform
 * authority guard; each target additionally enforces server-side.
 */

import { Link } from '@tanstack/react-router';
import {
  Activity,
  Building2,
  CircleDollarSign,
  Flag,
  Globe,
  ScrollText,
  Search,
  SlidersHorizontal,
  Settings2,
  Terminal,
  Users,
} from 'lucide-react';
import { surfaceClasses } from '@/config/surface';
import { useI18n } from '@/i18n';
import { useTenants } from '@/features/tenants/api/tenantHooks';
import { useGlobalUsers } from '@/features/users/api';

interface OverviewTile {
  key: string;
  to: string;
  icon: typeof Building2;
}

// Grouped platform surfaces. Every target is platform-native.
const TILE_GROUPS: Array<{ groupKey: string; tiles: OverviewTile[] }> = [
  {
    groupKey: 'IDENTITY',
    tiles: [
      { key: 'GLOBAL_USERS', to: '/platform/users', icon: Users },
      { key: 'TENANTS', to: '/platform/tenants', icon: Building2 },
      { key: 'TENANT_CONFIG', to: '/platform/tenant-config', icon: Settings2 },
      { key: 'RELEASE_FLAGS', to: '/platform/release-flags', icon: Flag },
      { key: 'DELEGATION', to: '/platform/delegation', icon: SlidersHorizontal },
    ],
  },
  {
    groupKey: 'HEALTH',
    tiles: [
      { key: 'OBSERVABILITY', to: '/platform/observability', icon: Activity },
      { key: 'ACTIVITY', to: '/platform/activity', icon: ScrollText },
      { key: 'COST', to: '/platform/cost', icon: CircleDollarSign },
      { key: 'CONSOLE', to: '/platform/console', icon: Terminal },
    ],
  },
  {
    groupKey: 'ENVIRONMENT',
    tiles: [
      { key: 'REGIONS', to: '/platform/regions', icon: Globe },
      { key: 'SEARCH_INDEXES', to: '/platform/search-indexes', icon: Search },
    ],
  },
];

export function PlatformOverview() {
  const { t } = useI18n(['settings', 'common']);
  const { data: tenants } = useTenants();
  // 60 is the global list's page cap (Cognito ListUsers); asking for 100 still
  // got 60, so the tile read "60+" for any install with more than 60 users and
  // never showed a real count below that boundary.
  const { data: usersPage } = useGlobalUsers({ pageSize: 60 });

  const tenantCount = tenants?.length;
  const userItems = usersPage?.data?.items?.length;
  // CursorPagination has no total; show "N+" when more pages exist.
  const userCount =
    userItems === undefined
      ? undefined
      : usersPage?.data?.pagination?.hasMore
        ? `${userItems}+`
        : userItems;

  return (
    <div className="space-y-6 p-6">
      <div data-onboarding="platform-overview">
        <h1 className="text-2xl font-bold text-text">{t('PLATFORM_OVERVIEW.TITLE')}</h1>
        <p className="text-text-secondary mt-1">{t('PLATFORM_OVERVIEW.SUBTITLE')}</p>
      </div>

      {/* Rollup counts */}
      <div className="grid grid-cols-1 gap-4 sm:grid-cols-2">
        <StatCard
          icon={Users}
          label={t('PLATFORM_OVERVIEW.STAT_USERS')}
          value={userCount}
          to="/platform/users"
        />
        <StatCard
          icon={Building2}
          label={t('PLATFORM_OVERVIEW.STAT_TENANTS')}
          value={tenantCount}
          to="/platform/tenants"
        />
      </div>

      {TILE_GROUPS.map((group) => (
        <section key={group.groupKey} className="space-y-3">
          <h2 className="text-xs font-semibold uppercase tracking-wider text-text-secondary">
            {t(`PLATFORM_OVERVIEW.GROUP_${group.groupKey}` as string)}
          </h2>
          <nav aria-label={t(`PLATFORM_OVERVIEW.GROUP_${group.groupKey}` as string)}>
            <ul className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
              {group.tiles.map((tile) => {
                const Icon = tile.icon;
                return (
                  <li key={tile.key}>
                    <Link
                      to={tile.to}
                      className={`${surfaceClasses('card', { hover: true })} flex items-start gap-3 p-4`}
                    >
                      <Icon className="w-5 h-5 text-primary" aria-hidden="true" />
                      <span>
                        <span className="block text-sm font-medium text-text">
                          {t(`PLATFORM_OVERVIEW.NAV_${tile.key}` as string)}
                        </span>
                        <span className="block text-xs text-text-secondary">
                          {t(`PLATFORM_OVERVIEW.NAV_${tile.key}_DESC` as string)}
                        </span>
                      </span>
                    </Link>
                  </li>
                );
              })}
            </ul>
          </nav>
        </section>
      ))}
    </div>
  );
}

interface StatCardProps {
  icon: typeof Building2;
  label: string;
  value: number | string | undefined;
  to: string;
}

function StatCard({ icon: Icon, label, value, to }: StatCardProps) {
  return (
    <Link
      to={to}
      className={`${surfaceClasses('card', { hover: true })} flex items-center gap-4 p-5`}
    >
      <div className="rounded-xl bg-primary/10 p-3">
        <Icon className="w-6 h-6 text-primary" aria-hidden="true" />
      </div>
      <div>
        <p className="text-sm text-text-secondary">{label}</p>
        <p className="text-2xl font-bold text-text tabular-nums">{value ?? '—'}</p>
      </div>
    </Link>
  );
}
