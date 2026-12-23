/**
 * Opens a resource address in the Space the resolver picks (requirement 6): a root address
 * (`/assets/<id>`) in Console's gate, or a link into a Space the user cannot open.
 *
 * - While the manifests and the last-used Space are read: a spinner.
 * - A target: redirect to that Space's handler route, keeping the search and the hash. When the
 *   target is Console, `console` is rendered in place (the caller is already at Console's
 *   address) or, with none given, the redirect goes to Console's address.
 * - No target: the "no access" screen.
 */
import { useEffect, type ReactNode } from 'react';
import { useLocation, useRouter } from '@tanstack/react-router';
import { Spinner } from '@/shared/components/ui/primitives';
import { CONSOLE_SPACE_ID } from '../paths';
import { resourceHref, type ResourceRef } from '../resource';
import { useResourceTarget } from '../resourceTarget';
import { ShellFrame } from './ShellFrame';
import { SpaceNoAccess } from './SpaceScreens';

function RedirectTo({ href }: { href: string }) {
  const router = useRouter();
  useEffect(() => {
    void router.navigate({ href, replace: true });
  }, [router, href]);
  return null;
}

export function ResourceLanding({
  resource,
  framed = false,
  console: consoleView,
}: {
  resource: ResourceRef;
  /** Wrap the spinner and the "no access" screen in the shell frame (Console's gate). */
  framed?: boolean;
  console?: ReactNode;
}) {
  const { pending, target } = useResourceTarget(resource);
  const location = useLocation();
  const wrap = (children: ReactNode) => (framed ? <ShellFrame>{children}</ShellFrame> : children);
  if (pending) {
    return wrap(
      <div className="flex flex-1 items-center justify-center" aria-busy="true">
        <Spinner size="md" />
      </div>
    );
  }
  if (!target) return wrap(<SpaceNoAccess />);
  if (target.spaceId === CONSOLE_SPACE_ID && consoleView) return <>{consoleView}</>;
  return (
    <RedirectTo
      href={`${resourceHref(target.route, resource.id)}${location.searchStr ?? ''}${location.hash ? `#${location.hash}` : ''}`}
    />
  );
}
