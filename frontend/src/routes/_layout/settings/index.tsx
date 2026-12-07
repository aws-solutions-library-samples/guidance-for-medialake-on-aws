/**
 * `/settings` — the tenant Settings overview landing.
 *
 * Gives the Settings rail a real destination (the tenant admin's home) instead
 * of dumping onto an arbitrary sub-page: the active tenant's summary
 * (identity / limits / feature flags, read-only) plus quick-links into the main
 * tenant-admin surfaces. Per-resource authorization stays on each sub-page.
 */

import { createFileRoute, Link } from '@tanstack/react-router';
import { motion } from 'framer-motion';
import {
  Bot,
  KeyRound,
  Webhook,
  Link as LinkIcon,
  Palette,
  ScrollText,
  ShieldCheck,
  Users,
  UsersRound,
} from 'lucide-react';
import { useI18n } from '@/i18n';
import { surfaceClasses } from '@/config/surface';
import { TenantOverview } from '@/features/config/components/TenantOverview';
import { useTenant } from '@/features/tenants/api/tenantHooks';
import { useTenantContext } from '@/features/tenants/hooks/useTenantContext';
import { usePermission, type Action, type Subject } from '@/authorization';

export const Route = createFileRoute('/_layout/settings/')({
  component: SettingsOverviewPage,
});

interface QuickLink {
  to: string;
  label: string;
  icon: typeof Users;
  /** Mirrors the destination route's gate, as LeftMenuSidebar does for the lane. */
  permission?: { action: Action; subject: Subject };
}

// Permissions match each destination's own RequirePermission, so a card is never
// offered to someone the target page will deny. Appearance has no gate (every
// user may set their own theme), so it is always shown.
const QUICK_LINKS: QuickLink[] = [
  {
    to: '/settings/users',
    label: 'settings:USERS.TITLE',
    icon: Users,
    permission: { action: 'list', subject: 'User' },
  },
  {
    to: '/settings/teams',
    label: 'settings:TEAMS.TITLE',
    icon: UsersRound,
    permission: { action: 'read', subject: 'Team' },
  },
  {
    to: '/settings/permissions',
    label: 'settings:PERMISSIONS.TITLE',
    icon: ShieldCheck,
    permission: { action: 'read', subject: 'Permission' },
  },
  {
    to: '/settings/connectors',
    label: 'settings:CONNECTORS.TITLE',
    icon: LinkIcon,
    permission: { action: 'list', subject: 'Connector' },
  },
  { to: '/settings/appearance', label: 'settings:APPEARANCE.TITLE', icon: Palette },
  {
    to: '/settings/api',
    label: 'settings:API.TITLE',
    icon: KeyRound,
    permission: { action: 'read', subject: 'ApiKey' },
  },
  { to: '/settings/ai-assistants', label: 'settings:AI_ASSISTANTS.TITLE', icon: Bot },
  {
    to: '/settings/webhooks',
    label: 'settings:WEBHOOKS.TITLE',
    icon: Webhook,
    permission: { action: 'list', subject: 'Webhook' },
  },
  {
    to: '/settings/activity',
    label: 'settings:ACTIVITY.TITLE',
    icon: ScrollText,
    permission: { action: 'view_audit', subject: 'AuditLog' },
  },
];

function SettingsOverviewPage() {
  const { t } = useI18n('settings');
  const { currentTenantId } = useTenantContext();
  const { can } = usePermission();
  // Same affordance-mirror rule the nav lane uses: never offer a card that lands
  // on an access-denied page.
  const visibleLinks = QUICK_LINKS.filter(
    (q) => !q.permission || can(q.permission.action, q.permission.subject)
  );
  const { data: tenant, isLoading } = useTenant(currentTenantId ?? 'default');

  return (
    <motion.div
      initial={{ opacity: 0, y: 20 }}
      animate={{ opacity: 1, y: 0 }}
      transition={{ duration: 0.3 }}
      className="space-y-6"
    >
      <div>
        <h1 className="text-2xl font-bold text-text">{t('TITLE')}</h1>
        <p className="text-text-secondary mt-1">{t('SETTINGS_OVERVIEW.SUBTITLE')}</p>
      </div>

      <TenantOverview tenant={tenant} isLoading={isLoading} />

      <nav aria-label={t('TITLE')} data-onboarding="settings-quick-links">
        <ul className="grid grid-cols-1 gap-4 sm:grid-cols-2 lg:grid-cols-3">
          {visibleLinks.map((q) => {
            const Icon = q.icon;
            return (
              <li key={q.to}>
                <Link
                  to={q.to}
                  className={`${surfaceClasses('card', { hover: true })} flex items-center gap-3 p-4`}
                >
                  <Icon className="w-5 h-5 text-primary" aria-hidden="true" />
                  <span className="text-sm font-medium text-text">{t(q.label)}</span>
                </Link>
              </li>
            );
          })}
        </ul>
      </nav>
    </motion.div>
  );
}
