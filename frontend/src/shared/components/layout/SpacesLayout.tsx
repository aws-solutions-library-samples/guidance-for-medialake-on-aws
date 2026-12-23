import { useContext } from 'react';
import { useLocation } from '@tanstack/react-router';
import { AppShell } from '@/shared/components/layout/AppShell';
import { SpaceFrame } from '@/features/spaces/components/SpaceFrame';
import { ShellFrame } from '@/features/spaces/components/ShellFrame';
import { ConsoleGate } from '@/features/spaces/components/ConsoleGate';
import { frameFor } from '@/features/spaces/paths';
import { usePlaceRecorder } from '@/features/spaces/usePlaceRecorder';
import { UserContext } from '@/authorization';

/**
 * The shell (providers that outlive navigation) around the frame the path asks for: the Space
 * frame under `/s/`, the shell bar alone for the pages every signed-in user may open (`/spaces`,
 * `/me`, `/help`, `/chat/<id>`, ...), and Console's frame, behind Console's entry permission,
 * everywhere else. Swapping the frame never remounts the shell.
 *
 * The frame is keyed by tenant: a tenant switch remounts it, so an open Space restarts.
 *
 * This is the one place that sees every address of every Space and of Console, so the place
 * recorder (`usePlaceRecorder`) runs here.
 */
export default function SpacesLayout() {
  usePlaceRecorder();
  const frame = useLocation({ select: (l) => frameFor(l.pathname) });
  const tenantId = useContext(UserContext)?.tenantId;
  return (
    <AppShell>
      {frame === 'space' ? (
        <SpaceFrame key={tenantId} />
      ) : frame === 'shell' ? (
        <ShellFrame key={tenantId} />
      ) : (
        <ConsoleGate key={tenantId} />
      )}
    </AppShell>
  );
}
