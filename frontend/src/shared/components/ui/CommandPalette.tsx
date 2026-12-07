/**
 * CommandPalette — "what can I do, and can I do it right now?"
 *
 * The shell here was already right: modal, arrow keys, `listbox`/`option` ARIA, keyboard hints.
 * Two things about it were not, and both were defects rather than omissions:
 *
 * 1. **It listed destinations the user cannot use.** CASL rules exist in `@/authorization` and
 *    this component never consulted them, so a viewer was shown Settings and got bounced by the
 *    route's own guard. Entries now declare the `(action, subject)` pair their route requires
 *    and are filtered against the live ability.
 * 2. **It had no actions and nothing before typing.** Eight hardcoded nav links, a `category`
 *    field nothing read, and a blank list until you typed — which is the moment a palette is
 *    most useful. Content now comes from `@/features/layout/command-palette/entries`: recents
 *    first, then actions, then navigation, each a labelled group.
 *
 * The keyboard model is `useListboxNavigation`, shared with the search bar's suggestion popup.
 * It was extracted FROM this component and then, for a while, not used by it — which left two
 * hand-rolled models again, the exact thing the extraction was meant to prevent. The palette
 * passes `initialActive: 'first'` because every row here is a destination and there is no raw
 * input to submit; the search bar leaves it at `'none'` for the opposite reason.
 *
 * `>` scopes to actions only, the convention VS Code established, so the same box narrows
 * without a separate mode.
 */

import { useEffect, useRef, useState, useCallback, useMemo } from 'react';
import { motion, AnimatePresence } from 'framer-motion';
import { useNavigate } from '@tanstack/react-router';
import { Kbd } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { usePermission } from '@/authorization';
import { useSearchHistory } from '@/features/me/api/searchStateHooks';
import { useAgentDockToggle } from '@/features/chat/dock/useAgentDockToggle';
import { useListboxNavigation } from '@/hooks/useListboxNavigation';
import {
  GROUP_LABEL,
  agentDockEntry,
  buildPaletteEntries,
  flattenEntries,
  type PaletteEntry,
} from '@/features/layout/command-palette/entries';
import {
  Search as MagnifyingGlassIcon,
  X as XMarkIcon,
  Home as HomeIcon,
  Image as PhotoIcon,
  Layers as RectangleStackIcon,
  Box as CubeIcon,
  FileCheck as DocumentCheckIcon,
  Settings as CogIcon,
  RefreshCw as ArrowPathRoundedSquareIcon,
  CircleUser as UserCircleIcon,
  ChevronRight as ChevronRightIcon,
  Plus as PlusIcon,
  Clock as ClockIcon,
  BookOpen as BookOpenIcon,
  Sparkles as SparklesIcon,
} from 'lucide-react';
import { clsx } from 'clsx';

/** Icon names live in the entry data (which stays React-free); resolved to components here. */
const ICONS: Record<PaletteEntry['icon'], React.ComponentType<{ className?: string }>> = {
  home: HomeIcon,
  assets: PhotoIcon,
  collections: RectangleStackIcon,
  metadata: CubeIcon,
  review: DocumentCheckIcon,
  workflows: ArrowPathRoundedSquareIcon,
  settings: CogIcon,
  profile: UserCircleIcon,
  search: MagnifyingGlassIcon,
  plus: PlusIcon,
  clock: ClockIcon,
  help: BookOpenIcon,
  // The same mark as the assistant box itself.
  assistant: SparklesIcon,
};

interface CommandPaletteProps {
  isOpen: boolean;
  onClose: () => void;
}

