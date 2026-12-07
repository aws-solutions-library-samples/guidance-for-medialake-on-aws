/**
 * ToursModal — every guided tour the viewer can take, in one dialog.
 *
 * Opened from the user menu ("Tours") and from the help panel. Laid out as a
 * two-column grid of cards, grouped by category (Start here / Setting up / Tours
 * by area) so the whole catalogue fits one screen without scrolling through a long
 * list. Each card shows its state and offers start / resume / replay. Starting a
 * tour closes the dialog first so the tour overlay mounts onto a settled page.
 */

import { CheckCircle2, Clock, Compass, Play, RotateCcw, Sparkles } from 'lucide-react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { toKeySegment } from '@/i18n/keySegment';
import { Badge, Button, Dialog } from '@/shared/components/ui/primitives';
import { surfaceClasses } from '@/config/surface';
import { useTourControls } from '../engine/useTourControls';
import { tourKey, type TourCategory, type TourDefinition } from '../engine/types';
import { isTourVisible, listTours, tourIsDone, useTourAudience } from '../registry/registry';
import { useOnboardingSettings } from '../persistence/onboardingProgress';
import { useIsToursOpen, useOnboardingActions } from '../store/onboardingStore';
import type { OnboardingTourProgress } from '@/features/me/types/me.types';

const CATEGORY_ORDER: TourCategory[] = ['basics', 'setup', 'service'];

type TourState = 'new' | 'in-progress' | 'done' | 'updated';

function stateOf(tour: TourDefinition, progress: OnboardingTourProgress | undefined): TourState {
  if (!progress) return 'new';
  if (progress.version < tour.version) return 'updated';
  if (progress.status === 'in_progress' && progress.stepId) return 'in-progress';
  if (tourIsDone(tour, progress)) return 'done';
  return 'new';
}

function TourCard({
  tour,
  progress,
  onRun,
}: {
  tour: TourDefinition;
  progress: OnboardingTourProgress | undefined;
  onRun: (id: string, resume: boolean) => void;
}) {
  const { t } = useI18n('onboarding');
  const state = stateOf(tour, progress);
  const title = t(tourKey(tour.id, 'TITLE'));
  const done = state === 'done';

  return (
    <li
      className={clsx(
        surfaceClasses('card'),
        'flex h-full flex-col gap-3 p-4',
        done && 'opacity-80'
      )}
    >
      <div className="flex items-start justify-between gap-2">
        <h4 className="text-sm font-semibold leading-snug text-text">{title}</h4>
        {state === 'done' && (
          <Badge variant="success">
            <CheckCircle2 className="mr-1 inline h-3 w-3" aria-hidden="true" />
            {t('HUB.DONE')}
          </Badge>
        )}
        {state === 'in-progress' && <Badge variant="warning">{t('HUB.IN_PROGRESS')}</Badge>}
        {state === 'updated' && <Badge variant="primary">{t('HUB.UPDATED')}</Badge>}
      </div>
      <p className="flex-1 text-sm leading-relaxed text-text-secondary">
        {t(tourKey(tour.id, 'DESC'))}
      </p>
      <div className="flex items-center justify-between gap-2 pt-1">
        <span className="inline-flex items-center gap-1 text-xs text-text-secondary">
          <Clock className="h-3.5 w-3.5" aria-hidden="true" />
          {t('HUB.MINUTES', { count: tour.minutes })}
        </span>
        <div className="flex gap-1.5">
          {state === 'in-progress' && (
            <Button variant="primary" size="sm" onPress={() => onRun(tour.id, true)}>
              <Play className="mr-1 h-3.5 w-3.5" aria-hidden="true" />
              {t('HUB.RESUME')}
            </Button>
          )}
          <Button
            variant={done || state === 'in-progress' ? 'ghost' : 'primary'}
            size="sm"
            onPress={() => onRun(tour.id, false)}
            aria-label={`${done ? t('HUB.REPLAY') : t('HUB.START')} — ${title}`}
          >
            {done ? (
              <RotateCcw className="mr-1 h-3.5 w-3.5" aria-hidden="true" />
            ) : (
              <Play className="mr-1 h-3.5 w-3.5" aria-hidden="true" />
            )}
            {done ? t('HUB.REPLAY') : state === 'in-progress' ? t('HUB.RESTART') : t('HUB.START')}
          </Button>
        </div>
      </div>
    </li>
  );
}

