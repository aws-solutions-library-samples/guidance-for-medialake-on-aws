/**
 * WebhookTriggerSection — the webhook-trigger node's own endpoint, in the node panel.
 *
 * Each webhook-trigger node instance owns exactly one endpoint. The section looks it
 * up by (pipeline, node instance); if there is none yet it offers to create one with
 * the chosen authentication. A brand-new pipeline must be saved first: the endpoint
 * targets a pipeline id, and an unsaved pipeline has none.
 */

import { useState } from 'react';
import { Webhook } from 'lucide-react';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { usePermission } from '@/authorization';
import { Button, Skeleton, toast } from '@/shared/components/ui/primitives';
import {
  useAllowedVerifiers,
  useCreateWebhookEndpoint,
  useWebhookEndpoints,
} from '../api/webhookHooks';
import type { WebhookEndpoint, WebhookVerifierType } from '../types';
import { authChoice, buildCreateTriggerInput } from '../utils/authChoices';
import { describeWebhookError } from '../utils/describeError';
import { AuthChoiceFields } from './AuthChoiceFields';
import { WebhookEndpointPanel } from './WebhookEndpointPanel';

interface WebhookTriggerSectionProps {
  pipelineId: string | undefined;
  instanceId: string;
}

export function WebhookTriggerSection({ pipelineId, instanceId }: WebhookTriggerSectionProps) {
  const { t } = useI18n('settings');
  const { can } = usePermission();
  const canRead = can('read', 'Webhook');
  const canCreate = can('create', 'Webhook');
  const allowed = useAllowedVerifiers(can('read', 'WebhookSettings'));
  const { data, isLoading } = useWebhookEndpoints(
    { pipelineId, triggerInstanceId: instanceId },
    { enabled: Boolean(pipelineId) && canRead }
  );
  const create = useCreateWebhookEndpoint();
  const [type, setType] = useState<WebhookVerifierType>('standard_webhooks');
  const [config, setConfig] = useState<Record<string, unknown>>({});
  const [providedSecret, setProvidedSecret] = useState('');
  const [created, setCreated] = useState<WebhookEndpoint | null>(null);

  const heading = (
    <h3 className="flex items-center gap-2 text-sm font-semibold text-[var(--color-text)]">
      <Webhook className="h-4 w-4" aria-hidden="true" />
      {t('WEBHOOKS.NODE.TITLE')}
    </h3>
  );

  if (!pipelineId) {
    return (
      <section className="flex flex-col gap-2 rounded-lg border border-border p-3">
        {heading}
        <p className="text-xs text-[var(--color-text-secondary)]">
          {t('WEBHOOKS.NODE.SAVE_FIRST')}
        </p>
      </section>
    );
  }
  if (!canRead) {
    return (
      <section className="flex flex-col gap-2 rounded-lg border border-border p-3">
        {heading}
        <p className="text-xs text-[var(--color-text-secondary)]">{t('WEBHOOKS.NODE.NO_ACCESS')}</p>
      </section>
    );
  }

  const endpoint = created ?? data?.[0];

  const onCreate = async () => {
    try {
      const result = await create.mutateAsync(
        buildCreateTriggerInput({
          pipelineId,
          triggerInstanceId: instanceId,
          type,
          config,
          providedSecret: providedSecret || undefined,
        })
      );
      setCreated(result);
      toast.success(t('WEBHOOKS.NODE.CREATED'));
    } catch (error) {
      logger.error('[WebhookTriggerSection] create failed', { error });
      toast.error(describeWebhookError(error, t, 'WEBHOOKS.ERRORS.CREATE'));
    }
  };

  const secret = authChoice(type).secret;
  const needsProvided = Boolean(secret && 'provided' in secret);

  return (
    <section
      className="flex flex-col gap-3 rounded-lg border border-border p-3"
      data-testid="webhook-trigger-section"
    >
      {heading}
      {isLoading && !endpoint ? (
        <Skeleton className="h-20 w-full" />
      ) : endpoint ? (
        <WebhookEndpointPanel
          key={endpoint.endpointId}
          endpoint={endpoint}
          initialRevealed={created?.revealedSecrets}
          autoFocus={created?.endpointId === endpoint.endpointId}
        />
      ) : canCreate ? (
        <div className="flex flex-col gap-3">
          <p className="text-xs text-[var(--color-text-secondary)]">
            {t('WEBHOOKS.NODE.CREATE_HELP')}
          </p>
          <AuthChoiceFields
            allowed={allowed}
            type={type}
            config={config}
            onTypeChange={(next) => {
              setType(next);
              setConfig({});
            }}
            onConfigChange={setConfig}
            providedSecret={providedSecret}
            onProvidedSecretChange={setProvidedSecret}
          />
          <Button
            variant="primary"
            size="sm"
            className="self-start"
            onPress={onCreate}
            isDisabled={create.isPending || (needsProvided && providedSecret.length < 16)}
          >
            {t('WEBHOOKS.NODE.CREATE')}
          </Button>
        </div>
      ) : (
        <p className="text-xs text-[var(--color-text-secondary)]">
          {t('WEBHOOKS.NODE.NOT_CREATED')}
        </p>
      )}
    </section>
  );
}
