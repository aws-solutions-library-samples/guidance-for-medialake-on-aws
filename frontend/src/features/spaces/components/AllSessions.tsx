/**
 * "All sessions", at `/spaces?view=sessions`: every row of the one sessions list, no cap. A
 * failed read of the saved places says so; it never shows a short list as if it were complete.
 */
import { useState } from 'react';
import { Link } from '@tanstack/react-router';
import { useI18n } from '@/i18n';
import { Surface } from '@/shared/components/ui/primitives';
import { useSessions } from '../useSessions';
import { SessionRows } from './SessionRows';

export function AllSessions() {
  const { t } = useI18n('common');
  const { rows, isLoading, placesFailed } = useSessions();
  const [now] = useState(() => Date.now());
  return (
    <div
      className="mx-auto my-auto flex w-full max-w-[52.5rem] flex-col gap-4 py-[4.5rem] lg:py-6"
      data-testid="all-sessions"
    >
      <header className="flex items-center justify-between gap-3 px-2">
        <h1 className="text-xl font-semibold text-[var(--color-text)]">
          {t('SPACES.ALL_SESSIONS_TITLE')}
        </h1>
        <Link
          to="/spaces"
          className="rounded text-xs font-semibold text-[var(--color-text-secondary)] outline-none hover:text-[var(--color-text)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
        >
          {t('SPACES.BACK_TO_SPACES')}
        </Link>
      </header>
      <Surface className="w-full !rounded-3xl p-5">
        {placesFailed && (
          <p role="alert" className="px-2 pb-2 text-sm text-status-error-text">
            {t('SPACES.SESSIONS_FAILED')}
          </p>
        )}
        {isLoading && rows.length === 0 && (
          <p role="status" className="px-2 text-sm text-[var(--color-text-secondary)]">
            {t('SPACES.SESSIONS_LOADING')}
          </p>
        )}
        {!isLoading && !placesFailed && rows.length === 0 && (
          <p className="px-2 text-sm text-[var(--color-text-secondary)]">
            {t('SPACES.SESSIONS_EMPTY')}
          </p>
        )}
        {rows.length > 0 && (
          <nav aria-label={t('SPACES.ALL_SESSIONS_TITLE')} className="flex flex-col">
            <SessionRows rows={rows} now={now} />
          </nav>
        )}
      </Surface>
    </div>
  );
}
