/**
 * OnboardingHost — decides when onboarding surfaces appear on their own.
 *
 *  - The welcome dialog: once per user per tenant, on the dashboard, when the
 *    org-wide switch is on and the user is not mid-typing.
 *  - The first-visit tour offer: a small, non-blocking card the first time the
 *    user opens a section that has a tour (once per tour, ever).
 *
 * Three switches can turn the UNINVITED surfaces off, any one of them sufficing:
 * the platform-wide one (`config/onboarding.enabled`), the tenant's own policy
 * (`config/onboarding/tenant`), and the user's own `promptsDisabled`. Tours, the
 * Setup page and the guide stay reachable on request regardless. Nothing here
 * starts a tour without the user choosing to.
 */

import { useEffect, useRef, useState } from 'react';
import { useLocation, useNavigate } from '@tanstack/react-router';
import { Compass, X } from 'lucide-react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { Button } from '@/shared/components/ui/primitives';
import { surfaceClasses } from '@/config/surface';
import { useSystemOnboarding, useTenantOnboardingPolicy } from '../api/onboardingHooks';
import { useOnboardingSettings, useOnboardingWriter } from '../persistence/onboardingProgress';
import { toursForPath, tourNeedsDoing, useTourAudience } from '../registry/registry';
import { useTourControls } from '../engine/useTourControls';
import { useIsTourRunning } from '../engine/tourStore';
import { isTextEntryFocused } from '../engine/dom';
import {
  useIsWelcomeOpen,
  useOnboardingActions,
  useOnboardingAutoEvaluated,
} from '../store/onboardingStore';
import { WelcomeModal } from './WelcomeModal';
import { tourKey, type TourDefinition } from '../engine/types';

const DASHBOARD_PATH = '/';

