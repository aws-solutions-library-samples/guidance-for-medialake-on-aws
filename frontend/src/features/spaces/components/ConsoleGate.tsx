/**
 * Console's gate: Console's routes (the root routes that are not the shell's) open for a user
 * who holds `spaces.console:open`, and for nobody else.
 *
 * - A signed-in user without it sees the "no access" screen under the shell bar alone, with a
 *   way back.
 * - `/` follows the landing rule. It shows Console's home when the rule's result is Console,
 *   and otherwise redirects to the result: a Space, the launcher, or (no Space) the "no Spaces
 *   assigned" screen. Console's home never redirects back to `/`, so nothing loops.
 *
 * Console holds the Space id `console` for the API client while it is open, and is remembered as
 * the last-used Space, so the launcher's Console tile (which opens `/`) lands in Console.
 */
import { useEffect, useMemo } from 'react';
import { Navigate, useLocation } from '@tanstack/react-router';
import { useQueryClient } from '@tanstack/react-query';
import { Spinner } from '@/shared/components/ui/primitives';
import { ConsoleFrame } from '@/shared/components/layout/ConsoleFrame';
import { CONSOLE_SPACE_ID, spaceHref } from '../paths';
import { rememberLastSpace } from '../preferences';
import { useLanding, useOpenableSpaces } from '../openable';
import { ActiveSpaceId } from './ActiveSpaceId';
import { ShellFrame } from './ShellFrame';
import { resourceFromRootPath } from '../resource';
import { ResourceLanding } from './ResourceLanding';
import { NoSpacesAssigned, SpaceNoAccess } from './SpaceScreens';

function OpenConsole() {
  const queryClient = useQueryClient();
  useEffect(() => rememberLastSpace(queryClient, CONSOLE_SPACE_ID), [queryClient]);
  return (
    <ActiveSpaceId id={CONSOLE_SPACE_ID}>
      <ConsoleFrame />
    </ActiveSpaceId>
  );
}

function RootLanding() {
  const { pending, landing } = useLanding();
  if (pending) {
    return (
      <ShellFrame>
        <div className="flex flex-1 items-center justify-center" aria-busy="true">
          <Spinner size="md" />
        </div>
      </ShellFrame>
    );
  }
  switch (landing.kind) {
    case 'empty':
      return (
        <ShellFrame>
          <NoSpacesAssigned />
        </ShellFrame>
      );
    case 'launcher':
      return <Navigate to="/spaces" replace />;
    case 'space':
      return landing.spaceId === CONSOLE_SPACE_ID ? (
        <OpenConsole />
      ) : (
        <Navigate to={spaceHref(landing.spaceId)} replace />
      );
  }
}

export function ConsoleGate() {
  const pathname = useLocation({ select: (l) => l.pathname });
  const canOpenConsole = useOpenableSpaces().includes(CONSOLE_SPACE_ID);
  const resource = useMemo(() => resourceFromRootPath(pathname), [pathname]);
  if (pathname === '/' || pathname === '') return <RootLanding />;
  // A root resource address names no Space: the resolver picks one (requirement 6).
  if (resource) return <ResourceLanding resource={resource} framed console={<OpenConsole />} />;
  if (!canOpenConsole) {
    return (
      <ShellFrame>
        <SpaceNoAccess />
      </ShellFrame>
    );
  }
  return <OpenConsole />;
}
