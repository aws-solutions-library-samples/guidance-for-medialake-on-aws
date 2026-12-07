/**
 * WebhooksSettingsPage — Settings → Webhooks.
 *
 * Two parts: the tenant's webhook policy (what endpoints may use, bounded by the
 * platform ceiling the server enforces) and every endpoint in the tenant, each
 * expandable to its full panel.
 */

import { useState } from 'react';
import { Webhook } from 'lucide-react';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { usePermission } from '@/authorization';
import {
  Accordion,
  AccordionItem,
  Badge,
  Button,
  Input,
  Skeleton,
  Switch,
  TextArea,
  toast,
} from '@/shared/components/ui/primitives';
import {
  useAllowedVerifiers,
  useCreateWebhookEndpoint,
  useUpdateWebhookSettings,
  useWebhookEndpoints,
  useWebhookSettings,
} from '../api/webhookHooks';
import type { WebhookEndpoint, WebhookSettings, WebhookVerifierType } from '../types';
import { authChoice, buildCreateProviderInput } from '../utils/authChoices';
import { describeWebhookError } from '../utils/describeError';
import { AuthChoiceFields } from './AuthChoiceFields';
import { IntegrationPickerField } from '@/shared/components/integrations';
import { displayStatus } from '../utils/displayStatus';
import { WebhookEndpointPanel } from './WebhookEndpointPanel';

/** Create a provider endpoint (TwelveLabs account webhook, fal callbacks, …). */
function NewProviderEndpoint({
  onCreated,
  allowed,
}: {
  onCreated: (endpoint: WebhookEndpoint) => void;
  allowed: readonly string[] | null;
}) {
  const { t } = useI18n('settings');
  const create = useCreateWebhookEndpoint();
  const [type, setType] = useState<WebhookVerifierType>('twelvelabs');
  const [config, setConfig] = useState<Record<string, unknown>>({});
  const [providedSecret, setProvidedSecret] = useState('');
  const [integrationId, setIntegrationId] = useState('');
  const [description, setDescription] = useState('');
  const secret = authChoice(type).secret;
  const needsProvided = Boolean(secret && 'provided' in secret);

  const submit = async () => {
    try {
      const endpoint = await create.mutateAsync(
        buildCreateProviderInput({
          type,
          config,
          providedSecret: providedSecret || undefined,
          integrationId: integrationId.trim() || undefined,
          description,
        })
      );
      onCreated(endpoint);
      toast.success(t('WEBHOOKS.PROVIDER.CREATED'));
    } catch (error) {
      logger.error('[WebhooksSettingsPage] provider create failed', { error });
      toast.error(describeWebhookError(error, t, 'WEBHOOKS.ERRORS.CREATE'));
    }
  };

  return (
    <div className="flex max-w-xl flex-col gap-3">
      <p className="text-xs text-[var(--color-text-secondary)]">{t('WEBHOOKS.PROVIDER.HELP')}</p>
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
      {/* The provider account is an existing inference-provider integration,
          chosen by name. A free-text "integration id" asked for a key nobody has
          at hand; the picker resolves it. Optional, so it can be cleared. */}
      <div className="flex items-end gap-2">
        <div className="flex-1 min-w-0">
          <IntegrationPickerField
            type="inference_provider"
            label={t('WEBHOOKS.PROVIDER.INTEGRATION_ID')}
            value={integrationId || null}
            onSelect={setIntegrationId}
          />
        </div>
        {integrationId && (
          <Button variant="ghost" size="sm" onPress={() => setIntegrationId('')}>
            {t('common:ACTIONS.CLEAR')}
          </Button>
        )}
      </div>
      <Input
        label={t('WEBHOOKS.PROVIDER.DESCRIPTION')}
        value={description}
        onChange={setDescription}
        maxLength={500}
      />
      <Button
        variant="primary"
        size="sm"
        className="self-start"
        onPress={submit}
        isDisabled={create.isPending || (needsProvided && providedSecret.length < 16)}
      >
        {t('WEBHOOKS.PROVIDER.CREATE')}
      </Button>
    </div>
  );
}