export function OnboardingHost() {
  const pathname = useLocation({ select: (l) => l.pathname });
  const navigate = useNavigate();
  const welcomeOpen = useIsWelcomeOpen();
  const autoEvaluated = useOnboardingAutoEvaluated();
  const { openWelcome, closeWelcome, markAutoEvaluated } = useOnboardingActions();
  const ctx = useTourAudience();
  const { onboarding, isLoading } = useOnboardingSettings();
  const systemQuery = useSystemOnboarding();
  const tenantPolicy = useTenantOnboardingPolicy();
  const { markWelcomeSeen } = useOnboardingWriter();
  const { start } = useTourControls();
  const running = useIsTourRunning();

  // Bumped when a focused text field blurs, so a deferred trigger re-evaluates.
  const [deferrals, setDeferrals] = useState(0);

  const enabled =
    (systemQuery.data?.enabled ?? true) &&
    (tenantPolicy.data?.enabled ?? true) &&
    !onboarding?.promptsDisabled;
  const settled = !isLoading && !systemQuery.isLoading && !tenantPolicy.isLoading && !!onboarding;
  const isAdmin = ctx.isTenantAdmin || ctx.isPlatformAdmin;
  const welcomeSeen = !!onboarding?.welcomeSeenAt;

  // ---- first-login welcome (once per session evaluation) ----
  useEffect(() => {
    if (autoEvaluated || pathname !== DASHBOARD_PATH || !settled) return;
    if (!enabled || welcomeSeen) {
      markAutoEvaluated();
      return;
    }
    // Opening a dialog while the user types into the global search would trap
    // focus and swallow their text — wait for the field to blur.
    if (isTextEntryFocused()) {
      const active = document.activeElement as HTMLElement;
      const onFocusOut = () => setDeferrals((n) => n + 1);
      active.addEventListener('focusout', onFocusOut, { once: true });
      return () => active.removeEventListener('focusout', onFocusOut);
    }
    openWelcome();
    markAutoEvaluated();
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [autoEvaluated, deferrals, pathname, settled, enabled, welcomeSeen]);

  const answerWelcome = () => {
    closeWelcome();
    markWelcomeSeen();
  };

  // ---- first-visit offer for a section tour ----
  const offer: TourDefinition | undefined =
    onboarding && settled && enabled && !running && !welcomeOpen && welcomeSeen
      ? toursForPath(pathname, ctx).find(
          (tour) =>
            tour.offerOnFirstVisit &&
            !onboarding.offered?.[tour.id] &&
            tourNeedsDoing(tour, onboarding.tours?.[tour.id])
        )
      : undefined;

  return (
    <>
      {welcomeOpen && (
        <WelcomeModal
          isAdmin={isAdmin}
          onClose={answerWelcome}
          onStartTour={() => {
            answerWelcome();
            // Let the dialog unmount (and return focus) before the overlay mounts.
            requestAnimationFrame(() => start('basics'));
          }}
          onSetUp={() => {
            answerWelcome();
            void navigate({ to: '/help/setup' as '/' });
          }}
        />
      )}
      {offer && <SectionTourOffer key={offer.id} tour={offer} />}
    </>
  );
}

/** Bottom-right card: "New to Assets? Take the 1-minute tour." Shown once per tour. */
function SectionTourOffer({ tour }: { tour: TourDefinition }) {
  const { t } = useI18n('onboarding');
  const { start } = useTourControls();
  const { markOffered, saveTour } = useOnboardingWriter();

  // Wait a beat so the page settles before anything slides in over it.
  const [visible, setVisible] = useState(false);
  useEffect(() => {
    const id = window.setTimeout(() => setVisible(true), 1200);
    return () => window.clearTimeout(id);
  }, []);

  // A click anywhere else is "not now": the card goes away and is not offered
  // again for this tour (it stays in the Tours list). Listened on pointerdown in
  // the capture phase so the click still reaches whatever the user was aiming at,
  // and only once the card is on screen, so the click that caused the page change
  // cannot dismiss a card that has not appeared yet.
  const cardRef = useRef<HTMLElement | null>(null);
  useEffect(() => {
    if (!visible) return;
    const onPointerDown = (e: PointerEvent) => {
      if (e.target instanceof Node && cardRef.current?.contains(e.target)) return;
      markOffered(tour.id);
    };
    document.addEventListener('pointerdown', onPointerDown, true);
    return () => document.removeEventListener('pointerdown', onPointerDown, true);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [visible, tour.id]);
  if (!visible) return null;

  const title = t(tourKey(tour.id, 'TITLE'));
  return (
    <aside
      ref={cardRef}
      aria-label={t('OFFER.LABEL', { tour: title })}
      data-testid="section-tour-offer"
      className={clsx(
        surfaceClasses('modal'),
        // Stacked above the floating help button, which owns the corner itself.
        'fixed bottom-20 right-6 z-40 w-[min(20rem,calc(100vw-3rem))] p-4 animate-in fade-in slide-in-from-bottom-2'
      )}
    >
      <div className="flex items-start gap-3">
        <Compass className="mt-0.5 h-5 w-5 shrink-0 text-primary" aria-hidden="true" />
        <div className="min-w-0 flex-1">
          <p className="text-sm font-semibold text-text">{t('OFFER.TITLE', { tour: title })}</p>
          <p className="mt-0.5 text-sm text-text-secondary">{t(tourKey(tour.id, 'DESC'))}</p>
        </div>
        <button
          type="button"
          aria-label={t('OFFER.DISMISS')}
          onClick={() => markOffered(tour.id)}
          className="-m-1 rounded p-1 text-text-secondary hover:text-text focus-visible:outline focus-visible:outline-2 focus-visible:outline-primary"
        >
          <X className="h-4 w-4" aria-hidden="true" />
        </button>
      </div>
      <div className="mt-3 flex justify-end gap-2">
        <Button
          variant="ghost"
          size="sm"
          onPress={() => {
            markOffered(tour.id);
            saveTour(tour.id, { status: 'dismissed', version: tour.version });
          }}
        >
          {t('OFFER.NO_THANKS')}
        </Button>
        <Button
          variant="primary"
          size="sm"
          onPress={() => {
            markOffered(tour.id);
            start(tour.id);
          }}
        >
          {t('OFFER.START', { minutes: tour.minutes })}
        </Button>
      </div>
    </aside>
  );
}
