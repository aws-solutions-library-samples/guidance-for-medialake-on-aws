/**
 * The eligibility banner — the server's answer, rendered.
 *
 * The tenant must learn about a region / capability / required-service
 * / platform-version block **before** attempting an import. The
 * answer must come from the server, so this component decides nothing: it labels the
 * gate the server named and repeats the server's reason verbatim.
 *
 * Naming the gate *and* showing the reason is deliberate. The gate is what can be
 * translated ("Region"); the reason carries the specifics ("region 'us-east-1' is
 * not in ['eu-west-1']") that make the message actionable. Showing only a
 * translated gate would be a category, not an answer.
 *
 * ``held`` is the one thing the caller adds: the tenant is eligible, but something the
 * page shows below (a model this import cannot install, a shared resource that blocks
 * the install) stops it running. "Nothing blocks an import" would then contradict the
 * panel that says it cannot run, so the banner says it is held and points down.
 */
import { AlertTriangle, CheckCircle2 } from 'lucide-react';

import { useI18n } from '@/i18n';
import { toKeySegment } from '@/i18n/keySegment';

import { tierGlyphColor, tierStyle } from '../config/statusTiers';
import type { EntryEligibility } from '../types';

interface EligibilityBannerProps {
  eligibility: EntryEligibility;
  /** Eligible, but a blocker shown elsewhere on the page stops the import running. */
  held?: boolean;
}

export function EligibilityBanner({ eligibility, held = false }: EligibilityBannerProps) {
  const { t } = useI18n('templates');

  const blocked = !eligibility.importable;
  const isHeld = !blocked && held;
  const tier = blocked || isHeld ? 'warning' : 'success';
  const Glyph = blocked || isHeld ? AlertTriangle : CheckCircle2;

  const gateLabel = eligibility.gate
    ? t(`templates:ELIGIBILITY.GATE.${toKeySegment(eligibility.gate)}`, {
        defaultValue: eligibility.gate,
      })
    : null;

  const title = blocked
    ? t('templates:ELIGIBILITY.BLOCKED_TITLE', { gate: gateLabel ?? '' })
    : isHeld
      ? t('templates:ELIGIBILITY.HELD_TITLE')
      : t('templates:ELIGIBILITY.ELIGIBLE_TITLE');

  return (
    <div
      // `status`, not `alert`: this renders on load as part of the page rather
      // than interrupting, and an alert would preempt the heading a user has just
      // been moved to.
      role="status"
      data-eligibility={blocked ? 'blocked' : isHeld ? 'held' : 'eligible'}
      className="flex items-start gap-2 rounded-xl border px-3 py-2 text-sm"
      style={tierStyle(tier, 'banner')}
    >
      <Glyph
        aria-hidden="true"
        className="mt-0.5 size-4 shrink-0"
        style={{ color: tierGlyphColor(tier) }}
      />
      <div className="space-y-0.5">
        <p className="font-semibold">{title}</p>
        {blocked && eligibility.reason ? (
          // Server text, shown as-is. Paraphrasing it here would put the
          // specifics one edit away from disagreeing with the import refusal.
          <p className="text-text-secondary">{eligibility.reason}</p>
        ) : (
          <p className="text-text-secondary">
            {isHeld
              ? t('templates:ELIGIBILITY.HELD_BODY')
              : t('templates:ELIGIBILITY.ELIGIBLE_BODY')}
          </p>
        )}
      </div>
    </div>
  );
}
