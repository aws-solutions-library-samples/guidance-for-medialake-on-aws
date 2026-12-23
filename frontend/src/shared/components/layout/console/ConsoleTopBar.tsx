import {
  CloudUpload as CloudArrowUpIcon,
  MessageSquare as ChatBubbleLeftRightIcon,
  Archive as ArchiveBoxIcon,
  Search as SearchIcon,
  X as CloseIcon,
} from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { useLocation, useNavigate, useSearch } from '@tanstack/react-router';
import { SearchInput } from '@/shared/components/ui/SearchInput';
import { SearchProfileSelector } from '@/features/search/components/SearchProfileSelector';
import { useSearchCapabilities, useSelectableSearchProfiles } from '@/features/search/api';
import { ScopePill, isSearchScope, previewScope, resolveScope } from '@/features/search/lens';
import { useSearchActions, useSelectedProfileId, useSelectedScope } from '@/features/search/store';
import {
  nextSearchAddress,
  withTransition,
  type SearchUrlState,
} from '@/features/search/url-state';
import { useCommittedSearchKey } from '@/features/search/hooks/useCommittedSearchKey';
import { Button, Tooltip } from '@/shared/components/ui/primitives';
import { TopBarProps } from '@/types';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { NotificationBell } from '@/features/notifications/components/NotificationBell';
import { useUnreadCount } from '@/features/chat/store';
import { useCanUseAssistant } from '@/features/chat/hooks/useCanUseAssistant';
import { TenantSwitcher } from '@/features/config/components/TenantSwitcher';
import { useTenantBranding } from '@/features/config/hooks/useTenantBranding';
import { PermissionGate } from '@/authorization';

const iconButtonClasses = 'min-w-10 w-10 h-10';

