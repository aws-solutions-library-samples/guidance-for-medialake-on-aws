/**
 * RunLegend — what the unusual outcomes on this run's canvas mean.
 *
 * Every outcome already carries a text tag on its node, so nothing here is
 * needed to READ the graph. It is for the question the tags raise: "stopped" is
 * not "failed" — what is it? Collapsed by default and absent for a clean run.
 */

import type { CSSProperties } from 'react';
import { HelpCircle } from 'lucide-react';
import { StatusPill } from '@/features/pipelines';
import { surfaceClasses } from '@/config/surface';
import { useI18n } from '@/i18n';
import { legendEntries } from '../utils/runLegend';

export interface RunLegendProps {
  /** The recorded status of every step in the run. */
  statuses: Iterable<string | undefined>;
  /** Placement override, e.g. to sit above the page's assistant box. */
  style?: CSSProperties;
}

export function RunLegend({ statuses, style }: RunLegendProps) {
  const { t } = useI18n('workflows');
  const entries = legendEntries(statuses);
  if (entries.length === 0) return null;

  return (
    <details
      className={[
        surfaceClasses('raised', { rounded: 'md' }),
        // `right-20`, not `right-3`: the app's Help button is fixed in the bottom
        // right corner of every page, and the legend sat underneath it.
        'absolute bottom-3 right-20 z-20 w-72 px-3 py-1.5 text-xs',
      ].join(' ')}
      style={style}
      data-testid="run-legend"
    >
      <summary className="flex cursor-pointer list-none items-center gap-1.5 text-text-secondary hover:text-text">
        <HelpCircle size={13} aria-hidden="true" />
        {t('CANVAS.EXECUTION.LEGEND.TITLE')}
      </summary>
      <ul className="mt-2 space-y-2">
        {entries.map((entry) => (
          <li key={entry.status} className="space-y-0.5" data-testid="run-legend-entry">
            <StatusPill status={entry.status as never} />
            <p className="text-text-secondary">
              {t(`CANVAS.EXECUTION.LEGEND.${entry.meaningKey}`)}
            </p>
          </li>
        ))}
      </ul>
    </details>
  );
}
