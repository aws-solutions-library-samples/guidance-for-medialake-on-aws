/**
 * SelfTestPanel — an operator-triggered deep dependency check for one domain.
 *
 * Explicitly a button, never fired on page load. Two reasons, both load-bearing:
 * the check makes real calls into the domain's dependencies so it costs something
 * every time, and an auto-firing version on a page showing 23 domains would be a
 * load generator pointed at the whole platform.
 *
 * It is also the only thing on this surface that can tell an idle domain from a
 * broken deploy. CloudWatch cannot: a Lambda with zero invocations and zero errors
 * looks identical either way, which is why the timeline paints it grey rather than
 * green and why this button exists to resolve the grey.
 */

import { PlayCircle } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button, Spinner, Surface } from '@/shared/components/ui/primitives';
import { formatMilliseconds } from '@/shared/utils/format';
import { useRunSelfTest } from '../api';
import { checkLabel } from '../utils/labels';
import { BandBadge } from './BandBadge';

export interface SelfTestPanelProps {
  domain: string;
}

export function SelfTestPanel({ domain }: SelfTestPanelProps) {
  const { t } = useI18n('settings');
  const selfTest = useRunSelfTest();
  const result = selfTest.data;

  return (
    <Surface variant="card">
      <Surface.Header>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <h3 className="text-sm font-medium text-text">
            {t('PLATFORM_OBSERVABILITY.SELFTEST.TITLE')}
          </h3>
          <Button
            size="sm"
            variant="outline"
            isDisabled={selfTest.isPending}
            onPress={() => selfTest.mutate({ domain })}
          >
            {selfTest.isPending ? <Spinner size="sm" /> : <PlayCircle className="mr-1.5 h-4 w-4" />}
            {selfTest.isPending
              ? t('PLATFORM_OBSERVABILITY.SELFTEST.RUNNING')
              : t('PLATFORM_OBSERVABILITY.SELFTEST.RUN')}
          </Button>
        </div>
        <p className="mt-1 text-xs text-text-secondary">
          {t('PLATFORM_OBSERVABILITY.SELFTEST.DESC')}
        </p>
      </Surface.Header>

      <Surface.Body>
        {selfTest.isError ? (
          <p className="text-sm text-danger">{t('PLATFORM_OBSERVABILITY.SELFTEST.FAILED')}</p>
        ) : !result ? (
          <p className="text-sm text-text-secondary">{t('PLATFORM_OBSERVABILITY.SELFTEST.IDLE')}</p>
        ) : (
          <div className="space-y-3">
            <div className="flex flex-wrap items-center gap-3 text-sm">
              <BandBadge band={result.band} showDot />
              <span className="text-text-secondary">
                {t('PLATFORM_OBSERVABILITY.SELFTEST.LATENCY', {
                  ms: formatMilliseconds(result.latencyMs),
                })}
              </span>
              {result.coldStart && (
                <span className="text-text-secondary">
                  {t('PLATFORM_OBSERVABILITY.SELFTEST.COLD_START')}
                </span>
              )}
              {result.buildVersion && (
                <span className="font-mono text-xs text-text-secondary">{result.buildVersion}</span>
              )}
            </div>

            {/* A reason means the test could not complete — most often that the
                domain has no health endpoint yet. Saying so is the honest answer;
                showing an empty check list would imply everything passed. */}
            {result.reason && (
              <p className="rounded-md bg-status-neutral-bg px-3 py-2 text-sm text-status-neutral-text">
                {result.reason}
              </p>
            )}

            {result.checks.length > 0 && (
              <ul className="divide-y divide-surface-border">
                {result.checks.map((check) => (
                  <li key={check.id} className="flex flex-wrap items-center gap-3 py-2 text-sm">
                    <BandBadge band={check.band} />
                    <span className="text-xs text-text" title={check.id}>
                      {checkLabel(t, check.id)}
                    </span>
                    {check.latencyMs !== undefined && (
                      <span className="tabular-nums text-text-secondary">
                        {t('PLATFORM_OBSERVABILITY.SELFTEST.LATENCY', {
                          ms: formatMilliseconds(check.latencyMs),
                        })}
                      </span>
                    )}
                    {check.error && <span className="text-danger">{check.error}</span>}
                  </li>
                ))}
              </ul>
            )}
          </div>
        )}
      </Surface.Body>
    </Surface>
  );
}
