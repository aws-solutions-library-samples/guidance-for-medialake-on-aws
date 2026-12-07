/**
 * TourCoachMark — the step card: progress, title, body, and navigation.
 *
 * Anchored to the target with floating-ui (flip/shift keep it on screen); with no
 * target it sits centered. It is a non-modal dialog: focus moves to it when a step
 * appears so keyboard and screen-reader users hear the step, but the rest of the
 * page is not trapped — an interactive step needs the user to reach the real UI.
 */

import { useEffect, useRef } from 'react';
import {
  autoUpdate,
  flip,
  offset,
  shift,
  useFloating,
  type Placement,
} from '@floating-ui/react-dom';
import { X } from 'lucide-react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { Button } from '@/shared/components/ui/primitives';
import { surfaceClasses } from '@/config/surface';
import { LearnMoreLink } from '@/features/help';
import { TOUR_Z } from './TourSpotlight';
import type { TourPlacement } from './types';

export interface TourCoachMarkProps {
  reference: HTMLElement | null;
  placement?: TourPlacement;
  title: string;
  body: string;
  /** 0-based. */
  index: number;
  total: number;
  /** The anchor never rendered — say so instead of pointing at nothing. */
  missing: boolean;
  /** The step advances on its own when the user acts; Next becomes "Skip step". */
  waitingForUser: boolean;
  helpChapter?: string;
  onNext: () => void;
  onBack: () => void;
  onClose: () => void;
}

const toFloating = (p: TourPlacement | undefined): Placement | undefined =>
  p && p !== 'auto' ? p : undefined;

export function TourCoachMark({
  reference,
  placement,
  title,
  body,
  index,
  total,
  missing,
  waitingForUser,
  helpChapter,
  onNext,
  onBack,
  onClose,
}: TourCoachMarkProps) {
  const { t } = useI18n('onboarding');
  const cardRef = useRef<HTMLDivElement | null>(null);
  const isFirst = index === 0;
  const isLast = index === total - 1;

  const { refs, floatingStyles } = useFloating({
    placement: toFloating(placement) ?? 'bottom',
    strategy: 'fixed',
    middleware: [offset(14), flip({ padding: 12 }), shift({ padding: 12 })],
    whileElementsMounted: autoUpdate,
    elements: { reference: reference ?? undefined },
  });

  // Announce each step: move focus to the card when the step changes.
  useEffect(() => {
    cardRef.current?.focus({ preventScroll: true });
  }, [index, missing]);

  const titleId = `tour-step-title-${index}`;
  const anchored = reference !== null;

  return (
    <div
      ref={(node) => {
        cardRef.current = node;
        refs.setFloating(node);
      }}
      role="dialog"
      aria-modal="false"
      aria-labelledby={titleId}
      aria-describedby={`${titleId}-body`}
      tabIndex={-1}
      data-testid="tour-coach-mark"
      onKeyDown={(e) => {
        if (e.key === 'ArrowRight' && !waitingForUser) onNext();
        if (e.key === 'ArrowLeft' && !isFirst) onBack();
      }}
      className={clsx(
        surfaceClasses('modal'),
        'w-[min(22rem,calc(100vw-2rem))] p-4 outline-none animate-in fade-in',
        !anchored && 'fixed left-1/2 top-1/2 -translate-x-1/2 -translate-y-1/2'
      )}
      style={anchored ? { ...floatingStyles, zIndex: TOUR_Z + 1 } : { zIndex: TOUR_Z + 1 }}
    >
      <div className="mb-2 flex items-start justify-between gap-3">
        <span className="text-xs font-medium text-text-secondary">
          {t('ENGINE.STEP_OF', { current: index + 1, total })}
        </span>
        <button
          type="button"
          onClick={onClose}
          aria-label={t('ENGINE.END_TOUR')}
          className="-m-1 rounded p-1 text-text-secondary hover:text-text focus-visible:outline focus-visible:outline-2 focus-visible:outline-primary"
        >
          <X className="h-4 w-4" aria-hidden="true" />
        </button>
      </div>

      <h2 id={titleId} className="text-base font-semibold text-text">
        {title}
      </h2>
      <p id={`${titleId}-body`} className="mt-1 whitespace-pre-line text-sm text-text-secondary">
        {body}
      </p>
      {missing && (
        <p className="mt-2 rounded border border-border px-2 py-1 text-xs text-text-secondary">
          {t('ENGINE.NOT_ON_SCREEN')}
        </p>
      )}
      {waitingForUser && !missing && (
        <p className="mt-2 text-xs font-medium text-primary">{t('ENGINE.YOUR_TURN')}</p>
      )}

      {/* progress */}
      <div
        className="mt-3 h-1 w-full overflow-hidden rounded-full bg-border"
        role="progressbar"
        aria-valuemin={1}
        aria-valuemax={total}
        aria-valuenow={index + 1}
        aria-label={t('ENGINE.PROGRESS')}
      >
        <div
          className="h-full origin-left bg-primary transition-transform duration-300"
          style={{ transform: `scaleX(${(index + 1) / total})` }}
        />
      </div>

      <div className="mt-3 flex items-center justify-between gap-2">
        <div>{helpChapter && <LearnMoreLink chapter={helpChapter} />}</div>
        <div className="flex gap-2">
          {!isFirst && (
            <Button variant="ghost" size="sm" onPress={onBack}>
              {t('ACTIONS.BACK')}
            </Button>
          )}
          <Button
            variant={waitingForUser && !missing ? 'ghost' : 'primary'}
            size="sm"
            onPress={onNext}
          >
            {waitingForUser && !missing
              ? t('ENGINE.SKIP_STEP')
              : isLast
                ? t('ACTIONS.DONE')
                : t('ACTIONS.NEXT')}
          </Button>
        </div>
      </div>
    </div>
  );
}
