/**
 * Settings → AI assistants: connect Claude Desktop, Claude Code or Amazon Quick to this
 * Media Lake through its MCP endpoint.
 *
 * Visible to every signed-in user: the plugin ZIP is static and carries no credentials,
 * and each assistant acts as the user who signs in, with that user's own permissions.
 */

import { useState } from 'react';
import { Check, Copy, Download } from 'lucide-react';
import { useI18n } from '@/i18n';
import { surfaceClasses } from '@/config/surface';
import { Button, Spinner, toast } from '@/shared/components/ui/primitives';
import { logger } from '@/utils/logger';
import { useQuery } from '@tanstack/react-query';
import { Link } from '@tanstack/react-router';
import { usePermission } from '@/authorization';
import { api } from '@/shared/api';
import { useMcpAccess } from '../api/useMcpAccess';

interface ExternalClientsStatus {
  enabled: boolean;
  allowedToolIds: string[];
}

/**
 * The tenant's MCP client switch: MCP clients connect through the external
 * gateway, which needs a tenant administrator to turn them on and choose their tools.
 * A user who may not read the policy is told who decides, and still gets the plugin.
 */
function TenantStatus() {
  const { t } = useI18n('settings');
  const { can } = usePermission();
  const status = useQuery({
    queryKey: ['agents', 'policy', 'external-clients'],
    queryFn: async () =>
      ((await api.get<{ data: { externalClients?: ExternalClientsStatus } }>('agents/policy')).data
        .externalClients ?? { enabled: false, allowedToolIds: [] }) as ExternalClientsStatus,
    retry: false,
    staleTime: 60_000,
  });
  const admin = can('manage', 'Agent');
  if (status.isLoading) return null;
  const text = status.isError
    ? t('AI_ASSISTANTS.TENANT.UNKNOWN', {
        defaultValue:
          'Your tenant administrator decides whether Claude and other MCP clients may connect, and which tools they may use.',
      })
    : status.data?.enabled
      ? t('AI_ASSISTANTS.TENANT.ON', {
          defaultValue: 'MCP clients are on for your tenant: {{count}} tools allowed.',
          count: status.data.allowedToolIds.length,
        })
      : t('AI_ASSISTANTS.TENANT.OFF', {
          defaultValue:
            'Your tenant has not turned on access for Claude and other MCP clients yet, so the plugin cannot connect until an administrator does.',
        });
  return (
    <div
      className={`${surfaceClasses('card')} flex flex-wrap items-center justify-between gap-2 p-4`}
      role="status"
    >
      <p className="text-sm text-text-secondary">{text}</p>
      {admin && (
        <Link to="/settings/agents" className="text-sm font-medium underline">
          {status.data?.enabled
            ? t('AI_ASSISTANTS.TENANT.MANAGE', { defaultValue: 'Choose the tools' })
            : t('AI_ASSISTANTS.TENANT.TURN_ON', { defaultValue: 'Turn it on' })}
        </Link>
      )}
    </div>
  );
}

function CopyField({ value, label }: { value: string; label: string }) {
  const { t } = useI18n('settings');
  const [copied, setCopied] = useState(false);
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(value);
      setCopied(true);
      window.setTimeout(() => setCopied(false), 1500);
    } catch (error) {
      logger.warn('[AiAssistants] clipboard write failed', { error });
      toast.error(t('AI_ASSISTANTS.COPY_FAILED'));
    }
  };
  return (
    <div className="flex items-center gap-2">
      <code
        className={`${surfaceClasses('input')} flex-1 truncate px-3 py-2 text-sm`}
        title={value}
        data-testid="ai-assistants-copy-value"
      >
        {value}
      </code>
      <Button variant="outline" size="sm" onPress={() => void copy()} aria-label={label}>
        {copied ? (
          <Check className="h-4 w-4" aria-hidden="true" />
        ) : (
          <Copy className="h-4 w-4" aria-hidden="true" />
        )}
        {copied ? t('AI_ASSISTANTS.COPIED') : t('AI_ASSISTANTS.COPY')}
      </Button>
    </div>
  );
}

