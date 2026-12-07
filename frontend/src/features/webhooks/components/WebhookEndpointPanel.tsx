/**
 * WebhookEndpointPanel — one endpoint: its URL, state, authentication, field mapping,
 * test console and delivery log. Used by the webhook-trigger node and by Settings.
 */

import { useEffect, useMemo, useRef, useState } from 'react';
import { Check, Copy, KeyRound } from 'lucide-react';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { usePermission } from '@/authorization';
import {
  Accordion,
  AccordionItem,
  Badge,
  Button,
  Switch,
  TextArea,
  toast,
} from '@/shared/components/ui/primitives';
import {
  useAllowedVerifiers,
  useRotateWebhookSecret,
  useUpdateWebhookEndpoint,
} from '../api/webhookHooks';
import type { UpdateWebhookEndpointInput, WebhookEndpoint, WebhookVerifierType } from '../types';
import { PRIMARY_SECRET_REF, authChoice, curlExample, verifierSpec } from '../utils/authChoices';
import { STATUS_VARIANT, displayStatus } from '../utils/displayStatus';
import { describeWebhookError } from '../utils/describeError';
import { AuthChoiceFields } from './AuthChoiceFields';
import { MappingEditor } from './MappingEditor';
import { SecretOnce } from './SecretOnce';
import { WebhookDeliveries } from './WebhookDeliveries';
import { WebhookTestConsole } from './WebhookTestConsole';

const ROTATION_GRACE_SECONDS = 3600;

interface WebhookEndpointPanelProps {
  endpoint: WebhookEndpoint;
  /** One-time values from the create call that produced `endpoint`. */
  initialRevealed?: Record<string, string>;
  /**
   * Move keyboard focus into the panel on mount. Set by the create flows: the
   * "Create webhook URL" button unmounts on success, which would otherwise drop
   * focus to the document body and leave Escape inert until the user tabs back in.
   */
  autoFocus?: boolean;
}

