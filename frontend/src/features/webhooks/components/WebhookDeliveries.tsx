/**
 * WebhookDeliveries — the endpoint's recent deliveries and refusals, newest first.
 */

import { ExternalLink, RotateCcw } from 'lucide-react';
import { Link } from '@tanstack/react-router';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { Badge, Button, Skeleton, toast } from '@/shared/components/ui/primitives';
import { useReplayWebhookDelivery, useWebhookDeliveries } from '../api/webhookHooks';
import type { WebhookDelivery } from '../types';
import { describeWebhookError } from '../utils/describeError';

type Variant = 'default' | 'primary' | 'success' | 'warning' | 'danger';

function outcome(delivery: WebhookDelivery): { key: string; variant: Variant } {
  if (delivery.type === 'rejection') return { key: 'REFUSED', variant: 'danger' };
  if (delivery.status === 'failed') return { key: 'FAILED', variant: 'danger' };
  if (delivery.runStatus === 'rejected') return { key: 'RUN_REJECTED', variant: 'warning' };
  if (delivery.runStatus === 'started') return { key: 'RUN_STARTED', variant: 'success' };
  if (delivery.status === 'accepted') return { key: 'ACCEPTED', variant: 'primary' };
  return { key: 'PENDING', variant: 'default' };
}

/**
 * Refusal codes the ingress records, worded for a person. Anything not listed falls
 * back to the raw code so a new reason is still visible rather than blank.
 */
const REFUSAL_KEYS = new Set([
  'signature_missing',
  'signature_mismatch',
  'signature_malformed',
  'timestamp_invalid',
  'timestamp_out_of_tolerance',
  'credential_missing',
  'credential_mismatch',
  'credential_malformed',
  'secret_unavailable',
  'source_ip_denied',
  'source_ip_invalid',
  'verifier_not_allowed',
  'url_secret_not_allowed',
  'signature_required',
  'config_invalid',
  'verifier_error',
  'body_too_large',
  'body_not_json',
  'mapping_failed',
  'mapping_invalid',
  'subject_invalid',
  'location_invalid',
  'mapping_too_large',
  'token_expired',
  'token_malformed',
  'algorithm_not_allowed',
  'issuer_mismatch',
  'audience_mismatch',
  'keys_unavailable',
  'principal_mismatch',
]);

export function WebhookDeliveries({
  endpointId,
  canReplay,
}: {
  endpointId: string;
  canReplay: boolean;
}) {
  const { t } = useI18n('settings');
  const { data, isLoading } = useWebhookDeliveries(endpointId);
  const replay = useReplayWebhookDelivery(endpointId);

  const onReplay = async (deliveryId: string) => {
    try {
      const result = await replay.mutateAsync(deliveryId);
      toast.success(t('WEBHOOKS.DELIVERIES.REPLAYED', { id: result.deliveryId }));
    } catch (error) {
      logger.error('[WebhookDeliveries] replay failed', { error });
      toast.error(describeWebhookError(error, t, 'WEBHOOKS.DELIVERIES.REPLAY_ERROR'));
    }
  };

  if (isLoading) return <Skeleton className="h-24 w-full" />;
  if (!data?.length) {
    return (
      <p className="text-xs text-[var(--color-text-secondary)]">{t('WEBHOOKS.DELIVERIES.EMPTY')}</p>
    );
  }

  return (
    <table className="w-full text-left text-xs">
      <thead className="text-[var(--color-text-secondary)]">
        <tr>
          <th className="py-1 pr-2 font-medium">{t('WEBHOOKS.DELIVERIES.WHEN')}</th>
          <th className="py-1 pr-2 font-medium">{t('WEBHOOKS.DELIVERIES.OUTCOME')}</th>
          <th className="py-1 pr-2 font-medium">{t('WEBHOOKS.DELIVERIES.DETAIL')}</th>
          <th className="py-1 font-medium">
            <span className="sr-only">{t('WEBHOOKS.DELIVERIES.ACTIONS')}</span>
          </th>
        </tr>
      </thead>
      <tbody>
        {data.map((d, index) => {
          const meta = outcome(d);
          return (
            <tr key={d.deliveryId ?? `r-${d.at}-${index}`} className="border-t border-border">
              <td className="py-1 pr-2 whitespace-nowrap">
                {new Date(d.at * 1000).toLocaleString()}
              </td>
              <td className="py-1 pr-2">
                <Badge variant={meta.variant}>{t(`WEBHOOKS.DELIVERIES.STATUS.${meta.key}`)}</Badge>
              </td>
              <td className="py-1 pr-2 break-all">
                {d.type === 'rejection' ? (
                  <span>
                    {d.code && REFUSAL_KEYS.has(d.code)
                      ? t(`WEBHOOKS.DELIVERIES.REFUSAL.${d.code.toUpperCase()}`)
                      : (d.code ?? t('WEBHOOKS.DELIVERIES.REFUSAL.UNKNOWN'))}
                    <span className="ml-1 font-mono text-[var(--color-text-secondary)]">
                      ({d.httpStatus}
                      {d.code ? ` ${d.code}` : ''})
                    </span>
                  </span>
                ) : d.executionId ? (
                  <Link
                    to="/workflows/executions"
                    search={{ executionId: d.executionId, step: undefined, tab: undefined }}
                    className="inline-flex items-center gap-1 font-mono text-primary hover:underline"
                    aria-label={t('WEBHOOKS.DELIVERIES.OPEN_RUN')}
                  >
                    {d.executionId}
                    <ExternalLink className="h-3 w-3 shrink-0" aria-hidden="true" />
                  </Link>
                ) : (
                  <span className="font-mono">{d.deliveryId}</span>
                )}
                {d.replayOf ? (
                  <span className="ml-1 text-[var(--color-text-secondary)]">
                    {t('WEBHOOKS.DELIVERIES.REPLAY_OF', { id: d.replayOf })}
                  </span>
                ) : null}
                {d.runReason ? ` — ${d.runReason}` : ''}
              </td>
              <td className="py-1 text-right">
                {canReplay && d.type === 'delivery' && d.deliveryId && d.status === 'accepted' && (
                  <Button
                    variant="ghost"
                    size="sm"
                    isIconOnly
                    aria-label={t('WEBHOOKS.DELIVERIES.REPLAY')}
                    onPress={() => onReplay(d.deliveryId as string)}
                    isDisabled={replay.isPending}
                  >
                    <RotateCcw className="h-3.5 w-3.5" aria-hidden="true" />
                  </Button>
                )}
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}
