/**
 * Onboarding feature types.
 *
 * Two tracks:
 * - `product`: the end-user "using Media Lake" walkthrough (every user). State
 *   lives per-user in the me/settings `onboarding` namespace.
 * - `system`: the platform-admin one-time system-setup walkthrough. State lives
 *   platform-wide in the config service (`/config/onboarding`).
 */

/** Which onboarding walkthrough is being shown. */
export type OnboardingTrack = 'product' | 'system';

/** Lifecycle status shared by both tracks. */
export type OnboardingStatus = 'pending' | 'completed' | 'dismissed';

/**
 * Platform-level system-setup onboarding state.
 * Mirrors the backend `SystemOnboardingResponse` (GET /config/onboarding).
 */
export interface SystemOnboardingState {
  status: OnboardingStatus | 'in_progress';
  completedSteps: string[];
  version: number;
  /** Org-wide kill switch — when false, no track auto-triggers. */
  enabled: boolean;
  completedBy?: string | null;
  completedAt?: string | null;
  updatedAt?: string | null;
}

/** This tenant's onboarding policy (GET/PUT /config/onboarding/tenant). */
export interface TenantOnboardingPolicy {
  /** When false, no user of the tenant is greeted or offered tours uninvited. */
  enabled: boolean;
  updatedBy?: string | null;
  updatedAt?: string | null;
}

/** Partial update payload for PATCH /config/onboarding. */
export interface UpdateSystemOnboardingRequest {
  status?: OnboardingStatus;
  completedSteps?: string[];
  version?: number;
  enabled?: boolean;
}
