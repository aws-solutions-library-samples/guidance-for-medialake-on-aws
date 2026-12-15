/**
 * WebhookTestConsole — verify and map a sample request without publishing anything.
 */

import { useState } from 'react';
import { CheckCircle2, XCircle } from 'lucide-react';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { Button, Switch, TextArea } from '@/shared/components/ui/primitives';
import { JsonView } from '@/shared/components/structured';
import { useTestWebhookEndpoint } from '../api/webhookHooks';

function parseHeaders(text: string): Record<string, string> {
  const headers: Record<string, string> = {};
  for (const line of text.split('\n')) {
    const at = line.indexOf(':');
    if (at > 0) headers[line.slice(0, at).trim()] = line.slice(at + 1).trim();
  }
  return headers;
}

export function WebhookTestConsole({ endpointId }: { endpointId: string }) {
  const { t } = useI18n('settings');
  const test = useTestWebhookEndpoint(endpointId);
  const [headers, setHeaders] = useState('Content-Type: application/json');
  const [body, setBody] = useState('{\n  "hello": "world"\n}');
  const [skipAuth, setSkipAuth] = useState(false);

  const run = async () => {
    try {
      await test.mutateAsync({ headers: parseHeaders(headers), body, skipAuth });
    } catch (error) {
      logger.error('[WebhookTestConsole] test failed', { error });
    }
  };

  const result = test.data;
  return (
    <div className="flex flex-col gap-3">
      <p className="text-xs text-[var(--color-text-secondary)]">{t('WEBHOOKS.TEST.HELP')}</p>
      <TextArea
        label={t('WEBHOOKS.TEST.HEADERS')}
        rows={3}
        value={headers}
        onChange={setHeaders}
        textAreaClassName="font-mono text-xs"
      />
      <TextArea
        label={t('WEBHOOKS.TEST.BODY')}
        rows={6}
        value={body}
        onChange={setBody}
        textAreaClassName="font-mono text-xs"
      />
      <Switch isSelected={skipAuth} onChange={setSkipAuth}>
        {t('WEBHOOKS.TEST.SKIP_AUTH')}
      </Switch>
      <Button
        variant="primary"
        size="sm"
        className="self-start"
        onPress={run}
        isDisabled={test.isPending}
      >
        {t('WEBHOOKS.TEST.RUN')}
      </Button>

      {test.isError && (
        <p role="alert" className="text-xs text-danger">
          {test.error instanceof Error ? test.error.message : t('WEBHOOKS.TEST.ERROR')}
        </p>
      )}
      {result && (
        <div
          className="flex flex-col gap-2 rounded-md border border-border p-3 text-xs"
          aria-live="polite"
        >
          {result.auth && (
            <div>
              <p className="font-semibold">
                {result.auth.ok ? t('WEBHOOKS.TEST.AUTH_OK') : t('WEBHOOKS.TEST.AUTH_FAILED')}
              </p>
              <ul className="mt-1 space-y-0.5">
                {result.auth.verifiers.map((v, i) => (
                  <li key={`${v.type}-${i}`} className="flex items-center gap-1">
                    {v.ok ? (
                      <CheckCircle2 className="h-3.5 w-3.5 text-success" aria-hidden="true" />
                    ) : (
                      <XCircle className="h-3.5 w-3.5 text-danger" aria-hidden="true" />
                    )}
                    <span>
                      {t(`WEBHOOKS.AUTH.TYPES.${v.type.toUpperCase()}`)} — {v.code}
                    </span>
                  </li>
                ))}
              </ul>
            </div>
          )}
          {result.mapping && (
            <div>
              <p className="font-semibold">{t('WEBHOOKS.TEST.MAPPING')}</p>
              {result.mapping.ok ? (
                // The shared tree, opened in full. Not masked: this is the
                // mapped result of the sample the user just typed in themselves.
                <div
                  className="mt-1 max-h-60 overflow-auto rounded bg-[var(--surface-raised-bg)] p-2"
                  data-testid="webhook-mapping"
                >
                  <JsonView
                    value={result.mapping.envelope ?? result.mapping.fields}
                    expandDepth="all"
                    mask={false}
                    ariaLabel={t('WEBHOOKS.TEST.MAPPING')}
                  />
                </div>
              ) : (
                <p className="text-danger">
                  {result.mapping.code}: {result.mapping.message}
                </p>
              )}
            </div>
          )}
        </div>
      )}
    </div>
  );
}
