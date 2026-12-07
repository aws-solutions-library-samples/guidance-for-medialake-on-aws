/**
 * EventPackageNotice — says when the package a connector's events need is not installed,
 * or one of its pipelines is gone, with an action that opens the package in the templates
 * catalog.
 *
 * Shown on the connector page and in the connector wizard for a type whose version
 * declares `publish_events`. It never blocks: a connector without the package still
 * registers its sources' assets and publishes its events; nothing processes them.
 */

import { Link } from '@tanstack/react-router';
import { AlertTriangle, PackagePlus } from 'lucide-react';
import { useI18n } from '@/i18n';
import type { EventPackage } from '../config/eventPackages';
import type { EventPackageState } from '../api/eventPackage';

export interface EventPackageNoticeProps {
  pkg: EventPackage;
  state: EventPackageState;
}

const actionClass =
  'inline-flex shrink-0 items-center gap-1 rounded-md border border-warning/40 px-2 py-1 text-xs font-medium text-warning hover:bg-warning/15 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary';

function PackageLink({ pkg, label }: { pkg: EventPackage; label: string }) {
  return (
    <Link
      to={'/workflows/templates/$entryId' as string}
      params={{ entryId: pkg.packageId } as never}
      search={{ plane: 'package' } as never}
      className={actionClass}
      data-testid="event-package-action"
    >
      <PackagePlus className="h-3.5 w-3.5" aria-hidden="true" />
      {label}
    </Link>
  );
}

export function EventPackageNotice({ pkg, state }: EventPackageNoticeProps) {
  const { t } = useI18n(['settings']);
  if (state.kind === 'not_installed') {
    return (
      <div
        role="status"
        className="flex items-start gap-2 rounded-lg border border-warning/40 bg-warning/10 p-3"
        data-testid="event-package-not-installed"
      >
        <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-warning" aria-hidden="true" />
        <p className="min-w-0 flex-1 text-sm text-text">
          {t('CONNECTORS.TAMS_PACKAGE.NOT_INSTALLED')}
        </p>
        <PackageLink pkg={pkg} label={t('CONNECTORS.TAMS_PACKAGE.INSTALL')} />
      </div>
    );
  }
  if (state.kind !== 'installed' || state.missing.length === 0) return null;
  return (
    <div className="space-y-2" data-testid="event-package-pipeline-missing">
      {state.missing.map((pipeline) => (
        <div
          key={pipeline.resourceRef}
          role="status"
          className="flex items-start gap-2 rounded-lg border border-warning/40 bg-warning/10 p-3"
        >
          <AlertTriangle className="mt-0.5 h-4 w-4 shrink-0 text-warning" aria-hidden="true" />
          <p className="min-w-0 flex-1 text-sm text-text">
            {t('CONNECTORS.TAMS_PACKAGE.PIPELINE_MISSING', { pipeline: pipeline.name })}
          </p>
          <PackageLink pkg={pkg} label={t('CONNECTORS.TAMS_PACKAGE.REINSTALL')} />
        </div>
      ))}
    </div>
  );
}
