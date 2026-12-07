/**
 * ApiKeySecretReveal
 *
 * Renders a one-time plaintext API key secret inside a prominent warning block
 * with a copy-to-clipboard control. The secret is returned exactly once by the
 * backend (create / rotate) and can never be retrieved again, so this surface
 * makes that explicit and never persists the value.
 */

import { useState } from 'react';
import { AlertTriangle, Check, Copy } from 'lucide-react';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { Button } from '@/config/design-system';

interface ApiKeySecretRevealProps {
  secret: string;
  /** Optional server-provided warning; falls back to a localized default. */
  warning?: string;
}

export function ApiKeySecretReveal({ secret, warning }: ApiKeySecretRevealProps) {
  const { t } = useI18n(['settings', 'common']);
  const [copied, setCopied] = useState(false);

  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(secret);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch (err) {
      logger.error('[ApiKeySecretReveal] Copy failed', { error: err });
    }
  };

  return (
    <div className="rounded-lg border border-status-warning-text/40 bg-status-warning-bg p-4">
      <div className="flex items-start gap-2">
        <AlertTriangle
          className="mt-0.5 h-5 w-5 shrink-0 text-status-warning-text"
          aria-hidden="true"
        />
        <div className="min-w-0 flex-1">
          <p className="text-sm font-semibold text-status-warning-text">
            {t('API_KEYS.SECRET.TITLE')}
          </p>
          <p className="mt-1 text-sm text-status-warning-text/90">
            {warning ?? t('API_KEYS.SECRET.WARNING')}
          </p>
        </div>
      </div>

      <div className="mt-3 flex items-center gap-2">
        <code className="min-w-0 flex-1 overflow-x-auto rounded-md border border-border bg-surface px-3 py-2 font-mono text-sm text-text">
          {secret}
        </code>
        <Button
          variant="secondary"
          size="sm"
          onPress={handleCopy}
          aria-label={t('API_KEYS.SECRET.COPY')}
        >
          {copied ? (
            <Check className="h-4 w-4" aria-hidden="true" />
          ) : (
            <Copy className="h-4 w-4" aria-hidden="true" />
          )}
          <span className="ml-1">
            {copied ? t('API_KEYS.SECRET.COPIED') : t('common:ACTIONS.COPY')}
          </span>
        </Button>
      </div>
    </div>
  );
}
