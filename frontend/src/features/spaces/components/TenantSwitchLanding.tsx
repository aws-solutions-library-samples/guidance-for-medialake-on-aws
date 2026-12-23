/**
 * After a tenant switch the shell applies the landing rule again for the new tenant.
 *
 * The switch gives the user a new token, so the tenant id in the user context changes together
 * with the entry permissions. When it does:
 *
 * - a Space (or Console) that is open and still openable restarts at its root, not at the old
 *   deep link, and counts as the new tenant's last-used Space;
 * - one that is no longer openable sends the user to `/`, where the landing rule picks their
 *   one Space, the launcher or the empty screen;
 * - a page under the shell bar alone stays where it is;
 * - `/` is Console's address, but Console's content is only there when the landing rule showed
 *   it. While the rule waits or redirects, nothing is remembered and nothing moves: the frame
 *   remounts and the rule runs again for the new tenant.
 *
 * The frame is keyed by tenant in `AppLayout`, so the restart is a fresh mount.
 */
import { useContext, useEffect, useRef } from 'react';
import { useLocation, useNavigate } from '@tanstack/react-router';
import { useQueryClient } from '@tanstack/react-query';
import { UserContext } from '@/authorization';
import { getActiveSpaceId } from '@/shared/api/activeSpace';
import { canOpenSpace } from '@/authorization/utils/spaceAccess';
import { frameFor, spaceHref, spaceIdFromPath, CONSOLE_SPACE_ID } from '../paths';
import { rememberLastSpace } from '../preferences';
import { spaceRegistry } from '../registry';

export function TenantSwitchLanding() {
  const user = useContext(UserContext);
  const navigate = useNavigate();
  const queryClient = useQueryClient();
  const pathname = useLocation({ select: (l) => l.pathname });
  const pathRef = useRef(pathname);
  useEffect(() => {
    pathRef.current = pathname;
  }, [pathname]);
  const previous = useRef(user?.tenantId);
  // The Space id held at the end of the previous commit: what was on screen before the switch.
  const heldBefore = useRef<string | null>(null);
  const tenantId = user?.tenantId;
  const scopes = user?.scopes;

  useEffect(() => {
    const before = previous.current;
    previous.current = tenantId;
    if (!before || !tenantId || before === tenantId) return;

    const frame = frameFor(pathRef.current);
    if (frame === 'shell') return;
    if (frame === 'console' && pathRef.current === '/' && heldBefore.current !== CONSOLE_SPACE_ID) {
      return;
    }
    const open = frame === 'console' ? CONSOLE_SPACE_ID : spaceIdFromPath(pathRef.current);
    if (open && spaceRegistry.has(open) && canOpenSpace(scopes, open)) {
      rememberLastSpace(queryClient, open);
      void navigate({ to: open === CONSOLE_SPACE_ID ? '/' : spaceHref(open), replace: true });
    } else {
      void navigate({ to: '/', replace: true });
    }
  }, [tenantId, scopes, navigate, queryClient]);

  // Runs after every commit, after the effect above, so that effect reads the previous value.
  useEffect(() => {
    heldBefore.current = getActiveSpaceId();
  });

  return null;
}
