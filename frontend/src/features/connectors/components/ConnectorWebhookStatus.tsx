/**
 * ConnectorWebhookStatus — a webhook-mode connector's store webhook.
 *
 * Shows where the store webhook is (setting up, failed with a retry, active,
 * repairing, not working, turning off), why it is not working when the connector read
 * says, when the store last notified and when it was last repaired, and offers the key
 * rotation. Renders nothing for a connector that never asked for webhook
 * mode. While the connectors service is setting the webhook up or turning it off, the
 * connector is read again every few seconds so the state moves on its own.
 */

import { useState } from 'react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { PermissionGate } from '@/authorization';
import { ApiError } from '@/shared/api';
import { Button, Chip, Dialog, Surface, toast } from '@/shared/components/ui/primitives';
import { logger } from '@/utils/logger';
import { useActivateConnectorWebhook, useConnector, useRotateConnectorWebhookKey } from '../api';
import type { Connector, ConnectorWebhookState } from '../types';
import {
  isEffectiveWebhookState,
  isWebhookTransition,
  reconcileIntervalMinutes,
  rotationGraceMinutes,
  secondsSince,
  webhookProblemCode,
  webhookReasonText,
} from '../model/webhook';
import { webhookWords } from '../model/typePages';
import { durationParts } from './sources/sourceStats';

/** How often the connector is read again while its webhook is being set up or turned off. */
export const WEBHOOK_TRANSITION_POLL_MS = 5_000;

const STATE_CLASSES: Record<ConnectorWebhookState, string> = {
  activating: 'bg-status-info-bg text-status-info-text',
  activation_failed: 'bg-status-error-bg text-status-error-text',
  active: 'bg-status-success-bg text-status-success-text',
  repairing: 'bg-status-warning-bg text-status-warning-text',
  degraded: 'bg-status-error-bg text-status-error-text',
  deactivating: 'bg-status-info-bg text-status-info-text',
};

/** The state's line; `activation_failed` reads as its own sentence, with the reason. */
const STATE_KEYS: Record<ConnectorWebhookState, string> = {
  activating: 'CONNECTORS.WEBHOOK.STATE.ACTIVATING',
  activation_failed: 'CONNECTORS.WEBHOOK.ACTIVATION_FAILED',
  active: 'CONNECTORS.WEBHOOK.STATE.ACTIVE',
  repairing: 'CONNECTORS.WEBHOOK.STATE.REPAIRING',
  degraded: 'CONNECTORS.WEBHOOK.STATE.DEGRADED',
  deactivating: 'CONNECTORS.WEBHOOK.STATE.DEACTIVATING',
};

export interface ConnectorWebhookStatusProps {
  connector: Connector;
}

