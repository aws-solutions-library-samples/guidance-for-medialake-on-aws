/**
 * GettingStartedChecklist — one setup checklist with live progress.
 *
 * Lives on the Setup page (User Guide & Setup → Setup). Each row is a real piece of
 * setup: it shows done/not-done from live state, a "Do it" link to the page where
 * it happens, an optional "Show me" tour, and — for items the product cannot
 * observe — a hand tick. Nothing is marked done by merely visiting a page.
 */

import { useEffect } from 'react';
import { useNavigate } from '@tanstack/react-router';
import { CheckCircle2, Circle, Compass, Sparkles } from 'lucide-react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { toKeySegment } from '@/i18n/keySegment';
import { Button, Badge } from '@/shared/components/ui/primitives';
import { surfaceClasses } from '@/config/surface';
import { LearnMoreLink } from '@/features/help';
import type { TourAudienceContext } from '../engine/types';
import { useTourControls } from '../engine/useTourControls';
import { getTour, isTourVisible } from '../registry/registry';
import { useOnboardingSettings, useOnboardingWriter } from '../persistence/onboardingProgress';
import { SampleDataControl } from './SampleDataControl';
import {
  CHECKLISTS,
  resolveChecklist,
  type ChecklistId,
  type ChecklistItemState,
  type ChecklistSignals,
} from './checklists';

export interface GettingStartedChecklistProps {
  checklistId: ChecklistId;
  ctx: TourAudienceContext;
  signals: ChecklistSignals;
  /** Called once every required item is done (e.g. to record platform completion). */
  onAllRequiredDone?: () => void;
}