function Steps({ items }: { items: string[] }) {
  return (
    <ol className="list-decimal space-y-1 pl-5 text-sm text-text-secondary">
      {items.map((s) => (
        <li key={s}>{s}</li>
      ))}
    </ol>
  );
}

export function AiAssistantsPanel() {
  const { t } = useI18n('settings');
  const { data, isLoading } = useMcpAccess();

  if (isLoading) {
    return (
      <div className="flex justify-center p-8">
        <Spinner />
      </div>
    );
  }

  if (!data?.enabled) {
    return (
      <div className={`${surfaceClasses('card')} p-4`}>
        <p className="text-sm text-text-secondary">{t('AI_ASSISTANTS.DISABLED')}</p>
      </div>
    );
  }

  return (
    <div className="space-y-4">
      <TenantStatus />
      <div
        className={`${surfaceClasses('card')} space-y-3 p-4`}
        data-onboarding="ai-assistants-plugin"
      >
        <div>
          <h3 className="text-base font-semibold text-text">{t('AI_ASSISTANTS.PLUGIN.TITLE')}</h3>
          <p className="text-sm text-text-secondary">{t('AI_ASSISTANTS.PLUGIN.DESC')}</p>
        </div>
        <a
          href={data.pluginZipUrl}
          download="media-lake-claude-plugin.zip"
          className="inline-flex items-center gap-2 rounded-md bg-primary px-3 py-2 text-sm font-medium text-primary-foreground hover:bg-primary/90"
        >
          <Download className="h-4 w-4" aria-hidden="true" />
          {t('AI_ASSISTANTS.PLUGIN.DOWNLOAD')}
        </a>
        <p className="text-xs text-text-secondary">{t('AI_ASSISTANTS.PLUGIN.NO_SECRETS')}</p>
      </div>

      <div className={`${surfaceClasses('card')} space-y-3 p-4`}>
        <div>
          <h3 className="text-base font-semibold text-text">{t('AI_ASSISTANTS.URL.TITLE')}</h3>
          <p className="text-sm text-text-secondary">{t('AI_ASSISTANTS.URL.DESC')}</p>
        </div>
        <CopyField value={data.mcpUrl} label={t('AI_ASSISTANTS.URL.COPY_LABEL')} />
      </div>

      <div className="grid gap-4 md:grid-cols-3">
        <section className={`${surfaceClasses('card')} space-y-2 p-4`}>
          <h4 className="font-semibold text-text">{t('AI_ASSISTANTS.CLAUDE_DESKTOP.TITLE')}</h4>
          <Steps
            items={[
              t('AI_ASSISTANTS.CLAUDE_DESKTOP.STEP_1'),
              t('AI_ASSISTANTS.CLAUDE_DESKTOP.STEP_2'),
              t('AI_ASSISTANTS.CLAUDE_DESKTOP.STEP_3'),
            ]}
          />
        </section>
        <section className={`${surfaceClasses('card')} space-y-2 p-4`}>
          <h4 className="font-semibold text-text">{t('AI_ASSISTANTS.CLAUDE_CODE.TITLE')}</h4>
          <Steps
            items={[
              t('AI_ASSISTANTS.CLAUDE_CODE.STEP_1'),
              t('AI_ASSISTANTS.CLAUDE_CODE.STEP_2'),
              t('AI_ASSISTANTS.CLAUDE_CODE.STEP_3'),
            ]}
          />
        </section>
        <section className={`${surfaceClasses('card')} space-y-2 p-4`}>
          <h4 className="font-semibold text-text">{t('AI_ASSISTANTS.QUICK.TITLE')}</h4>
          <Steps
            items={[
              t('AI_ASSISTANTS.QUICK.STEP_1'),
              t('AI_ASSISTANTS.QUICK.STEP_2'),
              t('AI_ASSISTANTS.QUICK.STEP_3'),
            ]}
          />
        </section>
      </div>

      <div className={`${surfaceClasses('card')} space-y-2 p-4`}>
        <h4 className="font-semibold text-text">{t('AI_ASSISTANTS.PERMISSIONS.TITLE')}</h4>
        <p className="text-sm text-text-secondary">{t('AI_ASSISTANTS.PERMISSIONS.DESC')}</p>
      </div>
    </div>
  );
}
