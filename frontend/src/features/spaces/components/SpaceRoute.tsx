/**
 * The Space route's component: `/s/$spaceId/$`.
 *
 * 1. The entry check names the Space: the user's claims must grant `spaces.<id>:open`
 *    (`canOpenSpace`, the server's matcher). An id the registry does not know, or a malformed
 *    one, shows "no access" exactly like a Space the user may not open, so the screen does not
 *    tell which Spaces exist.
 * 2. The Space is loaded lazily from the registry, inside an error boundary in the Space area:
 *    a Space that fails to import or to render leaves the top bar standing.
 * 3. Inside the Space, the ability is narrowed to what both the user's claims and the Space's
 *    declared scopes grant, and `useSpace()` returns its id, manifest, subpath and navigate.
 *
 * 4. While the Space is open its id is held for the API client (`ActiveSpaceId`), which sends it
 *    as `X-Space-Id` (a claim; nothing on the server decides on it). Leaving the Space clears it.
 *    The Space is remembered as the last-used one once it has loaded and rendered.
 * 5. Scopes the Space declares and the user lacks are listed in `useSpace().missingScopes`, and a
 *    notice above the Space names them. A Space that exports `perPageNotice = true` shows it
 *    itself, on the pages that need those scopes (`PageScopeNotice`), and the shell shows none.
 *    A Space that exports `fullHeight = true` draws its own `main`, and the frame's area gives
 *    up its role (`ClaimFullHeight`, `frameRoom.ts`).
 *
 * Leaving the Space unmounts all of this; the shell above (chat runtime, uploads) stays.
 */
import { Suspense, use, useContext, useEffect } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { useLocation, useNavigate } from '@tanstack/react-router';
import { AbilityContext, createAbilityFor, UserContext } from '@/authorization';
import { canOpenSpace, missingScopes } from '@/authorization/utils/spaceAccess';
import { FeatureErrorBoundary } from '@/shared/components/errors/FeatureErrorBoundary';
import { Spinner } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { spaceRegistry, type SpaceRegistry } from '../registry';
import { SpaceContext } from '../context';
import { rawSubpath, spaceHref } from '../paths';
import type { LoadedSpace } from '../types';
import { loadOnce } from '../spaceLoads';
import { rememberLastSpace } from '../preferences';
import { ActiveSpaceId } from './ActiveSpaceId';
import { ClaimFullHeight } from './ClaimFullHeight';
import { resourceFromSubpath } from '../resource';
import { ResourceLanding } from './ResourceLanding';
import { SpaceMissingScopesNotice, SpaceNoAccess } from './SpaceScreens';

export interface SpaceRouteProps {
  spaceId: string;
  /** The path below `/s/<id>/`, as the router's splat gives it. */
  subpath: string;
  /** Injected in tests; the build's registry otherwise. */
  registry?: SpaceRegistry;
}

export function SpaceRoute({ spaceId, subpath, registry = spaceRegistry }: SpaceRouteProps) {
  const user = useContext(UserContext);
  const pathname = useLocation({ select: (l) => l.pathname });
  if (!registry.has(spaceId) || !canOpenSpace(user?.scopes, spaceId)) {
    // A link to a resource in a Space the user cannot open goes where the resolver sends a
    // root link of that kind (requirement 6); any other link is "no access".
    const resource = resourceFromSubpath(rawSubpath(pathname));
    return resource ? <ResourceLanding resource={resource} /> : <SpaceNoAccess />;
  }
  return (
    // Keyed by id so that moving between Spaces unmounts one and mounts the other.
    <ActiveSpaceId key={spaceId} id={spaceId}>
      <FeatureErrorBoundary feature={`Space:${spaceId}`}>
        <Suspense fallback={<SpaceLoading />}>
          <LoadedSpaceView promise={loadOnce(registry, spaceId)} subpath={subpath} />
        </Suspense>
      </FeatureErrorBoundary>
    </ActiveSpaceId>
  );
}

/**
 * Stores the last-used Space (the shell's own preference). Rendered inside the loaded Space, so
 * a Space whose code failed to load or to render is never remembered.
 */
function RememberSpace({ spaceId }: { spaceId: string }) {
  const queryClient = useQueryClient();
  useEffect(() => rememberLastSpace(queryClient, spaceId), [queryClient, spaceId]);
  return null;
}

function SpaceLoading() {
  const { t } = useI18n('common');
  return (
    <div
      className="flex flex-1 items-center justify-center"
      aria-busy="true"
      aria-label={t('SPACES.LOADING')}
    >
      <Spinner size="md" />
    </div>
  );
}

function LoadedSpaceView({ promise, subpath }: { promise: Promise<LoadedSpace>; subpath: string }) {
  const { manifest, Component, perPageNotice, fullHeight } = use(promise);
  const user = useContext(UserContext);
  const routerNavigate = useNavigate();
  const navigate = (to: string) => void routerNavigate({ to: spaceHref(manifest.id, to) });
  const ability = createAbilityFor(user, manifest.scopes);
  const missing = missingScopes(user?.scopes, manifest.scopes);
  return (
    <AbilityContext.Provider value={ability}>
      <SpaceContext.Provider
        value={{ id: manifest.id, manifest, subpath, navigate, missingScopes: missing }}
      >
        <RememberSpace spaceId={manifest.id} />
        {fullHeight && <ClaimFullHeight />}
        {!perPageNotice && missing.length > 0 && <SpaceMissingScopesNotice scopes={missing} />}
        <Component />
      </SpaceContext.Provider>
    </AbilityContext.Provider>
  );
}