const CATEGORY_ICON: Record<TourCategory, typeof Compass> = {
  basics: Sparkles,
  setup: CheckCircle2,
  service: Compass,
};

export function ToursModal() {
  const { t } = useI18n('onboarding');
  const isOpen = useIsToursOpen();
  const { closeTours } = useOnboardingActions();
  const ctx = useTourAudience();
  const { start } = useTourControls();
  const { onboarding } = useOnboardingSettings();

  if (!isOpen) return null;

  const visible = listTours().filter((tour) => isTourVisible(tour, ctx));
  const progressOf = (tour: TourDefinition) => onboarding?.tours?.[tour.id];
  const doneCount = visible.filter((tour) => tourIsDone(tour, progressOf(tour))).length;
  const pct = visible.length === 0 ? 0 : Math.round((doneCount / visible.length) * 100);

  const run = (tourId: string, resume: boolean) => {
    closeTours();
    // Let the dialog unmount (and return focus) before the tour overlay mounts.
    requestAnimationFrame(() => start(tourId, { resume }));
  };

  return (
    <Dialog isOpen onClose={closeTours} size="2xl" aria-labelledby="tours-modal-title">
      <div className="space-y-6">
        <header className="flex flex-wrap items-start justify-between gap-4">
          <div className="flex items-start gap-3">
            <span className="flex h-10 w-10 shrink-0 items-center justify-center rounded-full bg-primary/15 text-primary">
              <Compass className="h-5 w-5" aria-hidden="true" />
            </span>
            <div>
              <h2 id="tours-modal-title" className="text-lg font-semibold text-text">
                {t('TOURS_MODAL.TITLE')}
              </h2>
              <p className="text-sm text-text-secondary">
                {t('TOURS_MODAL.DESC', { done: doneCount, total: visible.length })}
              </p>
            </div>
          </div>
          <div className="min-w-[10rem] text-right">
            <div
              role="progressbar"
              aria-valuemin={0}
              aria-valuemax={visible.length}
              aria-valuenow={doneCount}
              aria-label={t('TOURS_MODAL.PROGRESS')}
              className="h-1.5 w-full overflow-hidden rounded-full bg-border"
            >
              <div
                className="h-full origin-left bg-primary transition-transform duration-300"
                style={{ transform: `scaleX(${pct / 100})` }}
              />
            </div>
            <p className="mt-1 text-xs text-text-secondary">{t('TOURS_MODAL.PERCENT', { pct })}</p>
          </div>
        </header>

        <div className="max-h-[65vh] space-y-6 overflow-y-auto pr-1">
          {CATEGORY_ORDER.map((category) => {
            const tours = visible.filter((tour) => tour.category === category);
            if (tours.length === 0) return null;
            const Icon = CATEGORY_ICON[category];
            const categoryDone = tours.filter((tour) => tourIsDone(tour, progressOf(tour))).length;
            return (
              <section key={category} aria-labelledby={`tours-modal-${category}`}>
                <div className="mb-2 flex items-center justify-between gap-2 border-b border-border pb-1.5">
                  <h3
                    id={`tours-modal-${category}`}
                    className="flex items-center gap-2 text-xs font-semibold uppercase tracking-wide text-text-secondary"
                  >
                    <Icon className="h-3.5 w-3.5" aria-hidden="true" />
                    {t(`HUB.CATEGORY.${toKeySegment(category)}`)}
                  </h3>
                  <span className="text-xs text-text-secondary">
                    {t('CHECKLIST.PROGRESS', { done: categoryDone, total: tours.length })}
                  </span>
                </div>
                <ul className="grid gap-3 sm:grid-cols-2">
                  {tours.map((tour) => (
                    <TourCard key={tour.id} tour={tour} progress={progressOf(tour)} onRun={run} />
                  ))}
                </ul>
              </section>
            );
          })}
        </div>

        <div className="flex justify-end border-t border-border pt-3">
          <Button variant="ghost" size="sm" onPress={closeTours}>
            {t('ACTIONS.CLOSE')}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}
