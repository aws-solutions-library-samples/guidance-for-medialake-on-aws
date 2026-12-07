/**
 * OnboardingProvider — mounts the onboarding surfaces inside the authenticated
 * shell: the tour runner, the first-login/first-visit host, and the help panel.
 *
 * Mount inside AppLayout so tours can target real UI and read auth/tenant
 * context. The surfaces sit behind an error boundary with an EMPTY fallback: a
 * failure in a tour or the help panel is logged and the overlay disappears, but
 * it never replaces or covers the page the user is working in.
 */

import type { ReactNode } from 'react';
import { FeatureErrorBoundary } from '@/shared/components/errors/FeatureErrorBoundary';
import { TourRunner } from './engine/TourRunner';
import { OnboardingHost } from './components/OnboardingHost';
import { HelpPanel } from './help/HelpPanel';
import { HelpLauncher } from './help/HelpLauncher';
import { ToursModal } from './help/ToursModal';

export function OnboardingProvider({ children }: { children: ReactNode }) {
  return (
    <>
      {children}
      <FeatureErrorBoundary feature="Onboarding" fallback={<span hidden />}>
        <TourRunner />
        <OnboardingHost />
        <HelpLauncher />
        <HelpPanel />
        <ToursModal />
      </FeatureErrorBoundary>
    </>
  );
}
