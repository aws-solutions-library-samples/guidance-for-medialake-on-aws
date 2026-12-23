/**
 * SettingsMenuContent — Grouped settings menu with categorised sections.
 *
 * Renders settings menu items organised into collapsible card-like sections
 * matching the prototype design: Access Control, Appearance, Search,
 * Integration, and Audit.
 */

import { memo, useMemo, useState, useEffect, useCallback } from 'react';
import { useNavigate, useRouterState } from '@tanstack/react-router';
import {
  Shield,
  Palette,
  Search,
  Plug,
  Activity,
  ClipboardCheck,
  LayoutDashboard,
  ChevronDown,
  ChevronsDownUp,
  ChevronsUpDown,
} from 'lucide-react';
import clsx from 'clsx';
import { useI18n } from '@/i18n';
import { MenuScroller } from '@/shared/components/layout/MenuScroller';

// Types

export interface SettingsMenuItem {
  id: string;
  label: string;
  icon: React.ComponentType<{ className?: string }>;
  path: string;
  description?: string;
  permission?: { action: string; subject: string };
}

interface MenuSubSection {
  titleKey: string;
  itemIds: string[];
}

interface MenuSection {
  titleKey: string;
  headerIcon: React.ComponentType<{ className?: string }>;
  /** Items rendered directly under the section header (top level). */
  itemIds: string[];
  /** Optional nested groups, rendered as level-2 "raised" surfaces. */
  subSections?: MenuSubSection[];
}

// Section definitions

const MENU_SECTIONS: MenuSection[] = [
  {
    titleKey: 'settings:SECTIONS.ACCESS_CONTROL',
    headerIcon: Shield,
    itemIds: ['users', 'teams'],
    subSections: [{ titleKey: 'settings:SUBSECTIONS.GOVERNANCE', itemIds: ['permissions'] }],
  },
  {
    titleKey: 'settings:SECTIONS.REVIEW',
    headerIcon: ClipboardCheck,
    itemIds: ['review-types', 'review-queues'],
  },
  {
    titleKey: 'settings:SECTIONS.APPEARANCE',
    headerIcon: Palette,
    itemIds: ['themes', 'branding'],
  },
  {
    titleKey: 'settings:SECTIONS.SEARCH',
    headerIcon: Search,
    itemIds: ['search-profiles'],
  },
  {
    titleKey: 'settings:SECTIONS.INTEGRATION',
    headerIcon: Plug,
    itemIds: ['connectors'],
  },
  {
    titleKey: 'settings:SECTIONS.ACTIVITY',
    headerIcon: Activity,
    itemIds: ['activity'],
  },
  {
    titleKey: 'settings:SECTIONS.PLATFORM',
    headerIcon: LayoutDashboard,
    // This list is an allowlist: a menu item whose id is missing here is silently
    // dropped from the panel, which is how the observability pages and the
    // OpenSearch/Neptune service console vanished from Platform Config while their
    // routes and permissions were fine. Keep it in step with both
    // `settingsMenuItems` and `platformConfigMenuItems` in LeftMenuSidebar.
    itemIds: [
      'platform-overview',
      'platform-observability',
      'platform-observability-inbox',
      'platform-activity',
      'platform-console',
      'tenants',
      // ENVIRONMENT — platform infrastructure moved out of tenant Settings.
      'regions',
      'search-indexes',
    ],
  },
];

/** localStorage key persisting which settings sections are collapsed. */
const COLLAPSE_STORAGE_KEY = 'medialake:settings-menu-collapsed';

// Component

interface SettingsMenuContentProps {
  menuItems: SettingsMenuItem[];
}