export function GettingStartedChecklist({
  checklistId,
  ctx,
  signals,
  onAllRequiredDone,
}: GettingStartedChecklistProps) {
  const { t } = useI18n('onboarding');
  const navigate = useNavigate();
  const { start } = useTourControls();
  const { onboarding } = useOnboardingSettings();
  const { tickManual } = useOnboardingWriter();

  const def = CHECKLISTS.find((c) => c.id === checklistId);
  const visible = !!def && def.audience(ctx);
  const state = onboarding?.checklists?.[checklistId];
  const { items, doneCount, requiredLeft, total } = def
    ? resolveChecklist(def, ctx, signals, state?.manual)
    : { items: [], doneCount: 0, requiredLeft: 0, total: 0 };
  // "All done" only once every row has resolved — a loading row is not a done row.
  const allDone =
    visible && total > 0 && requiredLeft === 0 && items.every((i) => i.isDone !== undefined);

  useEffect(() => {
    if (allDone) onAllRequiredDone?.();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [allDone]);

  if (!visible) return null;

  const base = `CHECKLISTS.${toKeySegment(checklistId)}`;
  const headingId = `checklist-${checklistId}-title`;

  return (
    <section
      aria-labelledby={headingId}
      data-onboarding={`checklist-${checklistId}`}
      className={clsx(surfaceClasses('card'), 'p-4')}
    >
      <header className="flex items-start justify-between gap-3">
        <div className="flex min-w-0 items-start gap-3">
          <ProgressRing
            done={doneCount}
            total={total}
            label={t('CHECKLIST.PROGRESS', { done: doneCount, total })}
          />
          <div className="min-w-0">
            <h2 id={headingId} className="text-base font-semibold text-text">
              {t(`${base}.TITLE`)}
            </h2>
            <p className="text-sm text-text-secondary">
              {allDone ? t('CHECKLIST.ALL_DONE') : t(`${base}.DESC`)}
            </p>
          </div>
        </div>
      </header>

      <ol className="mt-4 divide-y divide-border">
        {items.map((item) => (
          <ChecklistRow
            key={item.id}
            item={item}
            base={base}
            tourAvailable={
              !!item.tourId &&
              (() => {
                const tour = getTour(item.tourId);
                return !!tour && isTourVisible(tour, ctx);
              })()
            }
            onGo={() => void navigate({ to: item.to as '/' })}
            onTour={() => item.tourId && start(item.tourId)}
            onStartBasics={() => start('basics')}
            onTick={(done) => tickManual(checklistId, item.id, done)}
          />
        ))}
      </ol>
    </section>
  );
}

function ChecklistRow({
  item,
  base,
  tourAvailable,
  onGo,
  onTour,
  onStartBasics,
  onTick,
}: {
  item: ChecklistItemState;
  base: string;
  tourAvailable: boolean;
  onGo: () => void;
  onTour: () => void;
  onStartBasics: () => void;
  onTick: (done: boolean) => void;
}) {
  const { t } = useI18n('onboarding');
  const key = `${base}.ITEMS.${toKeySegment(item.id)}`;
  const done = item.isDone === true;
  const titleId = `checklist-item-${item.id}`;

  return (
    <li className="flex flex-wrap items-start gap-3 py-3" aria-labelledby={titleId}>
      <span className="mt-0.5 shrink-0" aria-hidden="true">
        {done ? (
          <CheckCircle2 className="h-5 w-5 text-success" />
        ) : (
          <Circle
            className={clsx(
              'h-5 w-5 text-text-secondary',
              item.isDone === undefined && 'animate-pulse'
            )}
          />
        )}
      </span>
      <div className="min-w-0 flex-1">
        <p
          id={titleId}
          className={clsx(
            'text-sm font-medium',
            done ? 'text-text-secondary line-through' : 'text-text'
          )}
        >
          {t(`${key}.TITLE`)}
          <span className="sr-only">
            {' — '}
            {done ? t('CHECKLIST.STATUS_DONE') : t('CHECKLIST.STATUS_TODO')}
          </span>
          {item.recommended && (
            <Badge variant="default" className="ml-2 align-middle">
              {t('CHECKLIST.RECOMMENDED')}
            </Badge>
          )}
        </p>
        <p className="mt-0.5 text-sm text-text-secondary">{t(`${key}.DESC`)}</p>
        <div className="mt-1 flex flex-wrap items-center gap-3">
          {item.helpChapter && <LearnMoreLink chapter={item.helpChapter} />}
          {item.extra === 'sample-data' && <SampleDataControl compact />}
        </div>
      </div>
      <div className="flex shrink-0 flex-wrap items-center gap-2">
        {tourAvailable && !done && (
          <Button variant="ghost" size="sm" onPress={onTour}>
            <Compass className="mr-1 h-4 w-4" aria-hidden="true" />
            {t('CHECKLIST.SHOW_ME')}
          </Button>
        )}
        {item.extra === 'start-basics' ? (
          !done && (
            <Button variant="secondary" size="sm" onPress={onStartBasics}>
              <Sparkles className="mr-1 h-4 w-4" aria-hidden="true" />
              {t('ACTIONS.START_TOUR')}
            </Button>
          )
        ) : (
          <Button variant={done ? 'ghost' : 'secondary'} size="sm" onPress={onGo}>
            {done ? t('CHECKLIST.REVIEW') : t('CHECKLIST.DO_IT')}
          </Button>
        )}
        {item.isManual && (
          <Button variant="ghost" size="sm" onPress={() => onTick(!done)} aria-pressed={done}>
            {done ? t('CHECKLIST.UNMARK') : t('CHECKLIST.MARK_DONE')}
          </Button>
        )}
      </div>
    </li>
  );
}

/** Small progress ring; SVG stroke-dashoffset is paint-only (no layout). */
function ProgressRing({ done, total, label }: { done: number; total: number; label: string }) {
  const r = 16;
  const c = 2 * Math.PI * r;
  const pct = total === 0 ? 0 : done / total;
  return (
    <svg
      width="40"
      height="40"
      viewBox="0 0 40 40"
      role="img"
      aria-label={label}
      className="shrink-0"
    >
      <circle cx="20" cy="20" r={r} fill="none" strokeWidth="4" className="stroke-border" />
      <circle
        cx="20"
        cy="20"
        r={r}
        fill="none"
        strokeWidth="4"
        strokeLinecap="round"
        strokeDasharray={c}
        strokeDashoffset={c * (1 - pct)}
        transform="rotate(-90 20 20)"
        className="stroke-primary transition-[stroke-dashoffset] duration-500"
      />
      <text x="20" y="24" textAnchor="middle" className="fill-text text-[10px] font-semibold">
        {done}/{total}
      </text>
    </svg>
  );
}