export function CommandPalette({ isOpen, onClose }: CommandPaletteProps) {
  const [searchQuery, setSearchQuery] = useState('');
  const navigate = useNavigate();
  const inputRef = useRef<HTMLInputElement>(null);
  const { t } = useI18n(['common', 'navigation', 'chat']);
  const agentDock = useAgentDockToggle();
  const { can } = usePermission();

  // Recents are only shown in the empty state, and only fetched while the palette is open —
  // this component mounts once in the app layout and would otherwise pull history on every
  // page load for a user who never opens it. The 30s staleTime shares one fetch with the
  // search bar's popup.
  const history = useSearchHistory(5, { enabled: isOpen });

  const sections = useMemo(
    () =>
      buildPaletteEntries({
        query: searchQuery,
        recents: history.data?.map((h) => ({ historyId: h.historyId, query: h.query })),
        can,
        translate: t,
        commands: [agentDockEntry(agentDock.shown)],
      }),
    [searchQuery, history.data, can, t, agentDock.shown]
  );
  const entries = useMemo(() => flattenEntries(sections), [sections]);

  const go = useCallback(
    (entry: PaletteEntry) => {
      if (entry.command === 'toggle-agent-dock') agentDock.toggle();
      else if (entry.to) void navigate({ to: entry.to, search: entry.search });
      onClose();
      setSearchQuery('');
    },
    [agentDock, navigate, onClose]
  );

  const {
    activeIndex,
    setActiveIndex,
    onKeyDown: onListboxKeyDown,
    listRef,
  } = useListboxNavigation({
    count: entries.length,
    resetKey: searchQuery,
    // Every row is a destination and there is no raw input to submit, so Enter with nothing
    // selected would do nothing. The search bar is the opposite case and leaves this at 'none'.
    initialActive: 'first',
    onCommit: (index) => {
      const entry = entries[index];
      if (entry) go(entry);
    },
    onDismiss: onClose,
  });

  // Focus input when modal opens
  useEffect(() => {
    if (isOpen && inputRef.current) {
      inputRef.current.focus();
    }
  }, [isOpen]);

  const handleBackdropClick = (e: React.MouseEvent) => {
    if (e.target === e.currentTarget) {
      onClose();
    }
  };

  return (
    <AnimatePresence>
      {isOpen && (
        <motion.div
          initial={{ opacity: 0 }}
          animate={{ opacity: 1 }}
          exit={{ opacity: 0 }}
          transition={{ duration: 0.2 }}
          className="fixed inset-0 z-[9999] bg-overlay-backdrop overlay-blur flex items-start justify-center pt-[15vh] px-4"
          onClick={handleBackdropClick}
          role="dialog"
          aria-modal="true"
          aria-labelledby="command-palette-title"
        >
          <motion.div
            initial={{ opacity: 0, scale: 0.95, y: -20 }}
            animate={{ opacity: 1, scale: 1, y: 0 }}
            exit={{ opacity: 0, scale: 0.95, y: -20 }}
            transition={{ duration: 0.2, ease: 'easeOut' }}
            className={clsx(
              'w-full max-w-2xl rounded-2xl surface-elevated-backdrop surface-noise border shadow-2xl overflow-hidden',
              'bg-[var(--surface-bg)] border-[var(--surface-border)]'
            )}
            onClick={(e) => e.stopPropagation()}
          >
            {/* Search Input Section */}
            <div className="relative p-4 border-b border-border">
              <div className="flex items-center gap-3">
                <MagnifyingGlassIcon className="w-5 h-5 flex-shrink-0 text-text-secondary" />
                <input
                  ref={inputRef}
                  type="text"
                  role="combobox"
                  aria-expanded={entries.length > 0}
                  aria-controls="command-palette-listbox"
                  aria-autocomplete="list"
                  aria-activedescendant={
                    activeIndex >= 0 ? `command-palette-o-${activeIndex}` : undefined
                  }
                  value={searchQuery}
                  onChange={(e) => setSearchQuery(e.target.value)}
                  onKeyDown={onListboxKeyDown}
                  placeholder={t('PLACEHOLDERS.SEARCH_OR_JUMP')}
                  className="flex-1 bg-transparent border-none outline-none text-base text-text placeholder-text-secondary"
                  aria-label={t('ACCESSIBILITY.SEARCH_COMMAND_PALETTE')}
                  id="command-palette-title"
                />
                <button
                  onClick={onClose}
                  className={clsx(
                    'p-1.5 rounded-lg transition-colors duration-200',
                    'hover:bg-surface',
                    'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-offset-2'
                  )}
                  aria-label={t('ACCESSIBILITY.CLOSE_COMMAND_PALETTE')}
                >
                  <XMarkIcon className="w-5 h-5 text-text-secondary" />
                </button>
              </div>
            </div>

            {/* Entries: recents, actions, navigation — each a labelled group, so a mixed
                list stays scannable. Group offsets are precomputed rather than counted with a
                mutable variable: React Compiler rejects reassignment after render, and a render
                that mutates as it walks could assign different indices to the same rows on a
                re-render, pointing `aria-activedescendant` at the wrong option. */}
            <div
              ref={listRef as React.RefObject<HTMLDivElement>}
              id="command-palette-listbox"
              className="max-h-[400px] overflow-y-auto p-2"
              role="listbox"
              aria-label={t('ACCESSIBILITY.QUICK_NAVIGATION_LINKS')}
            >
              {entries.length > 0 ? (
                sections.map((section, sectionIndex) => {
                  const offset = sections
                    .slice(0, sectionIndex)
                    .reduce((n, prior) => n + prior.entries.length, 0);
                  return (
                    <div
                      key={section.group}
                      role="group"
                      aria-labelledby={`command-palette-h-${section.group}`}
                      data-testid={`command-palette-group-${section.group}`}
                    >
                      <div
                        id={`command-palette-h-${section.group}`}
                        className="px-3 pb-1 pt-2 text-[10px] font-semibold uppercase tracking-wide text-text-secondary"
                      >
                        {t(GROUP_LABEL[section.group])}
                      </div>
                      {section.entries.map((entry, entryIndex) => {
                        const index = offset + entryIndex;
                        const Icon = ICONS[entry.icon];
                        const isSelected = index === activeIndex;
                        return (
                          <button
                            key={entry.id}
                            type="button"
                            id={`command-palette-o-${index}`}
                            data-index={index}
                            data-testid={`command-palette-entry-${entry.id}`}
                            onClick={() => go(entry)}
                            onMouseEnter={() => setActiveIndex(index)}
                            className={clsx(
                              'w-full flex items-center gap-3 px-4 py-3 rounded-xl transition-all duration-200',
                              'group cursor-pointer',
                              'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary focus-visible:ring-offset-2',
                              isSelected
                                ? 'bg-primary/20 border-primary/30'
                                : 'hover:bg-[var(--surface-bg-hover)]'
                            )}
                            role="option"
                            aria-selected={isSelected}
                          >
                            <div
                              className={clsx(
                                'flex items-center justify-center w-9 h-9 rounded-lg transition-all duration-200 border',
                                isSelected
                                  ? 'bg-primary/20 border-primary/30'
                                  : 'bg-[var(--surface-bg)] border-[var(--surface-border)]'
                              )}
                            >
                              <Icon
                                className={clsx(
                                  'w-5 h-5 transition-colors duration-200',
                                  isSelected ? 'text-primary' : 'text-text-secondary'
                                )}
                              />
                            </div>

                            <div className="flex-1 text-left min-w-0">
                              <div className="font-medium text-sm text-text truncate">
                                {/* A recent query is the user's own words, so it must not go
                                    through `t()` — a query that happened to look like a key
                                    would render as something else entirely. */}
                                {entry.literal ? entry.label : t(entry.label)}
                              </div>
                              {entry.descriptionKey && (
                                <div className="text-xs mt-0.5 truncate text-text-secondary">
                                  {t(entry.descriptionKey)}
                                </div>
                              )}
                            </div>

                            <ChevronRightIcon
                              className={clsx(
                                'w-4 h-4 transition-all duration-200',
                                isSelected
                                  ? 'opacity-100 translate-x-0 text-primary'
                                  : 'opacity-0 -translate-x-2 text-text-secondary'
                              )}
                            />
                          </button>
                        );
                      })}
                    </div>
                  );
                })
              ) : (
                <div className="py-12 text-center" data-testid="command-palette-empty">
                  <p className="text-sm text-text-secondary">
                    {t('EMPTY.NO_RESULTS_FOR_QUERY', { query: searchQuery })}
                  </p>
                  {/* A dead end with no next step is the failure mode worth designing for: the
                      palette cannot answer this, but search can. */}
                  <button
                    type="button"
                    onClick={() =>
                      go({
                        id: 'escape-to-search',
                        group: 'action',
                        label: '',
                        icon: 'search',
                        to: '/search',
                        search: { q: searchQuery.trim() },
                      })
                    }
                    className="mt-3 text-xs text-primary underline focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary"
                    data-testid="command-palette-search-everything"
                  >
                    {t('navigation:PALETTE.SEARCH_EVERYTHING', { query: searchQuery.trim() })}
                  </button>
                </div>
              )}
            </div>

            {/* Footer with keyboard hints */}
            <div className="flex items-center justify-between px-4 py-3 border-t border-border text-xs text-text-secondary">
              <div className="flex items-center gap-4">
                <div className="flex items-center gap-1.5">
                  <Kbd className="min-w-0">↑</Kbd>
                  <Kbd className="min-w-0">↓</Kbd>
                  <span>{t('ACTIONS.NAVIGATE')}</span>
                </div>
                <div className="flex items-center gap-1.5">
                  <Kbd className="min-w-0">↵</Kbd>
                  <span>{t('ACTIONS.SELECT')}</span>
                </div>
                <div className="flex items-center gap-1.5">
                  {/* eslint-disable-next-line i18next/no-literal-string */}
                  <Kbd className="min-w-0">{}⎋</Kbd>
                  <span>{t('ACTIONS.CLOSE')}</span>
                </div>
              </div>
            </div>
          </motion.div>
        </motion.div>
      )}
    </AnimatePresence>
  );
}
