/**
 * DebugConsole — the connector Debug Console shell.
 *
 * Composes the breaker-state header, the inline live-metrics strip, a single-object trace
 * lookup, and the recent-invocations stream for one connector.
 *
 * The trace follows one object through ingestion, so it is offered only to a connector
 * whose worker answers `browse` (an object store); the breaker badge only once the worker
 * has recorded a breaker state; the invocation filters offer the outcomes and origins of
 * the connector's own worker. The page decides all three from the connector record, never
 * from its type.
 */

import { useState } from 'react';
import { Button, Input, Spinner, Surface } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { useConnectorHealth, useObjectTrace } from '../../api';
import type { Capability } from '../../types';
import { BreakerBadge } from './BreakerBadge';
import { InvocationStream } from './InvocationStream';
import { LiveMetricsStrip } from './LiveMetricsStrip';
import { TraceTimeline } from './TraceTimeline';

export interface DebugConsoleProps {
  connectorId: string;
  /** Optional deep-linked object to trace on load. */
  initialStorageUri?: string;
  /** Offer the single-object trace (the connector browses an object store). */
  canTrace?: boolean;
  /** Show the circuit-breaker badge (the worker has recorded a breaker state). */
  hasBreaker?: boolean;
  /** The connector's capabilities: the invocation filters offer its worker's values. */
  capabilities?: readonly Capability[];
}

export function DebugConsole({
  connectorId,
  initialStorageUri,
  canTrace = true,
  hasBreaker = true,
  capabilities,
}: DebugConsoleProps) {
  const { t } = useI18n(['settings']);
  const [uriInput, setUriInput] = useState(initialStorageUri ?? '');
  const [tracedUri, setTracedUri] = useState(initialStorageUri ?? '');

  const { data: health } = useConnectorHealth(connectorId);
  const {
    data: trace,
    isLoading: traceLoading,
    isError: traceError,
  } = useObjectTrace(connectorId, canTrace ? tracedUri : '');

  return (
    <div className="space-y-4">
      <div className="flex items-center justify-between gap-3">
        <h2 className="text-base font-semibold text-text">{t('CONNECTORS.DEBUG.TITLE')}</h2>
        {hasBreaker && health?.breaker ? <BreakerBadge breaker={health.breaker} /> : null}
      </div>

      <LiveMetricsStrip connectorId={connectorId} />

      {canTrace ? (
        <Surface variant="card" className="space-y-3 p-4" data-testid="debug-object-trace">
          <p className="text-sm font-medium text-text">{t('CONNECTORS.DEBUG.TRACE.TITLE')}</p>
          <form
            className="flex gap-2"
            onSubmit={(e) => {
              e.preventDefault();
              setTracedUri(uriInput.trim());
            }}
          >
            <Input
              aria-label={t('CONNECTORS.DEBUG.TRACE.SEARCH')}
              placeholder={t('CONNECTORS.DEBUG.TRACE.PLACEHOLDER')}
              value={uriInput}
              onChange={(value) => setUriInput(value)}
              className="flex-1"
            />
            <Button type="submit" variant="primary" isDisabled={!uriInput.trim()}>
              {t('CONNECTORS.DEBUG.TRACE.SUBMIT')}
            </Button>
          </form>

          {tracedUri && traceLoading ? (
            <div className="flex justify-center p-4">
              <Spinner size="sm" />
            </div>
          ) : null}
          {tracedUri && traceError ? (
            <p className="text-sm text-status-error-text">{t('CONNECTORS.DEBUG.TRACE.ERROR')}</p>
          ) : null}
          {trace ? <TraceTimeline trace={trace} /> : null}
        </Surface>
      ) : null}

      <div className="space-y-2">
        <p className="text-sm font-medium text-text">{t('CONNECTORS.DEBUG.INVOCATIONS.TITLE')}</p>
        <InvocationStream connectorId={connectorId} capabilities={capabilities} />
      </div>
    </div>
  );
}
