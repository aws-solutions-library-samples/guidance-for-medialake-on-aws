/**
 * HelpPanel — contextual help, one click from anywhere (the "?" in the top bar).
 *
 *  - Search the user guide (local full-text, see features/help/search).
 *  - Tours for this page — start, resume, or replay.
 *  - Guide chapters that explain this page.
 *  - Setup progress for admins, and a way back to every tour.
 *
 * A drawer rather than a page so the user keeps their place; links into the guide
 * open in a new tab for the same reason (they may be mid-edit).
 */

import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useLocation, useNavigate } from '@tanstack/react-router';
import {
  BookOpen,
  ClipboardList,
  Compass,
  ExternalLink,
  Play,
  RotateCcw,
  Search,
} from 'lucide-react';
import { useI18n } from '@/i18n';
import { Dialog, Button, Input } from '@/shared/components/ui/primitives';
import { loadPage, searchGuide, titleOf } from '@/features/help';
import { useTourControls } from '../engine/useTourControls';
import { tourKey } from '../engine/types';
import { toursForPath, tourIsDone, useTourAudience } from '../registry/registry';
import { useOnboardingSettings } from '../persistence/onboardingProgress';
import { useIsHelpOpen, useOnboardingActions } from '../store/onboardingStore';
import { chaptersForPath } from './routeChapters';

function guideHref(path: string, anchor?: string) {
  return `/help/${path}${anchor ? `#${anchor}` : ''}`;
}

function useChapterTitles(paths: string[], enabled: boolean) {
  return useQuery({
    // Only while the panel is open: otherwise every route change would pull the
    // markdown chunks of that page's chapters for a panel nobody opened.
    enabled,
    queryKey: ['help', 'titles', ...paths],
    queryFn: async () =>
      Object.fromEntries(
        await Promise.all(
          paths.map(async (p) => [p, titleOf((await loadPage(p)) ?? '') ?? p] as const)
        )
      ) as Record<string, string>,
    staleTime: Infinity,
  });
}

function GuideSearch() {
  const { t } = useI18n('onboarding');
  const [query, setQuery] = useState('');
  const trimmed = query.trim();
  const { data: hits = [], isFetching } = useQuery({
    queryKey: ['help', 'search', trimmed],
    queryFn: () => searchGuide(trimmed, 6),
    enabled: trimmed.length >= 2,
    staleTime: Infinity,
  });

  return (
    <section aria-labelledby="help-search-title" className="space-y-2">
      <h3
        id="help-search-title"
        className="flex items-center gap-2 text-sm font-semibold text-text"
      >
        <Search className="h-4 w-4" aria-hidden="true" />
        {t('HELP_PANEL.SEARCH_TITLE')}
      </h3>
      <Input
        type="search"
        value={query}
        onChange={setQuery}
        placeholder={t('HELP_PANEL.SEARCH_PLACEHOLDER')}
        aria-label={t('HELP_PANEL.SEARCH_TITLE')}
      />
      {trimmed.length >= 2 && (
        <div aria-live="polite">
          {hits.length === 0 && !isFetching ? (
            <p className="text-sm text-text-secondary">{t('HELP_PANEL.NO_RESULTS')}</p>
          ) : (
            <ul className="space-y-1">
              {hits.map((hit) => (
                <li key={hit.path}>
                  <a
                    href={guideHref(hit.path, hit.anchor)}
                    target="_blank"
                    rel="noopener noreferrer"
                    className="block rounded-md px-2 py-1.5 hover:bg-surface-variant focus-visible:outline focus-visible:outline-2 focus-visible:outline-primary"
                  >
                    <span className="block text-sm font-medium text-text">{hit.title}</span>
                    <span className="line-clamp-2 block text-xs text-text-secondary">
                      {hit.snippet}
                    </span>
                  </a>
                </li>
              ))}
            </ul>
          )}
        </div>
      )}
    </section>
  );
}

