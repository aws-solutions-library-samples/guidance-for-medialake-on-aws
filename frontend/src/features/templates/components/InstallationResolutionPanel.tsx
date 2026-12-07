/**
 * What an install will do with each shared resource — the preview's commitment.
 *
 * A catalog resource exists once per tenant, so installing a package can **create** a
 * resource, **adopt** the copy another installed entry already runs, **upgrade** that
 * copy to a version every installation using it accepts, or be **blocked**. A blocker
 * names the installation whose declared range is in the way and the release of it that
 * would clear it. Every value here is rendered as the server
 * computed it; nothing is re-derived.
 */
import { surfaceClasses } from '@/config/surface';
import { useI18n } from '@/i18n';

import { tierStyle, type StatusTier } from '../config/statusTiers';
import type { InstallationPlanSummary, ResolutionAction, ResourceResolution } from '../types';

const ACTION_TIERS: Record<ResolutionAction, StatusTier> = {
  create: 'neutral',
  adopt: 'success',
  upgrade: 'warning',
  release: 'neutral',
  blocked: 'danger',
};

export interface InstallationResolutionPanelProps {
  summary: InstallationPlanSummary;
}

export function InstallationResolutionPanel({ summary }: InstallationResolutionPanelProps) {
  const { t } = useI18n('templates');
  const rows = summary.resolution.resources;
  const blocked = rows.filter((row) => row.action === 'blocked');
  // Rows a reader needs to see: anything that is not a plain create. A first install of
  // an entry nothing shares is all creates, and listing them twice (the plan table above
  // already does) would bury the one fact that matters — that nothing is shared.
  const shared = rows.filter((row) => row.action !== 'create');

  if (shared.length === 0) {
    return null;
  }

  return (
    <section
      className={surfaceClasses('card')}
      aria-labelledby="installation-resolution-title"
      role={blocked.length ? 'alert' : undefined}
    >
      <header className="border-b border-[var(--surface-border)] px-4 py-3">
        <h2 id="installation-resolution-title" className="text-text text-sm font-semibold">
          {blocked.length
            ? t('INSTALLATION.BLOCKED_TITLE', { amount: blocked.length })
            : t('INSTALLATION.SHARED_TITLE', { amount: shared.length })}
        </h2>
        <p className="text-text-secondary mt-0.5 text-xs">{t('INSTALLATION.SHARED_HINT')}</p>
      </header>
      <ul className="divide-y divide-[var(--surface-border)]">
        {shared.map((row) => (
          <ResolutionRow key={row.resourceKey} row={row} />
        ))}
      </ul>
    </section>
  );
}

function ResolutionRow({ row }: { row: ResourceResolution }) {
  const { t } = useI18n('templates');
  const others = row.impacts.filter((impact) => impact.logicalId !== row.logicalId);

  return (
    <li className="flex flex-col gap-1 px-4 py-3" data-action={row.action}>
      <div className="flex flex-wrap items-center gap-2">
        <span
          className="inline-flex items-center rounded-full border px-2 py-0.5 text-[11px] font-medium"
          style={tierStyle(ACTION_TIERS[row.action] ?? 'neutral', 'pill')}
        >
          {t(`INSTALLATION.ACTION.${row.action.toUpperCase()}`, { defaultValue: row.action })}
        </span>
        <span className="font-mono text-xs">{row.resourceRef}</span>
        <span className="text-text-secondary text-xs tabular-nums">
          {row.action === 'upgrade'
            ? `${row.fromVersion ?? ''} → ${row.toVersion ?? ''}`
            : (row.toVersion ?? row.fromVersion ?? '')}
        </span>
      </div>

      {row.blocker && (
        <div className="flex flex-col gap-1 text-xs" style={{ color: 'var(--tier-danger-ink)' }}>
          <p>{row.blocker.message}</p>
          {row.blocker.remedies.length > 0 && (
            <ul className="list-disc pl-5">
              {row.blocker.remedies.map((remedy) => (
                <li key={remedy.installation}>
                  {remedy.upgradeTo
                    ? t('INSTALLATION.REMEDY_UPGRADE', {
                        installation: remedy.installation,
                        version: remedy.upgradeTo,
                      })
                    : t('INSTALLATION.REMEDY_NONE', { installation: remedy.installation })}
                </li>
              ))}
            </ul>
          )}
        </div>
      )}

      {!row.blocker && others.length > 0 && (
        <ul className="text-text-secondary text-xs">
          {others.map((impact) => (
            <li key={impact.installation}>
              {t(
                impact.compatibility === 'pinned'
                  ? 'INSTALLATION.ALSO_USED_PINNED'
                  : 'INSTALLATION.ALSO_USED_DECLARED',
                { installation: impact.installation, range: impact.declaredRange }
              )}
            </li>
          ))}
        </ul>
      )}

      {row.revive && <p className="text-text-secondary text-xs">{t('INSTALLATION.REVIVE')}</p>}

      {row.heldBackBy.length > 0 && (
        <p className="text-xs" style={{ color: 'var(--tier-warning-ink)' }}>
          {t('INSTALLATION.HELD_BACK', { installations: row.heldBackBy.join(', ') })}
        </p>
      )}
    </li>
  );
}