function TenantSettingsForm({ settings }: { settings: WebhookSettings }) {
  const { t } = useI18n('settings');
  const { can } = usePermission();
  const canUpdate = can('update', 'WebhookSettings');
  const save = useUpdateWebhookSettings();
  const [draft, setDraft] = useState(settings);
  const [cidrs, setCidrs] = useState(settings.defaultIpAllowlist.join('\n'));

  const set = <K extends keyof WebhookSettings>(key: K, value: WebhookSettings[K]) =>
    setDraft((d) => ({ ...d, [key]: value }));
  const toInt = (value: string): number | null => {
    const n = Number.parseInt(value, 10);
    return Number.isFinite(n) && n > 0 ? n : null;
  };

  const onSave = async () => {
    try {
      await save.mutateAsync({
        ...draft,
        defaultIpAllowlist: cidrs
          .split(/[\s,]+/)
          .map((s) => s.trim())
          .filter(Boolean),
      });
      toast.success(t('WEBHOOKS.SETTINGS.SAVED'));
    } catch (error) {
      logger.error('[WebhooksSettingsPage] save failed', { error });
      toast.error(describeWebhookError(error, t, 'WEBHOOKS.SETTINGS.ERROR'));
    }
  };

  return (
    <div className="flex max-w-xl flex-col gap-3">
      <Switch
        isSelected={draft.enabled}
        onChange={(v) => set('enabled', v)}
        isDisabled={!canUpdate}
      >
        {t('WEBHOOKS.SETTINGS.ENABLED')}
      </Switch>
      <Switch
        isSelected={draft.requireSignature}
        onChange={(v) => set('requireSignature', v)}
        isDisabled={!canUpdate}
      >
        {t('WEBHOOKS.SETTINGS.REQUIRE_SIGNATURE')}
      </Switch>
      <Switch
        isSelected={draft.allowUrlSecretAuth}
        onChange={(v) => set('allowUrlSecretAuth', v)}
        isDisabled={!canUpdate}
      >
        {t('WEBHOOKS.SETTINGS.ALLOW_URL_SECRET')}
      </Switch>
      <p className="text-xs text-[var(--color-text-secondary)]">
        {t('WEBHOOKS.SETTINGS.ALLOW_URL_SECRET_HELP')}
      </p>
      <Input
        label={t('WEBHOOKS.SETTINGS.MAX_ENDPOINTS')}
        inputMode="numeric"
        value={String(draft.maxEndpoints)}
        onChange={(v) => set('maxEndpoints', toInt(v) ?? 0)}
        isDisabled={!canUpdate}
      />
      <Input
        label={t('WEBHOOKS.SETTINGS.RATE_ENDPOINT')}
        inputMode="numeric"
        value={draft.ratePerEndpointRps ? String(draft.ratePerEndpointRps) : ''}
        onChange={(v) => set('ratePerEndpointRps', toInt(v))}
        isDisabled={!canUpdate}
      />
      <Input
        label={t('WEBHOOKS.SETTINGS.RATE_TENANT')}
        inputMode="numeric"
        value={draft.ratePerTenantRps ? String(draft.ratePerTenantRps) : ''}
        onChange={(v) => set('ratePerTenantRps', toInt(v))}
        isDisabled={!canUpdate}
      />
      <Input
        label={t('WEBHOOKS.SETTINGS.RETENTION')}
        inputMode="numeric"
        value={draft.deliveryRetentionDays ? String(draft.deliveryRetentionDays) : ''}
        onChange={(v) => set('deliveryRetentionDays', toInt(v))}
        isDisabled={!canUpdate}
      />
      <TextArea
        label={t('WEBHOOKS.SETTINGS.DEFAULT_IPS')}
        rows={3}
        value={cidrs}
        onChange={setCidrs}
        isDisabled={!canUpdate}
      />
      {canUpdate && (
        <Button
          variant="primary"
          size="sm"
          className="self-start"
          onPress={onSave}
          isDisabled={save.isPending}
        >
          {t('WEBHOOKS.SETTINGS.SAVE')}
        </Button>
      )}
    </div>
  );
}

