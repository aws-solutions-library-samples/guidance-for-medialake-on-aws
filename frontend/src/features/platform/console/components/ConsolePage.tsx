/**
 * ConsolePage — the platform service console.
 *
 * Replaces `ServiceHealthPage`, which mixed two unrelated jobs behind one tab bar: an
 * ops dashboard and a pair of free-form query shells. They are separated now because
 * they need different privileges, not merely because they are different screens —
 * running arbitrary OpenSearch and Neptune queries is a far larger grant than reading
 * health, and while they shared a page they necessarily shared a scope.
 *
 * What is left here is the console: preset diagnostics and a query box per service,
 * with that service's own health shown inline for context.
 */

import { useState } from 'react';
import { useI18n } from '@/i18n';
import { Badge, Surface, ToggleButton, ToggleButtonGroup } from '@/shared/components/ui/primitives';
import { BandBadge } from '@/features/platform/observability';
import { useServiceHealth } from '../api';
import type { ServiceId } from '../types';
import { CommandConsole } from './CommandConsole';
import { KnnStatsPanel } from './KnnStatsPanel';
import { PresetToolsPanel } from './PresetToolsPanel';
import { S3VectorsPanel } from './S3VectorsPanel';

const SERVICES: ServiceId[] = ['opensearch', 'neptune', 's3vectors'];

export function ConsolePage() {
  const { t } = useI18n('settings');
  const [service, setService] = useState<ServiceId>('opensearch');

  return (
    <div className="mx-auto max-w-screen-2xl space-y-6 px-6 py-6">
      <Surface variant="panel">
        <Surface.Header>
          <h1 className="text-2xl font-semibold text-text">{t('SERVICE_CONSOLE.TITLE')}</h1>
          <p className="mt-1 text-sm text-text-secondary">{t('SERVICE_CONSOLE.DESC')}</p>
          {/* Where health actually lives now, so this page does not have to pretend
              to be a dashboard in order to be a useful starting point. */}
          <p className="mt-1 text-xs text-text-secondary">{t('SERVICE_CONSOLE.HEALTH_HINT')}</p>
        </Surface.Header>
        <Surface.Body>
          {/* ToggleButton so selection is real component state announced by React
              Aria, not a colour variant with a hand-rolled aria-pressed. */}
          <div role="group" aria-label={t('SERVICE_CONSOLE.SERVICE_PICKER')}>
            <ToggleButtonGroup>
              {SERVICES.map((candidate) => (
                <ToggleButton
                  key={candidate}
                  size="sm"
                  isSelected={service === candidate}
                  onChange={(selected) => {
                    if (selected) setService(candidate);
                  }}
                >
                  {t(`SERVICE_CONSOLE.SERVICE.${candidate.toUpperCase()}`)}
                </ToggleButton>
              ))}
            </ToggleButtonGroup>
          </div>
        </Surface.Body>
      </Surface>

      <ServiceHealthStrip service={service} />
      <PresetToolsPanel service={service} />
      {/* The vector/k-NN plane, OpenSearch-only: a visualized read of graph memory,
          cache hit ratio and the vec-osm-* index corpus, on top of the raw presets
          above. Neptune has no k-NN equivalent, so it does not render here. */}
      {service === 'opensearch' && <KnnStatsPanel />}
      {/* S3 Vectors gets a structured index browser and a query-by-key form instead
          of a free-form shell: its console is a closed set of read operations, so
          there is no command to compose and nothing to guard. Rendering
          CommandConsole here would show the Neptune openCypher box, which would be
          wrong in every respect. */}
      {service === 's3vectors' ? <S3VectorsPanel /> : <CommandConsole service={service} />}
    </div>
  );
}

/**
 * A one-line health readout, not a card grid.
 *
 * Deliberately small. Its only job is to stop a red cluster from being diagnosed as a
 * broken query, and a full dashboard here would recreate exactly the conflation this
 * split undid.
 */
function ServiceHealthStrip({ service }: { service: ServiceId }) {
  const { t } = useI18n('settings');
  const { data, isLoading, isError } = useServiceHealth(service);

  if (isLoading) return null;

  if (isError || !data) {
    return <p className="text-sm text-text-secondary">{t('SERVICE_CONSOLE.HEALTH_UNAVAILABLE')}</p>;
  }

  return (
    <div className="flex flex-wrap items-center gap-3 text-sm">
      {/* The shared band badge, not a re-implemented chip: two surfaces painting
          `degraded` from separate markup is how they drift, and BandBadge already
          resolves aliases so an unrecognised value renders as `unknown`. */}
      <BandBadge band={data.band} showDot />
      <span className="text-text">{data.name || service}</span>
      {/* The raw upstream word alongside the normalised band: `yellow` from an
          OpenSearch cluster means something specific that `degraded` flattens. */}
      {data.rawStatus && (
        <Badge variant="default">
          <span className="font-mono text-xs">{data.rawStatus}</span>
        </Badge>
      )}
      {data.error && <span className="text-danger">{data.error}</span>}
    </div>
  );
}
