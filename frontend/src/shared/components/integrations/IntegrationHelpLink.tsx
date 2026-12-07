/**
 * IntegrationHelpLink
 *
 * "Get an API key" link to a provider's key page, as declared by a node
 * manifest's `help_url`. Opens in a new tab with `rel="noopener noreferrer"` so
 * the provider page gets neither a handle on this window nor the referrer.
 *
 * Renders nothing unless the URL passes `safeHelpUrl` (absolute `https:` only).
 */

import { ExternalLink } from 'lucide-react';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { safeHelpUrl } from './integrationHelpUrl';

export interface IntegrationHelpLinkProps {
  /** Provider page where a key can be obtained. */
  href?: string | null;
  className?: string;
}

export function IntegrationHelpLink({ href, className }: IntegrationHelpLinkProps) {
  const { t } = useI18n('integrations');
  const safeHref = safeHelpUrl(href);
  if (!safeHref) return null;

  return (
    <a
      href={safeHref}
      target="_blank"
      rel="noopener noreferrer"
      aria-label={t('HELP_LINK.ARIA_LABEL')}
      className={clsx(
        'inline-flex items-center gap-1 text-xs font-medium text-primary hover:underline',
        className
      )}
    >
      {t('HELP_LINK.LABEL')}
      <ExternalLink className="h-3 w-3" aria-hidden="true" />
    </a>
  );
}
