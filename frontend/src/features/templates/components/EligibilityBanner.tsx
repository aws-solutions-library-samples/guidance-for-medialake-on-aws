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
 */
import { AlertTriangle, CheckCircle2 } from 'lucide-react';

import { useI18n } from '@/i18n';
import { toKeySegment } from '@/i18n/keySegment';

import { tierGlyphColor, tierStyle } from '../config/statusTiers';
import type { EntryEligibility } from '../types';

interface EligibilityBannerProps {
  eligibility: EntryEligibility;
}

export function EligibilityBanner({ eligibility }: EligibilityBannerProps) {
  const { t } = useI18n('templates');

  const blocked = !eligibility.importable;
  const tier = blocked ? 'warning' : 'success';
  const Glyph = blocked ? AlertTriangle : CheckCircle2;

  const gateLabel = eligibility.gate
    ? t(`templates:ELIGIBILITY.GATE.${toKeySegment(eligibility.gate)}`, {
        defaultValue: eligibility.gate,
      })
    : null;

  return (
    <div
      // `status`, not `alert`: this renders on load as part of the page rather
      // than interrupting, and an alert would preempt the heading a user has just
      // been moved to.
      role="status"
      data-eligibility={blocked ? 'blocked' : 'eligible'}
      className="flex items-start gap-2 rounded-xl border px-3 py-2 text-sm"
      style={tierStyle(tier, 'banner')}
    >
      <Glyph
        aria-hidden="true"
        className="mt-0.5 size-4 shrink-0"
        style={{ color: tierGlyphColor(tier) }}
      />
      <div className="space-y-0.5">
        <p className="font-semibold">
          {blocked
            ? t('templates:ELIGIBILITY.BLOCKED_TITLE', { gate: gateLabel ?? '' })
            : t('templates:ELIGIBILITY.ELIGIBLE_TITLE')}
        </p>
        {blocked && eligibility.reason ? (
          // Server text, shown as-is. Paraphrasing it here would put the
          // specifics one edit away from disagreeing with the import refusal.
          <p className="text-text-secondary">{eligibility.reason}</p>
        ) : (
          <p className="text-text-secondary">{t('templates:ELIGIBILITY.ELIGIBLE_BODY')}</p>
        )}
      </div>
    </div>
  );
}