export function ConsoleTopBar({
  onUploadClick,
  onChatClick,
  onBinClick,
  binCount = 0,
  activeJobCount = 0,
}: Omit<TopBarProps, 'onNotificationClick'>) {
  const { t } = useI18n(['common', 'assets']);
  const navigate = useNavigate();
  const onSearchRoute = useLocation().pathname === '/search';
  // The picker is shown on EVERY page, not only after a search: a reader who has more than
  // one profile should be able to choose before typing, exactly as they can after. The list
  // is cheap (one request, five-minute staleTime) and the picker renders nothing at all
  // when it holds fewer than two profiles, so a single-profile tenant pays one request and
  // sees no control.
  const profiles = useSelectableSearchProfiles();
  // Off the search route there is no query to re-run, so a choice is REMEMBERED in the store
  // (persisted — the store already keeps a chosen profile across reloads) and carried into
  // the next search by the bar. On the search route the address is the truth and the store
  // mirrors it, so the two never disagree about what is selected.
  const storedProfileId = useSelectedProfileId();
  const storedScope = useSelectedScope();
  const { setProfileId, setScope } = useSearchActions();
  const committedKey = useCommittedSearchKey();
  const searchParams = useSearch({ strict: false }) as {
    profileId?: string;
    scope?: string;
    q?: string;
  };
  // The profile a search typed into the bar should run under.
  const effectiveProfileId: string | undefined =
    (onSearchRoute ? searchParams.profileId : storedProfileId) ?? undefined;
  // The scope pill needs the profile's entity contract: whether an entity rail exists and
  // whether the reader may choose. Fetched on EVERY page, for the profile a search would
  // actually run under — the address's on the search route, the remembered one elsewhere —
  // so the pill beside the bar describes the search that pressing Enter will run. It was
  // gated on the search route, which made the pill vanish everywhere else while the profile
  // picker beside it stayed: the bar advertised one of its two decisions and hid the other.
  // Same query key as the results page, so on the search route it is one request.
  //
  // `hasEntityTokens` is false here on purpose — the pill shows the CHOSEN scope and
  // previews the typed text separately; the `#` rule is applied to the committed query by
  // the results page, which has the compiled tokens.
  const capabilities = useSearchCapabilities({ profileId: effectiveProfileId });
  // The chosen scope: the address on the search route, the remembered one elsewhere.
  const chosenScope = onSearchRoute
    ? isSearchScope(searchParams.scope)
      ? searchParams.scope
      : undefined
    : (storedScope ?? undefined);
  const resolvedScope = resolveScope({
    urlScope: chosenScope,
    capabilities: capabilities.data,
    hasEntityTokens: false,
  });
  // Unread AI-Assistant conversations (turns that completed while the user
  // wasn't looking at them) — drives the badge on the chat button.
  const unreadChatCount = useUnreadCount();
  const canUseAssistant = useCanUseAssistant();
  // Re-theme the console to the active tenant's branding.
  // Runs app-wide (TopBar is on every authenticated page), independent of
  // whether the switcher chip renders (single-tenant users have branding too).
  useTenantBranding();

  // Phones: the full search bar and the action icons cannot share one row (at 390 px the
  // icons were pushed off-screen, leaving the Bin/Activity and the bell unreachable). Below
  // `sm` the bar collapses to a search button that expands it across the row; the icons
  // hide while it is open and come back on close or after a search.
  const [mobileSearchOpen, setMobileSearchOpen] = useState(false);
  const searchRowRef = useRef<HTMLDivElement>(null);
  // Opening moves focus into the search field (the button that opened it is now hidden),
  // and Escape closes it wherever focus is.
  useEffect(() => {
    if (!mobileSearchOpen) return;
    searchRowRef.current?.querySelector<HTMLInputElement>('input')?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape') setMobileSearchOpen(false);
    };
    window.addEventListener('keydown', onKey);
    return () => window.removeEventListener('keydown', onKey);
  }, [mobileSearchOpen]);

  return (
    <>
      {/* Top Bar */}
      <header
        className={clsx(
          'fixed top-[9px] left-[70px] right-0 h-[70px] z-[15] flex items-start justify-between gap-2 px-3 sm:px-8 pointer-events-none',
          // The open phone search must sit above the left rail (z-20), and the header's
          // own stacking context caps its children, so the header itself is lifted.
          mobileSearchOpen && 'max-sm:z-[21]'
        )}
        data-testid="topbar"
      >
        {/* Tenant Switcher */}
        <div
          className={clsx(
            'flex items-center pointer-events-auto pt-1',
            mobileSearchOpen && 'hidden sm:flex'
          )}
        >
          <TenantSwitcher />
        </div>

        {/* Search Container
            The profile picker sits immediately to the RIGHT of the input, inside the same
            centred block. It used to lead the results header, a screen's height below the
            box whose behaviour it changes — so the control that decides HOW a query is
            answered was nowhere near the control that asks it. Rendered only on the search
            route: elsewhere there is no query for it to re-run, and a picker that silently
            stores a preference is a different feature. */}
        <div
          className={clsx(
            'flex-1 min-w-0 items-start justify-center gap-2 max-w-[860px] mx-auto',
            mobileSearchOpen
              ? // On phones the open search takes the whole width, over the left rail too,
                // on an opaque strip so the rail's logo does not show through.
                'flex max-sm:fixed max-sm:inset-x-0 max-sm:top-0 max-sm:z-[16] max-sm:px-2 max-sm:pt-[9px] max-sm:pb-3 max-sm:bg-background max-sm:shadow-lg'
              : 'hidden sm:flex'
          )}
          data-testid="topbar-search"
          ref={searchRowRef}
        >
          <div
            className="relative w-full max-w-[640px] pointer-events-auto"
            data-onboarding="search"
          >
            {/* The semantic flag travels in the URL alongside `q` so a shared or
                reloaded search link reproduces the same retrieval, not a quietly
                keyword-only version of it.

                `f` carries facet values compiled from inline `@` tokens, so a
                token-built filter is in the address like any other — shareable, undoable with
                browser back, and visible as a chip. Navigating from this bar REPLACES the
                previous search's facets, which is what typing a new query in the global bar
                has always meant; the facet panel is where an existing search is narrowed. */}
            <SearchInput
              committedQuery={onSearchRoute ? (searchParams.q ?? '') : undefined}
              committedKey={committedKey}
              leading={
                resolvedScope.entitiesAvailable
                  ? ({ query }) => (
                      <ScopePill
                        scope={resolvedScope.scope}
                        preview={previewScope(
                          query,
                          resolvedScope.scope,
                          resolvedScope.source === 'url'
                        )}
                        selectable={resolvedScope.selectable}
                        onChange={(scope) => {
                          if (onSearchRoute) {
                            // EXPLICIT, `all` included: a choice in the pill is written as
                            // `scope=<value>`, so it is distinguishable from a derived scope and
                            // survives an edit of the query, while a fresh search drops it.
                            void navigate({
                              to: '/search',
                              search: (prev: Record<string, unknown>) => ({ ...prev, scope }),
                            });
                          } else {
                            // No query to re-run: remembered for the NEXT search only.
                            setScope(scope);
                          }
                        }}
                      />
                    )
                  : undefined
              }
              onSearch={({ query, semantic, facetValues, origin }) => {
                setMobileSearchOpen(false);
                const next = nextSearchAddress(
                  onSearchRoute ? (searchParams as Partial<SearchUrlState>) : {},
                  { query, semantic, facetValues },
                  origin
                );
                // The chosen profile SURVIVES a new query. Dropping it sent every search from
                // this bar back to the tenant default, so a reader who picked a profile and
                // then typed anything silently lost it.
                if (effectiveProfileId) next.profileId = effectiveProfileId;
                // A scope chosen in the pill on ANOTHER page was chosen for this search. It is
                // consumed here, once: it does not stick to every search after it.
                if (!onSearchRoute && storedScope) {
                  next.scope = storedScope;
                  setScope(null);
                }
                void navigate({ to: '/search', search: next, state: withTransition(origin) });
              }}
            />
          </div>
          <div className="pointer-events-auto pt-1.5">
            <SearchProfileSelector
              profiles={profiles.data}
              selectedProfileId={onSearchRoute ? (searchParams.profileId ?? null) : storedProfileId}
              onChange={(profileId) => {
                if (onSearchRoute) {
                  // A different profile starts clean: facet ids, sorts, scope availability and
                  // the semantic policy are all the OLD profile's. Only the query text carries.
                  void navigate({
                    to: '/search',
                    search: nextSearchAddress(
                      searchParams as Partial<SearchUrlState>,
                      { profileId },
                      'profile-change'
                    ),
                    state: withTransition('profile-change'),
                  });
                } else {
                  setProfileId(profileId);
                }
              }}
            />
          </div>
          {mobileSearchOpen && (
            <Button
              onPress={() => setMobileSearchOpen(false)}
              variant="ghost"
              size="sm"
              className={clsx(iconButtonClasses, 'sm:hidden pointer-events-auto shrink-0')}
              aria-label={t('ACTIONS.CLOSE')}
              data-testid="topbar-search-close"
            >
              <CloseIcon className="w-5 h-5 text-text-secondary" />
            </Button>
          )}
        </div>

        {/* Top Bar Icons */}
        <div
          className={clsx(
            'flex shrink-0 gap-1 sm:gap-3 pointer-events-auto',
            mobileSearchOpen && 'hidden sm:flex'
          )}
          data-testid="topbar-actions"
        >
          {/* Phones only: opens the search bar across the row. */}
          <Button
            onPress={() => setMobileSearchOpen(true)}
            variant="ghost"
            size="sm"
            className={clsx(iconButtonClasses, 'sm:hidden')}
            aria-label={t('ACTIONS.SEARCH')}
            aria-expanded={false}
            data-testid="topbar-search-open"
          >
            <SearchIcon className="w-5 h-5 text-text-secondary" />
          </Button>

          {/* Upload Button */}
          <PermissionGate action="create" subject="Asset">
            <Tooltip content={t('TOOLTIPS.UPLOAD_FILES')} placement="bottom">
              <Button
                onPress={onUploadClick}
                variant="ghost"
                size="sm"
                className={iconButtonClasses}
                aria-label={t('TOOLTIPS.UPLOAD_FILES')}
                data-onboarding="upload"
              >
                <CloudArrowUpIcon
                  className={clsx(
                    'w-5 h-5 transition-all duration-300',
                    'text-text-secondary hover:text-primary'
                  )}
                />
              </Button>
            </Tooltip>
          </PermissionGate>

          {/* Chat Button — only for a user who may use the assistant. */}
          {canUseAssistant && (
            <Tooltip content={t('TOOLTIPS.AI_ASSISTANT')} placement="bottom">
              <Button
                onPress={onChatClick}
                variant="ghost"
                size="sm"
                className={clsx(iconButtonClasses, 'relative')}
                aria-label={
                  unreadChatCount > 0
                    ? `${t('TOOLTIPS.AI_ASSISTANT')} - ${t('COUNTS.ITEMS', { count: unreadChatCount })}`
                    : t('TOOLTIPS.AI_ASSISTANT')
                }
                data-onboarding="assistant"
              >
                {unreadChatCount > 0 && (
                  <span
                    className={clsx(
                      'absolute -top-1 -right-1 min-w-[18px] h-[18px] px-1 flex items-center justify-center',
                      'bg-gradient-to-r from-secondary to-primary rounded-full',
                      'text-[10px] font-bold text-text-on-primary',
                      'border-2 animate-pulse-badge',
                      'border-background'
                    )}
                  >
                    {unreadChatCount > 99 ? '99+' : unreadChatCount}
                  </span>
                )}
                <ChatBubbleLeftRightIcon
                  className={clsx(
                    'w-5 h-5 transition-all duration-300',
                    unreadChatCount > 0
                      ? 'text-secondary'
                      : 'text-text-secondary hover:text-secondary'
                  )}
                />
              </Button>
            </Tooltip>
          )}

          {/* Asset Bin Button */}
          <Tooltip
            content={
              (binCount > 0 ? `${t('assets:BIN.TITLE')} (${binCount})` : t('assets:BIN.TITLE')) +
              (activeJobCount > 0
                ? ` · ${t('assets:ACTIVITY.RUNNING', { count: activeJobCount })}`
                : '')
            }
            placement="bottom"
          >
            <Button
              onPress={onBinClick}
              variant="ghost"
              size="sm"
              className={clsx(iconButtonClasses, 'relative')}
              aria-label={`${t('assets:BIN.TITLE')}${binCount > 0 ? ` - ${binCount} ${t('COUNTS.ITEMS', { count: binCount })}` : ''}${activeJobCount > 0 ? ` - ${t('assets:ACTIVITY.RUNNING', { count: activeJobCount })}` : ''}`}
              data-testid="topbar-bin"
            >
              {/* Jobs still running (Activity): a small spinner-dot at the bottom-right,
                  apart from the item count at the top-right. */}
              {activeJobCount > 0 && (
                <span
                  className="absolute -bottom-0.5 -right-0.5 w-2.5 h-2.5 rounded-full bg-primary border-2 border-background animate-pulse"
                  aria-hidden="true"
                  data-testid="topbar-bin-activity-dot"
                />
              )}
              {binCount > 0 && (
                <span
                  className={clsx(
                    'absolute -top-1 -right-1 min-w-[18px] h-[18px] px-1 flex items-center justify-center',
                    'bg-gradient-to-r from-secondary to-primary rounded-full',
                    'text-[10px] font-bold text-text-on-primary',
                    'border-2 animate-pulse-badge',
                    // Background-colored ring reads as a cutout on any theme.
                    'border-background'
                  )}
                >
                  {binCount > 99 ? '99+' : binCount}
                </span>
              )}
              <ArchiveBoxIcon
                className={clsx(
                  'w-5 h-5 transition-all duration-300',
                  binCount > 0 ? 'text-secondary' : 'text-text-secondary hover:text-secondary'
                )}
              />
            </Button>
          </Tooltip>

          {/* Notifications Button - Using NotificationBell component */}
          <Tooltip content={t('TOOLTIPS.NOTIFICATIONS')} placement="bottom">
            <div>
              <NotificationBell />
            </div>
          </Tooltip>
        </div>
      </header>
    </>
  );
}
