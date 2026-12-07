/**
 * AuthChoiceFields — pick how an endpoint authenticates, and fill in that choice's
 * settings. Controlled: the parent owns `type` and `config`.
 */

import { useI18n } from '@/i18n';
import { Input, Select, SelectItem, TextArea } from '@/shared/components/ui/primitives';
import type { WebhookVerifierType } from '../types';
import { AUTH_CHOICES, authChoice } from '../utils/authChoices';

interface AuthChoiceFieldsProps {
  type: WebhookVerifierType;
  config: Record<string, unknown>;
  onTypeChange: (type: WebhookVerifierType) => void;
  onConfigChange: (config: Record<string, unknown>) => void;
  providedSecret?: string;
  onProvidedSecretChange?: (value: string) => void;
  /** Verifier types the tenant may use; others are shown disabled. */
  allowed?: readonly string[] | null;
}

export function AuthChoiceFields({
  type,
  config,
  onTypeChange,
  onConfigChange,
  providedSecret,
  onProvidedSecretChange,
  allowed,
}: AuthChoiceFieldsProps) {
  const { t } = useI18n('settings');
  const choice = authChoice(type);
  const disabledKeys = allowed
    ? AUTH_CHOICES.filter((c) => !allowed.includes(c.type)).map((c) => c.type)
    : [];
  const items = AUTH_CHOICES.map((c) => ({
    id: c.type,
    name: disabledKeys.includes(c.type)
      ? t('WEBHOOKS.AUTH.NOT_ALLOWED', {
          name: t(`WEBHOOKS.AUTH.TYPES.${c.type.toUpperCase()}`),
        })
      : t(`WEBHOOKS.AUTH.TYPES.${c.type.toUpperCase()}`),
  }));

  const set = (key: string, value: unknown) => onConfigChange({ ...config, [key]: value });

  return (
    <div className="flex flex-col gap-3">
      <Select
        label={t('WEBHOOKS.AUTH.METHOD')}
        items={items}
        selectedKey={type}
        disabledKeys={disabledKeys}
        onSelectionChange={(key) => {
          if (key) onTypeChange(key as WebhookVerifierType);
        }}
      >
        {(item) => <SelectItem id={item.id}>{item.name}</SelectItem>}
      </Select>
      <p className="text-xs text-[var(--color-text-secondary)]">
        {t(`WEBHOOKS.AUTH.HELP.${type.toUpperCase()}`)}
      </p>

      {choice.secret && 'provided' in choice.secret && onProvidedSecretChange && (
        <Input
          label={t('WEBHOOKS.AUTH.PROVIDED_SECRET')}
          type="password"
          value={providedSecret ?? ''}
          onChange={onProvidedSecretChange}
          autoFocus
        />
      )}

      {choice.editable.map((key) =>
        key === 'cidrs' ? (
          <TextArea
            key={key}
            label={t('WEBHOOKS.AUTH.FIELDS.CIDRS')}
            rows={3}
            value={((config.cidrs as string[] | undefined) ?? []).join('\n')}
            onChange={(value) =>
              set(
                'cidrs',
                value
                  .split(/[\s,]+/)
                  .map((s) => s.trim())
                  .filter(Boolean)
              )
            }
            placeholder="203.0.113.0/24"
          />
        ) : key === 'encoding' ? (
          <Select
            key={key}
            label={t('WEBHOOKS.AUTH.FIELDS.ENCODING')}
            items={[
              { id: 'hex', name: 'hex' },
              { id: 'base64', name: 'base64' },
            ]}
            selectedKey={String(config.encoding ?? 'hex')}
            onSelectionChange={(k) => k && set('encoding', k)}
          >
            {(item) => <SelectItem id={item.id}>{item.name}</SelectItem>}
          </Select>
        ) : (
          <Input
            key={key}
            label={t(`WEBHOOKS.AUTH.FIELDS.${key.replace(/([A-Z])/g, '_$1').toUpperCase()}`)}
            value={String(config[key] ?? '')}
            onChange={(value) => set(key, value)}
          />
        )
      )}

      {type === 'url_secret' && disabledKeys.includes('url_secret') && (
        <p role="note" className="text-xs text-[var(--color-text-secondary)]">
          {t('WEBHOOKS.AUTH.URL_SECRET_DISABLED_HELP')}
        </p>
      )}
      {type === 'url_secret' && (
        <p
          role="note"
          className="rounded-md bg-status-warning-bg p-2 text-xs text-status-warning-text"
        >
          {t('WEBHOOKS.AUTH.URL_SECRET_WARNING')}
        </p>
      )}
    </div>
  );
}
