/**
 * Toaster — the single toast provider/viewport for the app, powered by React
 * Aria's ToastRegion (accessibility semantics: labeled region, keyboard focus
 * management, timer pause on hover/focus, SR announcements).
 *
 * Placement + max-visible come from the shared policy. Mount once at the app
 * shell. App code must NOT mount a toast region directly.
 *
 * A "Dismiss all" control sits above the stack whenever there is more than one
 * toast to close (visible or waiting), so the user can always reach an empty
 * stack in one click, however many toasts arrive.
 */

import { useState, useSyncExternalStore } from 'react';
import { ToastPausedContext } from './pausedContext';
import {
  Button,
  UNSTABLE_ToastList as ToastList,
  UNSTABLE_ToastRegion as ToastRegion,
} from 'react-aria-components';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { dequeue, getQueuedCount, subscribeQueuedCount, toastQueue } from './queue';
import { POSITION } from './policy';
import { ToastCard } from './ToastCard';
import type { ToastContent } from './types';

/**
 * Map the org position token to fixed-position classes.
 *
 * Offsets respect the device safe areas (notch, home indicator) so a toast is never drawn
 * under them. These classes go on the ToastRegion ITSELF: React Aria portals the region
 * into `document.body` (so a modal's aria-hide/inert cannot swallow it), which means a
 * positioned wrapper around `<ToastRegion>` never contains it. With the positioning on a
 * wrapper the region landed as an unpositioned block after the app root — bottom-left,
 * starting exactly at the bottom edge of the viewport, so the user saw nothing.
 */
const positionClass: Record<string, string> = {
  'top-right':
    'top-[max(1rem,env(safe-area-inset-top))] right-[max(1rem,env(safe-area-inset-right))] items-end',
  'top-left':
    'top-[max(1rem,env(safe-area-inset-top))] left-[max(1rem,env(safe-area-inset-left))] items-start',
  'bottom-right':
    'bottom-[max(1rem,env(safe-area-inset-bottom))] right-[max(1rem,env(safe-area-inset-right))] items-end',
  'bottom-left':
    'bottom-[max(1rem,env(safe-area-inset-bottom))] left-[max(1rem,env(safe-area-inset-left))] items-start',
};

export interface ToasterProps {
  /** Additional className for the region container. */
  className?: string;
}

/** Toasts held by the queue (visible plus waiting). A number, so snapshots compare by value. */
const getHeldCount = () => getQueuedCount();

/** Show "Dismiss all" once there is more than one toast to close. */
export const DISMISS_ALL_MIN_TOASTS = 2;

/**
 * Pre-configured, policy-driven, theme-aware Toaster (React Aria ToastRegion).
 * Mount once at the app root (App.tsx).
 */
export function Toaster({ className }: ToasterProps = {}) {
  const { t } = useI18n(['common']);
  const [paused, setPaused] = useState(false);
  const held = useSyncExternalStore(subscribeQueuedCount, getHeldCount, getHeldCount);
  const bottom = POSITION.startsWith('bottom');

  const dismissAll = (
    <Button
      onPress={() => dequeue()}
      aria-label={t('ACCESSIBILITY.DISMISS_ALL_NOTIFICATIONS')}
      className={clsx(
        'rounded-lg px-2.5 py-1 text-xs font-medium',
        'bg-[var(--surface-bg)] border border-[var(--surface-border)]',
        'surface-backdrop shadow-[0_2px_8px_var(--surface-shadow)]',
        'text-[var(--color-text-secondary)] hover:text-[var(--color-text)]',
        'hover:bg-[var(--surface-bg-hover)]',
        'data-[focus-visible]:outline-none data-[focus-visible]:ring-2 data-[focus-visible]:ring-[var(--color-primary)]'
      )}
    >
      {t('ACTIONS.DISMISS_ALL')}
    </Button>
  );

  return (
    <ToastPausedContext.Provider value={paused}>
      <ToastRegion
        queue={toastQueue}
        className={clsx(
          // Fixed, capped to the dynamic viewport height and scrollable, so a stack of
          // toasts can never extend past the visible area on a short (mobile) screen.
          'fixed z-[9999] flex max-h-[calc(100dvh-2rem)] flex-col overflow-y-auto outline-none',
          positionClass[POSITION] ?? positionClass['top-right'],
          className
        )}
      >
        <div
          className={clsx(
            'flex flex-col gap-2',
            POSITION.endsWith('right') ? 'items-end' : 'items-start'
          )}
          // React Aria pauses the dismissal TIMER on hover/focus; mirror that
          // signal from DOM events so the visual lifetime-progress bar
          // pauses/resumes in lockstep. (ToastRegion exposes hover/focus only as
          // render-prop state, with no change callbacks, so we read it here.)
          onMouseEnter={() => setPaused(true)}
          onMouseLeave={() => setPaused(false)}
          onFocus={() => setPaused(true)}
          onBlur={(e) => {
            if (!e.currentTarget.contains(e.relatedTarget as Node | null)) setPaused(false);
          }}
        >
          {!bottom && held >= DISMISS_ALL_MIN_TOASTS && dismissAll}
          <ToastList<ToastContent> className="m-0 flex list-none flex-col gap-2 p-0">
            {({ toast }) => <ToastCard toast={toast} />}
          </ToastList>
          {bottom && held >= DISMISS_ALL_MIN_TOASTS && dismissAll}
        </div>
      </ToastRegion>
    </ToastPausedContext.Provider>
  );
}
