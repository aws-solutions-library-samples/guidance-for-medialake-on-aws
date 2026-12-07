/**
 * DomainDetailPanel — everything known about one domain, brushed to one window.
 *
 * The drill-down target from a timeline segment. It deliberately puts the *issues*
 * first: a band tells you something is wrong, and the issue list is the only thing
 * that says what measurement crossed which threshold. "degraded" without a number is
 * not actionable, which is why the backend attaches a message naming both.
 */

import { useMemo } from 'react';
import { useI18n } from '@/i18n';
import { Spinner, Surface } from '@/shared/components/ui/primitives';
import { BAND_COLOR_TOKENS, resolveBand } from '@/shared/types/health';
import { useDomainHealth, useManagedQueues } from '../api';
import type { ObservabilitySpan } from '../types';
import {
  alarmsUrl,
  logsInsightsUrl,
  queueUrl,
  stacksUrl,
  traceMapUrl,
  type ConsoleLinkContext,
} from '../utils/awsConsoleLinks';
import { domainLabel, issueTypeLabel } from '../utils/labels';
import { BandBadge } from './BandBadge';
import { DlqInbox } from './DlqInbox';
import { ExternalDiagnostics, type ExternalTarget } from './ExternalDiagnostics';
import { MetricPanel } from './MetricPanel';
import { ObservedAt } from './ObservedAt';
import { QueueTable } from './QueueTable';
import { SelfTestPanel } from './SelfTestPanel';

export interface DomainDetailPanelProps {
  domain: string;
  window: ObservabilitySpan;
  /** AWS context for the external links. Absent in local development. */
  accountId?: string;
  region?: string;
  namePrefix?: string;
}

export function DomainDetailPanel({
  domain,
  window,
  accountId,
  region,
  namePrefix,
}: DomainDetailPanelProps) {
  const { t } = useI18n('settings');
  const { data, isLoading, isError } = useDomainHealth(domain, window);
  // Live depths come from the queue inventory, not the domain payload: the domain
  // payload lists the queues it attributes to this service but carries no depth,
  // in-flight or age, so the table rendered "unavailable" in every cell. Shared
  // query with the platform page's queue table, so this costs nothing extra there.
  const liveQueues = useManagedQueues();
  const domainQueues = useMemo(() => {
    const live = liveQueues.data?.queues.filter((queue) => queue.domain === domain);
    return live && live.length > 0 ? live : (data?.queues ?? []);
  }, [liveQueues.data, data, domain]);

  const externalTargets = useMemo<ExternalTarget[]>(() => {
    if (!region || !namePrefix) return [];
    const context: ConsoleLinkContext = {
      region,
      namePrefix,
      start: data?.segments[0]?.start,
      end: data?.observedAt,
    };
    // Tool names through i18n. "CloudWatch Logs Insights" is a product name and
    // survives translation intact, but "alarms" / "trace map" / "stacks" are
    // descriptions, and hardcoding them here was the one place English shipped
    // regardless of the selected language.
    const targets: ExternalTarget[] = [
      {
        id: 'logs',
        tool: t('PLATFORM_OBSERVABILITY.EXTERNAL.TOOL_LOGS'),
        href: logsInsightsUrl(domain, context),
      },
      {
        id: 'alarms',
        tool: t('PLATFORM_OBSERVABILITY.EXTERNAL.TOOL_ALARMS'),
        href: alarmsUrl(context),
      },
      {
        id: 'xray',
        tool: t('PLATFORM_OBSERVABILITY.EXTERNAL.TOOL_XRAY'),
        href: traceMapUrl(context),
      },
      {
        id: 'stacks',
        tool: t('PLATFORM_OBSERVABILITY.EXTERNAL.TOOL_STACKS'),
        href: stacksUrl(context),
      },
    ];
    // One link per dead-letter queue: those are the ones somebody actually opens.
    for (const queue of data?.queues.filter((candidate) => candidate.role === 'dlq') ?? []) {
      targets.push({
        id: `queue-${queue.name}`,
        tool: t('PLATFORM_OBSERVABILITY.EXTERNAL.TOOL_QUEUE', { name: queue.name }),
        href: queueUrl(queue.arn, context),
      });
    }
    return targets;
  }, [region, namePrefix, domain, data, t]);

  if (isLoading) {
    return (
      <div className="flex justify-center py-10">
        <Spinner size="sm" />
      </div>
    );
  }

  if (isError || !data) {
    return (
      <p className="py-10 text-center text-sm text-danger">
        {t('PLATFORM_OBSERVABILITY.DOMAIN.LOAD_FAILED')}
      </p>
    );
  }

  return (
    <div className="space-y-4">
      <Surface variant="panel">
        <Surface.Header>
          <div className="flex flex-wrap items-center gap-3">
            <h2 className="text-base font-medium text-text" title={data.domain}>
              {domainLabel(t, data.domain)}
            </h2>
            <BandBadge band={data.band} showDot />
            {data.pendingFailures > 0 && (
              <span className="text-sm text-status-warning-text">
                {t('PLATFORM_OBSERVABILITY.DOMAIN.PENDING_FAILURES', {
                  count: data.pendingFailures,
                })}
              </span>
            )}
          </div>
        </Surface.Header>
        <Surface.Body>
          {data.issues.length === 0 ? (
            <p className="text-sm text-text-secondary">
              {t('PLATFORM_OBSERVABILITY.DOMAIN.NO_ISSUES')}
            </p>
          ) : (
            <ul className="space-y-2">
              {data.issues.map((issue) => (
                <li
                  key={`${issue.type}-${issue.message}`}
                  className="flex items-start gap-2 text-sm"
                >
                  <span
                    aria-hidden="true"
                    className="mt-1.5 inline-block h-2 w-2 shrink-0 rounded-full"
                    style={{ backgroundColor: BAND_COLOR_TOKENS[resolveBand(issue.band)] }}
                  />
                  <div>
                    <span className="text-text">{issue.message}</span>
                    {/* The friendly kind, with the machine key on hover for whoever
                        is grepping the composer's thresholds. */}
                    <span className="ml-2 text-xs text-text-secondary" title={issue.type}>
                      {issueTypeLabel(t, issue.type)}
                    </span>
                  </div>
                </li>
              ))}
            </ul>
          )}
          <ObservedAt at={data.observedAt} />
        </Surface.Body>
      </Surface>

      <div className="grid gap-4 lg:grid-cols-2">
        <MetricPanel
          title={t('PLATFORM_OBSERVABILITY.METRICS.TRAFFIC')}
          series={data.series}
          metrics={['invocations', 'errors']}
        />
        <MetricPanel
          title={t('PLATFORM_OBSERVABILITY.METRICS.LATENCY')}
          series={data.series}
          metrics={['durationP95']}
          unit="milliseconds"
        />
      </div>

      <QueueTable queues={domainQueues} showDomain={false} />

      <div className="grid gap-4 lg:grid-cols-2">
        <SelfTestPanel domain={domain} />
        <ExternalDiagnostics accountId={accountId} region={region} targets={externalTargets} />
      </div>

      <DlqInbox domain={domain} />
    </div>
  );
}