export function ConnectorWebhookStatus({ connector }: ConnectorWebhookStatusProps) {
  const { t } = useI18n(['settings', 'common']);
  const connectorId = connector.connectorId;
  const state = connector.webhook?.state;
  // A second observer of the same detail query: it only adds the re-read while the
  // connectors service moves the state, and stops once the state settles.
  useConnector(connectorId, {
    refetchInterval: isWebhookTransition(state) ? WEBHOOK_TRANSITION_POLL_MS : false,
  });
  const activate = useActivateConnectorWebhook();
  const rotate = useRotateConnectorWebhookKey();
  const [isRotateOpen, setIsRotateOpen] = useState(false);

  const webhook = connector.webhook;
  if (!webhook || !(webhook.state in STATE_KEYS)) return null;

  const formatAge = (iso: string | undefined) => {
    const seconds = secondsSince(iso);
    if (seconds == null) return null;
    const { value, unit } = durationParts(seconds);
    return t(`CONNECTORS.SOURCES.DURATION.${unit}`, { value });
  };

  const problemCode = webhookProblemCode(webhook);
  const problem =
    webhookReasonText(problemCode, t) || webhook.lastError?.message || problemCode || '';
  const graceMinutes = rotationGraceMinutes(reconcileIntervalMinutes(connector.config));
  const lastDelivery = formatAge(webhook.lastDeliveryAt);
  const lastRepair = formatAge(webhook.repairedAt);
  const words = webhookWords(connector.connectorType, connector.declaration);
  // A paused connector's webhook is switched off on purpose: it must not read "Active".
  const paused =
    webhook.state === 'active' && (webhook.paused === true || connector.status === 'inactive');
  const canRotate = isEffectiveWebhookState(webhook.state) && !webhook.rotationInProgress;

  const refusalText = (error: unknown) =>
    (ApiError.isApiError(error) ? webhookReasonText(error.code, t) : undefined) ||
    t('CONNECTORS.TOAST.UPDATE_FAILED');

  const handleRetry = () => {
    activate.mutate(connectorId, {
      onError: (error) => {
        logger.error('[ConnectorWebhookStatus] Retry failed', { connectorId, error });
        toast.error(refusalText(error));
      },
    });
  };

  const handleRotate = () => {
    rotate.mutate(connectorId, {
      onSuccess: () => {
        setIsRotateOpen(false);
        toast.success(t('CONNECTORS.WEBHOOK.ROTATED'));
      },
      onError: (error) => {
        logger.error('[ConnectorWebhookStatus] Rotation failed', { connectorId, error });
        toast.error(refusalText(error));
      },
    });
  };

  return (
    <Surface
      variant="card"
      className="p-4 space-y-3"
      data-testid="connector-webhook-status"
      data-state={paused ? 'paused' : webhook.state}
    >
      <span className="block text-sm font-medium text-text">{t(words.title)}</span>

      <Chip
        size="sm"
        className={clsx(
          'px-2 h-auto whitespace-normal py-0.5',
          paused ? 'bg-status-warning-bg text-status-warning-text' : STATE_CLASSES[webhook.state]
        )}
        role={webhook.state === 'activation_failed' ? 'alert' : undefined}
        data-testid="connector-webhook-state"
      >
        {webhook.state === 'activation_failed'
          ? t(STATE_KEYS.activation_failed, { reason: problem })
          : paused
            ? t('CONNECTORS.WEBHOOK.STATE.PAUSED')
            : t(STATE_KEYS[webhook.state])}
      </Chip>

      {(webhook.state === 'repairing' || webhook.state === 'degraded') && problem && (
        <p
          className={clsx(
            'text-xs',
            webhook.state === 'degraded' ? 'text-status-error-text' : 'text-status-warning-text'
          )}
          data-testid="webhook-problem"
        >
          {problem}
        </p>
      )}

      {(lastDelivery || lastRepair) && (
        <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-text-secondary">
          {lastDelivery && (
            <span data-testid="webhook-last-delivery">
              {t('CONNECTORS.WEBHOOK.LAST_DELIVERY', { age: lastDelivery })}
            </span>
          )}
          {lastRepair && (
            <span data-testid="webhook-last-repair">
              {t('CONNECTORS.WEBHOOK.LAST_REPAIR', { age: lastRepair })}
            </span>
          )}
        </div>
      )}

      {(webhook.state === 'activation_failed' || isEffectiveWebhookState(webhook.state)) && (
        <PermissionGate action="update" subject="Connector">
          <div className="flex justify-end gap-2">
            {webhook.state === 'activation_failed' && (
              <Button
                size="sm"
                variant="outline"
                onPress={handleRetry}
                isPending={activate.isPending}
                data-testid="webhook-retry-btn"
              >
                {t('CONNECTORS.WEBHOOK.RETRY_ACTIVATION')}
              </Button>
            )}
            {isEffectiveWebhookState(webhook.state) && words.rotatable && (
              <Button
                size="sm"
                variant="ghost"
                onPress={() => setIsRotateOpen(true)}
                isDisabled={!canRotate}
                data-testid="webhook-rotate-btn"
              >
                {t('CONNECTORS.WEBHOOK.ROTATE')}
              </Button>
            )}
          </div>
        </PermissionGate>
      )}

      <Dialog
        isOpen={isRotateOpen}
        onClose={() => setIsRotateOpen(false)}
        size="md"
        aria-label={t('CONNECTORS.WEBHOOK.ROTATE')}
      >
        <h2 className="mb-2 text-lg font-semibold text-text">{t('CONNECTORS.WEBHOOK.ROTATE')}</h2>
        <p className="text-sm text-text-secondary">
          {t('CONNECTORS.WEBHOOK.ROTATE_CONFIRM', { minutes: graceMinutes })}
        </p>
        <div className="mt-6 flex justify-end gap-2">
          <Button
            variant="ghost"
            onPress={() => setIsRotateOpen(false)}
            isDisabled={rotate.isPending}
          >
            {t('common:ACTIONS.CANCEL')}
          </Button>
          <Button
            onPress={handleRotate}
            isPending={rotate.isPending}
            data-testid="confirm-rotate-webhook-key"
          >
            {t('CONNECTORS.WEBHOOK.ROTATE')}
          </Button>
        </div>
      </Dialog>
    </Surface>
  );
}