export function WebhookEndpointPanel({
  endpoint,
  initialRevealed,
  autoFocus = false,
}: WebhookEndpointPanelProps) {
  const { t } = useI18n('settings');
  const { can } = usePermission();
  const canUpdate = can('update', 'Webhook');
  const allowed = useAllowedVerifiers(can('read', 'WebhookSettings'));
  const status = displayStatus(endpoint);
  const urlRef = useRef<HTMLElement>(null);
  useEffect(() => {
    if (autoFocus) urlRef.current?.focus();
  }, [autoFocus]);
  const update = useUpdateWebhookEndpoint(endpoint.endpointId);
  const rotate = useRotateWebhookSecret(endpoint.endpointId);
  const [revealed, setRevealed] = useState<Record<string, string>>(initialRevealed ?? {});
  const [copied, setCopied] = useState(false);

  const primary = endpoint.auth.verifiers.find((v) => v.type !== 'ip_allowlist');
  const currentType = (primary?.type ?? 'standard_webhooks') as WebhookVerifierType;
  // The secret the current verifier actually references. The panel creates endpoints
  // with the ref `signing`, but an endpoint created through the API may name its secret
  // anything; rotating must follow the policy, not the panel's own convention.
  const secretRef =
    (typeof primary?.config.secretRef === 'string' && primary.config.secretRef) ||
    PRIMARY_SECRET_REF;
  const currentCidrs = useMemo(
    () =>
      (endpoint.auth.verifiers.find((v) => v.type === 'ip_allowlist')?.config.cidrs as
        | string[]
        | undefined) ?? [],
    [endpoint.auth.verifiers]
  );
  const [type, setType] = useState<WebhookVerifierType>(currentType);
  const [config, setConfig] = useState<Record<string, unknown>>(primary?.config ?? {});
  const [providedSecret, setProvidedSecret] = useState('');
  const [cidrs, setCidrs] = useState(currentCidrs.join('\n'));

  const copyUrl = async () => {
    try {
      await navigator.clipboard.writeText(endpoint.url);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch (error) {
      logger.error('[WebhookEndpointPanel] copy failed', { error });
    }
  };

  const apply = async (input: UpdateWebhookEndpointInput, success: string) => {
    try {
      const result = await update.mutateAsync(input);
      if (result.revealedSecrets) setRevealed(result.revealedSecrets);
      toast.success(success);
    } catch (error) {
      logger.error('[WebhookEndpointPanel] update failed', { error });
      toast.error(describeWebhookError(error, t, 'WEBHOOKS.ERRORS.UPDATE'));
    }
  };

  const saveAuth = () => {
    const choice = authChoice(type);
    const editable = { ...config };
    delete editable.secretRef;
    const hasSecret = endpoint.secrets.some((s) => s.ref === secretRef);
    // Same verifier: keep referencing the secret it already has (whatever its ref). A
    // different verifier gets a fresh secret under the panel's own ref.
    const keepsSecret = Boolean(choice.secret) && type === currentType && hasSecret;
    const verifiers = [verifierSpec(type, editable, keepsSecret ? secretRef : PRIMARY_SECRET_REF)];
    const cidrList = cidrs
      .split(/[\s,]+/)
      .map((s) => s.trim())
      .filter(Boolean);
    if (cidrList.length && type !== 'ip_allowlist') {
      verifiers.push(verifierSpec('ip_allowlist', { cidrs: cidrList }));
    }
    const input: UpdateWebhookEndpointInput = { auth: { mode: 'all', verifiers } };
    if (choice.secret) {
      // A different verifier needs a secret in a different format, so it gets a fresh
      // one; the same verifier keeps its secret (rotate it explicitly).
      if (!hasSecret || type !== currentType) {
        if (hasSecret) input.removeSecrets = [secretRef];
        input.addSecrets = [
          'generate' in choice.secret
            ? { ref: PRIMARY_SECRET_REF, generate: choice.secret.generate }
            : { ref: PRIMARY_SECRET_REF, value: providedSecret },
        ];
      }
    } else if (hasSecret) {
      input.removeSecrets = [secretRef];
    }
    void apply(input, t('WEBHOOKS.AUTH.SAVED'));
  };

  const rotateSecret = async () => {
    try {
      const result = await rotate.mutateAsync({
        ref: secretRef,
        graceSeconds: ROTATION_GRACE_SECONDS,
        ...(authChoice(currentType).secret && 'provided' in (authChoice(currentType).secret ?? {})
          ? { value: providedSecret }
          : {}),
      });
      if (result.revealedSecrets) setRevealed(result.revealedSecrets);
      toast.success(t('WEBHOOKS.SECRET.ROTATED'));
    } catch (error) {
      logger.error('[WebhookEndpointPanel] rotate failed', { error });
      toast.error(describeWebhookError(error, t, 'WEBHOOKS.ERRORS.ROTATE'));
    }
  };

  const providedNeeded = (() => {
    const s = authChoice(type).secret;
    return Boolean(s && 'provided' in s);
  })();
  const authSaveDisabled =
    update.isPending || (providedNeeded && type !== currentType && providedSecret.length < 16);

  return (
    <div className="flex flex-col gap-4" data-testid="webhook-endpoint-panel">
      <div className="flex flex-col gap-2">
        <div className="flex items-center gap-2">
          <Badge variant={STATUS_VARIANT[status]}>
            {t(`WEBHOOKS.STATUS.${status.toUpperCase()}`)}
          </Badge>
          <span className="text-xs text-[var(--color-text-secondary)]">
            {t(`WEBHOOKS.STATUS_HELP.${status.toUpperCase()}`)}
          </span>
        </div>
        <div className="flex items-center gap-2">
          <code
            ref={urlRef}
            tabIndex={-1}
            aria-label={t('WEBHOOKS.URL_LABEL')}
            className="min-w-0 flex-1 overflow-x-auto rounded-md border border-border bg-surface px-2 py-1 font-mono text-xs focus:outline-none focus-visible:ring-2 focus-visible:ring-primary"
            data-testid="webhook-url"
          >
            {endpoint.url || t('WEBHOOKS.URL_PENDING')}
          </code>
          <Button
            variant="secondary"
            size="sm"
            onPress={copyUrl}
            aria-label={t('WEBHOOKS.COPY_URL')}
            isDisabled={!endpoint.url}
          >
            {copied ? (
              <Check className="h-4 w-4" aria-hidden="true" />
            ) : (
              <Copy className="h-4 w-4" aria-hidden="true" />
            )}
          </Button>
        </div>
        {canUpdate && status !== 'revoked' && status !== 'expired' && (
          <Switch
            isSelected={endpoint.status !== 'disabled'}
            onChange={(on) =>
              void apply(
                { status: on ? 'active' : 'disabled' },
                on ? t('WEBHOOKS.ENABLED') : t('WEBHOOKS.DISABLED_TOAST')
              )
            }
            isDisabled={update.isPending}
          >
            {t('WEBHOOKS.ENABLE_SWITCH')}
          </Switch>
        )}
      </div>

      {Object.entries(revealed).map(([ref, value]) => (
        <SecretOnce
          key={ref}
          label={ref}
          value={value}
          onDismiss={() =>
            setRevealed((r) => Object.fromEntries(Object.entries(r).filter(([k]) => k !== ref)))
          }
        />
      ))}

      <Accordion>
        <AccordionItem id="auth" title={t('WEBHOOKS.SECTIONS.AUTH')}>
          <div className="flex flex-col gap-3">
            <AuthChoiceFields
              allowed={allowed}
              type={type}
              config={config}
              onTypeChange={(next) => {
                setType(next);
                setConfig(next === currentType ? (primary?.config ?? {}) : {});
              }}
              onConfigChange={setConfig}
              providedSecret={providedSecret}
              onProvidedSecretChange={setProvidedSecret}
            />
            {type !== 'ip_allowlist' && (
              <TextArea
                label={t('WEBHOOKS.AUTH.ALSO_IP')}
                rows={2}
                value={cidrs}
                onChange={setCidrs}
                placeholder="203.0.113.0/24"
              />
            )}
            {canUpdate && (
              <div className="flex flex-wrap gap-2">
                <Button
                  variant="primary"
                  size="sm"
                  onPress={saveAuth}
                  isDisabled={authSaveDisabled}
                >
                  {t('WEBHOOKS.AUTH.SAVE')}
                </Button>
                {endpoint.secrets.some((s) => s.ref === secretRef) && (
                  <Button
                    variant="outline"
                    size="sm"
                    onPress={rotateSecret}
                    isDisabled={rotate.isPending}
                  >
                    <KeyRound className="mr-1 h-4 w-4" aria-hidden="true" />
                    {t('WEBHOOKS.SECRET.ROTATE')}
                  </Button>
                )}
              </div>
            )}
            <pre className="overflow-x-auto rounded bg-[var(--surface-raised-bg)] p-2 font-mono text-[11px]">
              {curlExample(endpoint.url, currentType)}
            </pre>
          </div>
        </AccordionItem>
        <AccordionItem id="mapping" title={t('WEBHOOKS.SECTIONS.MAPPING')}>
          <MappingEditor
            value={endpoint.mapping}
            isSaving={update.isPending}
            onSave={(mapping) => void apply({ mapping }, t('WEBHOOKS.MAPPING.SAVED'))}
          />
        </AccordionItem>
        {canUpdate && (
          <AccordionItem id="test" title={t('WEBHOOKS.SECTIONS.TEST')}>
            <WebhookTestConsole endpointId={endpoint.endpointId} />
          </AccordionItem>
        )}
        <AccordionItem id="deliveries" title={t('WEBHOOKS.SECTIONS.DELIVERIES')}>
          <WebhookDeliveries endpointId={endpoint.endpointId} canReplay={canUpdate} />
        </AccordionItem>
      </Accordion>
    </div>
  );
}