export const SettingsMenuContent = memo(function SettingsMenuContent({
  menuItems,
}: SettingsMenuContentProps) {
  const { t } = useI18n(['settings', 'common']);
  const navigate = useNavigate();
  const routerState = useRouterState();
  const currentPath = routerState.location.pathname;

  // Per-section collapsed state, persisted to localStorage so it survives reloads.
  const [collapsed, setCollapsed] = useState<Record<string, boolean>>(() => {
    try {
      const raw =
        typeof window !== 'undefined' ? window.localStorage.getItem(COLLAPSE_STORAGE_KEY) : null;
      return raw ? (JSON.parse(raw) as Record<string, boolean>) : {};
    } catch {
      return {};
    }
  });

  useEffect(() => {
    try {
      window.localStorage.setItem(COLLAPSE_STORAGE_KEY, JSON.stringify(collapsed));
    } catch {
      // Ignore persistence failures (e.g. private browsing).
    }
  }, [collapsed]);

  const toggleSection = useCallback((key: string) => {
    setCollapsed((prev) => ({ ...prev, [key]: !prev[key] }));
  }, []);

  // Build a lookup map of available items (permission-filtered upstream)
  const itemMap = useMemo(() => {
    const map = new Map<string, SettingsMenuItem>();
    menuItems.forEach((item) => map.set(item.id, item));
    return map;
  }, [menuItems]);

  const resolveItems = useMemo(
    () => (ids: string[]) =>
      ids
        .map((id) => itemMap.get(id))
        .filter((item): item is SettingsMenuItem => item !== undefined),
    [itemMap]
  );

  // Filter sections (and their sub-sections) to only those with available items
  const visibleSections = useMemo(() => {
    return MENU_SECTIONS.map((section) => ({
      ...section,
      items: resolveItems(section.itemIds),
      resolvedSubSections: (section.subSections ?? [])
        .map((sub) => ({ titleKey: sub.titleKey, items: resolveItems(sub.itemIds) }))
        .filter((sub) => sub.items.length > 0),
    })).filter((section) => section.items.length > 0 || section.resolvedSubSections.length > 0);
  }, [resolveItems]);

  // The section that contains the current route (top-level item or sub-section).
  const activeSectionKey = useMemo(() => {
    const matches = (path: string) => currentPath === path || currentPath.startsWith(path + '/');
    for (const section of visibleSections) {
      const inTop = section.items.some((i) => matches(i.path));
      const inSub = section.resolvedSubSections.some((s) => s.items.some((i) => matches(i.path)));
      if (inTop || inSub) return section.titleKey;
    }
    return null;
  }, [visibleSections, currentPath]);

  // Collapse-all / expand-all over the currently visible sections.
  const allExpanded = useMemo(
    () => visibleSections.every((s) => !collapsed[s.titleKey]),
    [visibleSections, collapsed]
  );

  const handleToggleAll = useCallback(() => {
    setCollapsed(() => {
      if (!allExpanded) return {}; // expand all
      const next: Record<string, boolean> = {};
      visibleSections.forEach((s) => {
        next[s.titleKey] = true;
      });
      return next;
    });
  }, [allExpanded, visibleSections]);

  // Shared item button — used at both the section and sub-section level so the
  // styling never diverges between depths.
  const renderItem = (item: SettingsMenuItem) => {
    const Icon = item.icon;
    const isActive = currentPath === item.path || currentPath.startsWith(item.path + '/');
    return (
      <button
        key={item.id}
        type="button"
        onClick={() => navigate({ to: item.path })}
        className={clsx(
          'group relative w-full flex items-center gap-3 px-3 py-2 rounded-xl cursor-pointer',
          'transition-[background-color,color,border-color] duration-200',
          'border',
          isActive
            ? 'bg-primary/15 text-primary border-primary/20 shadow-sm'
            : 'text-text-secondary hover:bg-primary/10 hover:text-text border-transparent'
        )}
        aria-current={isActive ? 'page' : undefined}
      >
        <Icon
          className={clsx(
            'w-4 h-4 flex-shrink-0 transition-colors',
            isActive ? 'text-primary' : 'group-hover:text-text'
          )}
        />
        <span className={clsx('text-sm whitespace-nowrap', isActive ? 'font-medium' : '')}>
          {t(item.label)}
        </span>
      </button>
    );
  };

  return (
    <MenuScroller className="flex-1 py-3 px-2">
      {/* Expand/collapse all */}
      <div className="flex items-center justify-end px-1 pb-2">
        <button
          type="button"
          onClick={handleToggleAll}
          className={clsx(
            'flex items-center gap-1 rounded-md px-1.5 py-0.5',
            'text-[11px] font-medium text-text-secondary/70',
            'transition-colors duration-200 hover:text-text hover:bg-primary/5',
            'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
          )}
        >
          {allExpanded ? (
            <ChevronsDownUp className="w-3 h-3" aria-hidden="true" />
          ) : (
            <ChevronsUpDown className="w-3 h-3" aria-hidden="true" />
          )}
          {allExpanded ? t('settings:MENU.COLLAPSE_ALL') : t('settings:MENU.EXPAND_ALL')}
        </button>
      </div>

      {visibleSections.map((section, index) => {
        const HeaderIcon = section.headerIcon;
        // The section containing the current route is always shown expanded, so
        // the active page is never hidden inside a collapsed group (derived from
        // the route — no state mutation needed).
        const isCollapsed = !!collapsed[section.titleKey] && section.titleKey !== activeSectionKey;
        const contentId = `settings-section-${section.titleKey.replace(/[^a-zA-Z0-9]/g, '-')}`;
        return (
          <div
            key={section.titleKey}
            className={clsx(
              'flex flex-col',
              // Subtle divider + spacing between sections (not before the first).
              index > 0 && 'mt-3 pt-3 border-t border-[var(--surface-border)]'
            )}
          >
            {/* Section header — toggles collapse. Small-caps label delineates the
                group; no per-section surface so it stays cohesive in the glass panel. */}
            <button
              type="button"
              onClick={() => toggleSection(section.titleKey)}
              aria-expanded={!isCollapsed}
              aria-controls={contentId}
              className={clsx(
                'group/header w-full flex items-center gap-2 px-3 py-1.5 rounded-lg cursor-pointer',
                'transition-colors duration-200 hover:bg-primary/5'
              )}
            >
              <HeaderIcon className="w-3.5 h-3.5 text-text-secondary flex-shrink-0" />
              <span className="text-[11px] font-bold tracking-wider text-text-secondary uppercase">
                {t(section.titleKey)}
              </span>
              <ChevronDown
                className={clsx(
                  'ml-auto w-3.5 h-3.5 text-text-secondary/70 transition-transform duration-200',
                  isCollapsed && '-rotate-90'
                )}
                aria-hidden="true"
              />
            </button>

            {/* Collapsible content */}
            {!isCollapsed && (
              <div id={contentId} className="mt-1.5">
                {/* Top-level items */}
                {section.items.length > 0 && (
                  <div className="space-y-0.5">{section.items.map(renderItem)}</div>
                )}

                {/* Sub-sections (level 2) — kept inside the section, no separate
                    surface; a hairline divider + quiet subheader signals the group. */}
                {section.resolvedSubSections.map((sub) => (
                  <div
                    key={sub.titleKey}
                    className="mt-1.5 pt-2 border-t border-[var(--surface-border)]"
                  >
                    <span className="block px-3 mb-1 text-[11px] font-semibold text-text-secondary/70">
                      {t(sub.titleKey)}
                    </span>
                    <div className="space-y-0.5">{sub.items.map(renderItem)}</div>
                  </div>
                ))}
              </div>
            )}
          </div>
        );
      })}
    </MenuScroller>
  );
});
