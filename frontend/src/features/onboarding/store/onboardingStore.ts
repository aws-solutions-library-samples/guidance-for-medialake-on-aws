/**
 * Onboarding UI store (Zustand) — transient shell state for onboarding surfaces:
 * the welcome dialog, the help panel, and a request to bring the getting-started
 * checklist into view. Durable progress lives in me/settings, not here; the
 * running tour lives in engine/tourStore.
 *
 * Project convention: the store is never exported — only atomic selector hooks
 * and a single `useOnboardingActions` hook.
 */

import { create } from 'zustand';

interface OnboardingState {
  welcomeOpen: boolean;
  helpOpen: boolean;
  /** The "all tours" dialog. */
  toursOpen: boolean;
  /** Whether the first-login auto-trigger has been evaluated this session. */
  autoEvaluated: boolean;
  actions: OnboardingActions;
}

interface OnboardingActions {
  openWelcome: () => void;
  closeWelcome: () => void;
  openHelp: () => void;
  closeHelp: () => void;
  toggleHelp: () => void;
  openTours: () => void;
  closeTours: () => void;
  /** Mark that the session's first-login auto-trigger has run (idempotent). */
  markAutoEvaluated: () => void;
  /** Reset transient state (e.g. on sign-out). */
  reset: () => void;
}

const useOnboardingStoreInternal = create<OnboardingState>()((set) => ({
  welcomeOpen: false,
  helpOpen: false,
  toursOpen: false,
  autoEvaluated: false,
  actions: {
    openWelcome: () => set({ welcomeOpen: true, helpOpen: false }),
    closeWelcome: () => set({ welcomeOpen: false }),
    openHelp: () => set({ helpOpen: true }),
    closeHelp: () => set({ helpOpen: false }),
    toggleHelp: () => set((s) => ({ helpOpen: !s.helpOpen })),
    openTours: () => set({ toursOpen: true, helpOpen: false }),
    closeTours: () => set({ toursOpen: false }),
    markAutoEvaluated: () => set({ autoEvaluated: true }),
    reset: () =>
      set({
        welcomeOpen: false,
        helpOpen: false,
        toursOpen: false,
        autoEvaluated: false,
      }),
  },
}));

export const useIsWelcomeOpen = () => useOnboardingStoreInternal((s) => s.welcomeOpen);
export const useIsHelpOpen = () => useOnboardingStoreInternal((s) => s.helpOpen);
export const useIsToursOpen = () => useOnboardingStoreInternal((s) => s.toursOpen);
export const useOnboardingAutoEvaluated = () => useOnboardingStoreInternal((s) => s.autoEvaluated);
export const useOnboardingActions = () => useOnboardingStoreInternal((s) => s.actions);