export function WebhooksSettingsPage() {
  const { t } = useI18n('settings');
  const { can } = usePermission();
  const canReadSettings = can('read', 'WebhookSettings');
  const { data: settings, isLoading: settingsLoading } = useWebhookSettings({
    enabled: canReadSettings,
  });
  const allowed = useAllowedVerifiers(canReadSettings);
  const { data: endpoints, isLoading } = useWebhookEndpoints();
  const canCreate = can('create', 'Webhook');
  const [created, setCreated] = useState<WebhookEndpoint | null>(null);
  // Single-use callbacks expire with their job and pile up; hide them by default so
  // the list is the endpoints that can still accept something.
  const [showExpired, setShowExpired] = useState(false);
  const expiredCount = (endpoints ?? []).filter((e) => displayStatus(e) === 'expired').length;
  const visible = showExpired
    ? (endpoints ?? [])
    : (endpoints ?? []).filter((e) => displayStatus(e) !== 'expired');

  return (
    <div className="flex flex-col gap-6 p-6">
      <header className="flex items-center gap-2">
        <Webhook className="h-5 w-5" aria-hidden="true" />
        <div>
          <h1 className="text-lg font-semibold text-[var(--color-text)]">{t('WEBHOOKS.TITLE')}</h1>
          <p className="text-sm text-[var(--color-text-secondary)]">{t('WEBHOOKS.DESCRIPTION')}</p>
        </div>
      </header>

      {canReadSettings && (
        <section aria-labelledby="webhook-settings-heading" className="flex flex-col gap-3">
          <h2
            id="webhook-settings-heading"
            className="text-base font-semibold text-[var(--color-text)]"
          >
            {t('WEBHOOKS.SETTINGS.TITLE')}
          </h2>
          {settingsLoading || !settings ? (
            <Skeleton className="h-40 w-full max-w-xl" />
          ) : (
            <TenantSettingsForm key={JSON.stringify(settings)} settings={settings} />
          )}
        </section>
      )}

      {canCreate && (
        <section aria-labelledby="webhook-provider-heading" className="flex flex-col gap-3">
          <h2
            id="webhook-provider-heading"
            className="text-base font-semibold text-[var(--color-text)]"
          >
            {t('WEBHOOKS.PROVIDER.TITLE')}
          </h2>
          {created ? (
            <div className="flex flex-col gap-3">
              <WebhookEndpointPanel
                endpoint={created}
                initialRevealed={created.revealedSecrets}
                autoFocus
              />
              <Button
                variant="ghost"
                size="sm"
                className="self-start"
                onPress={() => setCreated(null)}
              >
                {t('WEBHOOKS.PROVIDER.ANOTHER')}
              </Button>
            </div>
          ) : (
            <NewProviderEndpoint onCreated={setCreated} allowed={allowed} />
          )}
        </section>
      )}

      <section aria-labelledby="webhook-endpoints-heading" className="flex flex-col gap-3">
        <h2
          id="webhook-endpoints-heading"
          className="text-base font-semibold text-[var(--color-text)]"
        >
          {t('WEBHOOKS.ENDPOINTS.TITLE')}
        </h2>
        {expiredCount > 0 && (
          <Switch isSelected={showExpired} onChange={setShowExpired}>
            {t('WEBHOOKS.ENDPOINTS.SHOW_EXPIRED', { count: expiredCount })}
          </Switch>
        )}
        {isLoading ? (
          <Skeleton className="h-24 w-full" />
        ) : !visible.length ? (
          <p className="text-sm text-[var(--color-text-secondary)]">
            {endpoints?.length
              ? t('WEBHOOKS.ENDPOINTS.ALL_EXPIRED', { count: expiredCount })
              : t('WEBHOOKS.ENDPOINTS.EMPTY')}
          </p>
        ) : (
          <Accordion>
            {visible.map((endpoint) => (
              <AccordionItem
                key={endpoint.endpointId}
                id={endpoint.endpointId}
                title={
                  <span className="flex items-center gap-2">
                    <Badge variant="default">
                      {t(`WEBHOOKS.KIND.${endpoint.kind.toUpperCase()}`)}
                    </Badge>
                    <span className="font-mono text-xs">{endpoint.endpointId}</span>
                    <span className="text-xs text-[var(--color-text-secondary)]">
                      {endpoint.target.pipelineId ?? endpoint.target.integrationId ?? ''}
                    </span>
                    {displayStatus(endpoint) === 'expired' && (
                      <Badge variant="default">{t('WEBHOOKS.STATUS.EXPIRED')}</Badge>
                    )}
                  </span>
                }
              >
                <WebhookEndpointPanel endpoint={endpoint} />
              </AccordionItem>
            ))}
          </Accordion>
        )}
      </section>
    </div>
  );
}