export function HelpPanel() {
  const { t } = useI18n('onboarding');
  const isOpen = useIsHelpOpen();
  const { closeHelp, openTours } = useOnboardingActions();
  const pathname = useLocation({ select: (l) => l.pathname });
  const navigate = useNavigate();
  const ctx = useTourAudience();
  const { start } = useTourControls();
  const { onboarding } = useOnboardingSettings();

  const tours = toursForPath(pathname, ctx);
  const chapters = chaptersForPath(pathname);
  const { data: titles = {} } = useChapterTitles(chapters, isOpen);

  if (!isOpen) return null;

  const run = (tourId: string, resume: boolean) => {
    closeHelp();
    // Let the drawer close before the tour overlay mounts.
    requestAnimationFrame(() => start(tourId, { resume }));
  };

  return (
    <Dialog
      isOpen
      onClose={closeHelp}
      placement="right"
      size="md"
      aria-labelledby="help-panel-title"
    >
      <div className="space-y-6">
        <div className="flex items-center gap-2">
          <BookOpen className="h-5 w-5 text-primary" aria-hidden="true" />
          <h2 id="help-panel-title" className="text-lg font-semibold text-text">
            {t('HELP_PANEL.TITLE')}
          </h2>
        </div>

        <GuideSearch />

        <section aria-labelledby="help-tours-title" className="space-y-2">
          <h3
            id="help-tours-title"
            className="flex items-center gap-2 text-sm font-semibold text-text"
          >
            <Compass className="h-4 w-4" aria-hidden="true" />
            {t('HELP_PANEL.TOURS_HERE')}
          </h3>
          {tours.length === 0 ? (
            <p className="text-sm text-text-secondary">{t('HELP_PANEL.NO_TOURS_HERE')}</p>
          ) : (
            <ul className="space-y-2">
              {tours.map((tour) => {
                const progress = onboarding?.tours?.[tour.id];
                const done = tourIsDone(tour, progress);
                const resumable = progress?.status === 'in_progress' && !!progress.stepId;
                return (
                  <li
                    key={tour.id}
                    className="flex items-center justify-between gap-3 rounded-lg border border-border p-3"
                  >
                    <div className="min-w-0">
                      <p className="text-sm font-medium text-text">
                        {t(tourKey(tour.id, 'TITLE'))}
                      </p>
                      <p className="text-xs text-text-secondary">
                        {t('HUB.MINUTES', { count: tour.minutes })}
                        {done && ` · ${t('HUB.DONE')}`}
                      </p>
                    </div>
                    <Button
                      variant={done ? 'ghost' : 'secondary'}
                      size="sm"
                      onPress={() => run(tour.id, resumable)}
                    >
                      {done ? (
                        <RotateCcw className="mr-1 h-4 w-4" aria-hidden="true" />
                      ) : (
                        <Play className="mr-1 h-4 w-4" aria-hidden="true" />
                      )}
                      {done ? t('HUB.REPLAY') : resumable ? t('HUB.RESUME') : t('HUB.START')}
                    </Button>
                  </li>
                );
              })}
            </ul>
          )}
          <Button variant="ghost" size="sm" onPress={() => run('basics', false)}>
            {t('HELP_PANEL.BASICS_AGAIN')}
          </Button>
        </section>

        <section aria-labelledby="help-guide-title" className="space-y-2">
          <h3
            id="help-guide-title"
            className="flex items-center gap-2 text-sm font-semibold text-text"
          >
            <BookOpen className="h-4 w-4" aria-hidden="true" />
            {t('HELP_PANEL.GUIDE_HERE')}
          </h3>
          <ul className="space-y-1">
            {chapters.map((path) => (
              <li key={path}>
                <a
                  href={guideHref(path)}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex items-center gap-1 text-sm text-primary underline-offset-2 hover:underline"
                >
                  {titles[path] ?? path}
                  <ExternalLink className="h-3 w-3" aria-hidden="true" />
                  <span className="sr-only">{t('HELP_PANEL.NEW_TAB')}</span>
                </a>
              </li>
            ))}
          </ul>
        </section>

        <section className="space-y-2 border-t border-border pt-4">
          {(ctx.isTenantAdmin || ctx.isPlatformAdmin) && (
            <Button
              variant="secondary"
              size="sm"
              onPress={() => {
                closeHelp();
                void navigate({ to: '/help/setup' as '/' });
              }}
            >
              <ClipboardList className="mr-1 h-4 w-4" aria-hidden="true" />
              {t('HELP_PANEL.SETUP')}
            </Button>
          )}
          <div className="flex flex-wrap gap-2">
            <Button variant="ghost" size="sm" onPress={openTours}>
              {t('HELP_PANEL.ALL_TOURS')}
            </Button>
            <Button
              variant="ghost"
              size="sm"
              onPress={() => {
                closeHelp();
                void navigate({ to: '/help' as '/' });
              }}
            >
              {t('HELP_PANEL.OPEN_GUIDE')}
            </Button>
          </div>
        </section>
      </div>
    </Dialog>
  );
}
