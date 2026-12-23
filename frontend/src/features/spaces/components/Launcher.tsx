/**
 * The launcher at `/spaces`: a greeting by first name, the number of Spaces, a tile for every
 * Space the user can open (and no other), and the recent sessions: saved places and Agents
 * chats in one list (`useSessions`), for any user who has one.
 *
 * A tile opens its Space's start page. Console's tile opens `/` (Console owns the root routes).
 * Opening a Space from here makes it the last-used one at once, so `/` and the next visit
 * agree. A tile press also marks a launch: the chat panel in that Space starts on a new
 * conversation. A session row opens the address as saved. `/spaces?view=sessions` shows every session.
 */
import { useEffect, useState } from 'react';
import { Clock } from 'lucide-react';
import { getChatState } from '@/features/chat/store/chatStore';
import { Link, useLocation, useNavigate, useSearch } from '@tanstack/react-router';
import { useQueries, useQueryClient } from '@tanstack/react-query';
import { useI18n } from '@/i18n';
import { Separator, SpaceTile, Surface } from '@/shared/components/ui/primitives';
import { useProfile } from '@/features/me';
import { CONSOLE_SPACE_ID, frameFor, spaceHref } from '../paths';
import { useOpenableSpaces } from '../openable';
import { rememberLastSpace } from '../preferences';
import { spaceRegistry } from '../registry';
import { launcherRows } from '../sessions';
import { useSessions } from '../useSessions';
import { SpaceIcon } from './SpaceIcon';
import { AllSessions } from './AllSessions';
import { SessionRows } from './SessionRows';
import { NoSpacesAssigned } from './SpaceScreens';
import { firstName, greetingKey } from '../greeting';

export function Launcher() {
  const { view } = useSearch({ strict: false }) as { view?: unknown };
  return view === 'sessions' ? <AllSessions /> : <LauncherHome />;
}

function LauncherHome() {
  const { t } = useI18n('common');
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const { data: profile } = useProfile();
  const openable = useOpenableSpaces();
  const manifests = useQueries({
    queries: openable.map((id) => ({
      queryKey: ['space-manifest', id],
      queryFn: () => spaceRegistry.manifest(id),
      staleTime: Infinity,
    })),
  });
  const { rows } = useSessions();

  // shortcut: the time is read once per visit, so an open launcher does not tick; fine for a page
  // people open and leave.
  const [now] = useState(() => Date.now());
  const name = firstName(profile?.displayName);
  const greeting = `${t(`SPACES.${greetingKey(new Date().getHours())}`)}${name ? `, ${name}` : ''}`;
  const recent = launcherRows(rows);

  // Being at the launcher is not a launch: a mark left by an earlier press goes. Keyed on the
  // router's address, not on mount: on the way into a Space the router already holds the Space's
  // address while this launcher is still its page, so `AppLayout` draws it again in the Space's
  // frame (a new mount) until the Space's code has loaded, and that must keep the mark.
  const pathname = useLocation({ select: (l) => l.pathname });
  const atLauncher = frameFor(pathname) === 'shell';
  useEffect(() => {
    if (atLauncher) getChatState().actions.clearLaunch();
  }, [atLauncher]);

  const open = (id: string) => {
    // Only a tile press is a launch: the Space's chat panel starts on a new conversation.
    getChatState().actions.markLaunch(id);
    rememberLastSpace(queryClient, id);
    void navigate({ to: id === CONSOLE_SPACE_ID ? '/' : spaceHref(id) });
  };

  // The same screen `/` shows: a user who can open no Space has nothing to pick from.
  if (openable.length === 0) return <NoSpacesAssigned />;

  // The number is bold wherever the language puts it: split the sentence at the number.
  const countParts = t('SPACES.SPACE_COUNT', { count: openable.length }).split(
    String(openable.length)
  );

  return (
    <div
      // `my-auto` centres the block in the area under the bar; when it is taller than the area the
      // auto margins fall to 0, so it starts at the top and scrolls. Below `lg` the floating
      // profile and help buttons can reach the panel, so top and bottom both keep 4.5rem.
      className="mx-auto my-auto flex w-full max-w-[52.5rem] flex-col items-center gap-6 py-[4.5rem] lg:py-6"
      data-testid="launcher"
    >
      <header className="flex flex-col items-center gap-1.5 text-center">
        <h1 className="text-[28px] font-semibold leading-tight text-[var(--color-text)]">
          {greeting}
        </h1>
        <p className="text-sm text-[var(--color-text-secondary)]">{t('SPACES.LAUNCHER_PROMPT')}</p>
        <p className="text-xs text-[var(--color-text-secondary)]" data-testid="launcher-count">
          {countParts[0]}
          <strong className="font-bold text-[var(--color-text)]">{openable.length}</strong>
          {countParts[1]}
        </p>
      </header>

      <Surface className="w-full !rounded-3xl p-5" data-testid="launcher-panel">
        <ul
          aria-label={t('SPACES.TILES_LABEL')}
          className="grid grid-cols-2 gap-x-2 gap-y-6 sm:grid-cols-3 lg:grid-cols-5"
        >
          {manifests.map((query, index) => {
            const id = openable[index];
            const manifest = query.data;
            // A manifest still loading (or failed) has no tile yet; the count above stays true.
            if (!manifest) return null;
            return (
              <li key={id} className="flex">
                <SpaceTile
                  name={manifest.name}
                  tagline={manifest.tagline}
                  accent={manifest.accent}
                  icon={<SpaceIcon name={manifest.icon} />}
                  onPress={() => open(id)}
                />
              </li>
            );
          })}
        </ul>

        {recent.length > 0 && (
          <section aria-labelledby="launcher-recent" className="mt-5 flex flex-col gap-1">
            <Separator className="mb-3" />
            <div className="flex items-center justify-between gap-3 px-2">
              <h2
                id="launcher-recent"
                className="flex items-center gap-1.5 text-xs font-semibold text-[var(--color-text)]"
              >
                <Clock aria-hidden="true" className="h-3 w-3" />
                {t('SPACES.RECENT_SESSIONS')}
              </h2>
              <Link
                to="/spaces"
                search={{ view: 'sessions' }}
                className="rounded text-xs font-semibold text-[var(--color-text-secondary)] outline-none hover:text-[var(--color-text)] focus-visible:ring-2 focus-visible:ring-[var(--color-primary)]"
              >
                {t('SPACES.ALL_SESSIONS', { count: rows.length })}
              </Link>
            </div>
            <nav aria-labelledby="launcher-recent" className="flex flex-col">
              <SessionRows rows={recent} now={now} />
            </nav>
          </section>
        )}
      </Surface>
    </div>
  );
}
