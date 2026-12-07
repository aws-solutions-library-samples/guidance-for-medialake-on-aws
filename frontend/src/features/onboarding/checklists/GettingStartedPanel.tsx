/**
 * The two setup checklists, each bound to its own live signals.
 *
 * Rendered on the Setup page (User Guide & Setup → Setup). They are split so each
 * set of queries mounts only for the audience that may make them: a tenant
 * admin's page must not call the platform-only `tenants` endpoint (403), and a
 * platform-only operator need not pull tenant lists they are not setting up.
 */

import type { TourAudienceContext } from '../engine/types';
import { useSystemOnboarding, useUpdateSystemOnboarding } from '../api/onboardingHooks';
import { GettingStartedChecklist } from './GettingStartedChecklist';
import { CHECKLISTS } from './checklists';
import { usePlatformSetupSignals, useTenantSetupSignals } from './useChecklistSignals';

export function PlatformSetupChecklist({ ctx }: { ctx: TourAudienceContext }) {
  const signals = usePlatformSetupSignals();
  const system = useSystemOnboarding();
  const updateSystem = useUpdateSystemOnboarding();
  const ids = CHECKLISTS.find((c) => c.id === 'platform-setup')?.items.map((i) => i.id) ?? [];

  return (
    <GettingStartedChecklist
      checklistId="platform-setup"
      ctx={ctx}
      signals={signals}
      onAllRequiredDone={() => {
        // Record deployment-wide completion once (the config record is writable
        // only by platform operators).
        if (ctx.isPlatformAdmin && system.data && system.data.status !== 'completed') {
          updateSystem.mutate({ status: 'completed', completedSteps: ids });
        }
      }}
    />
  );
}

export function TenantSetupChecklist({ ctx }: { ctx: TourAudienceContext }) {
  const signals = useTenantSetupSignals(ctx);
  return <GettingStartedChecklist checklistId="tenant-setup" ctx={ctx} signals={signals} />;
}
