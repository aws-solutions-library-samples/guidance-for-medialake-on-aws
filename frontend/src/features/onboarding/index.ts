/**
 * Onboarding feature — public API.
 *
 * Guided tours (engine + registry), getting-started checklists, sample data, and
 * the contextual help panel. See engine/types for how a tour is defined.
 */

export { OnboardingProvider } from './OnboardingProvider';
export { OnboardingAdminCard } from './components/OnboardingAdminCard';
export { OnboardingUserCard } from './components/OnboardingUserCard';
export { HelpLauncher } from './help/HelpLauncher';
export { SetupPage } from './help/SetupPage';
export { ToursModal } from './help/ToursModal';
export { useTourControls } from './engine/useTourControls';
export { onboardingAnchor, anchorSelector } from './engine/dom';
export { useIsTourRunning, useActiveTourId } from './engine/tourStore';
export { useOnboardingActions, useIsWelcomeOpen, useIsHelpOpen } from './store/onboardingStore';
export {
  useSystemOnboarding,
  useUpdateSystemOnboarding,
  useResetSystemOnboarding,
  useTenantOnboardingPolicy,
  useUpdateTenantOnboardingPolicy,
  onboardingKeys,
} from './api/onboardingHooks';
export type {
  OnboardingTrack,
  OnboardingStatus,
  SystemOnboardingState,
  TenantOnboardingPolicy,
  UpdateSystemOnboardingRequest,
} from './types/onboarding.types';
export type { TourDefinition, TourStep } from './engine/types';
