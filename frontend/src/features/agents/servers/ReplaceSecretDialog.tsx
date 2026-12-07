/**
 * ReplaceSecretDialog (path G): a new API key or client secret
 * for a server, written to its secret through PATCH; the value is cleared once
 * sent and never shown again. The server is checked again afterwards.
 */
import { useState } from 'react';
import { useQueryClient } from '@tanstack/react-query';
import { useI18n } from '@/i18n';
import { api } from '@/shared/api';
import { Button, Dialog, Input } from '@/shared/components/ui/primitives';
import { serverKeys, type McpServer } from './serversApi';

export function ReplaceSecretButton({ server }: { server: McpServer }) {
  const { t } = useI18n(['agents']);
  const queryClient = useQueryClient();
  const kind = server.credentialProfile?.kind;
  const [open, setOpen] = useState(false);
  const [value, setValue] = useState('');
  const [saving, setSaving] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [done, setDone] = useState(false);
  if (kind !== 'api-key' && kind !== 'user-delegated' && kind !== 'm2m') return null;
  const isKey = kind === 'api-key';
  const label = isKey
    ? t('agents:SECRET.REPLACE_KEY', { defaultValue: 'Replace key' })
    : t('agents:SECRET.REPLACE_SECRET', { defaultValue: 'Replace secret' });

  const save = async () => {
    setSaving(true);
    setError(null);
    try {
      await api.patch(`agents/mcp-servers/${encodeURIComponent(server.id)}`, {
        credentialProfile: isKey ? { apiKey: value } : { clientSecret: value },
      });
      setValue('');
      setDone(true);
      setOpen(false);
      await queryClient.invalidateQueries({ queryKey: serverKeys.all });
    } catch {
      setError(t('agents:SECRET.FAILED', { defaultValue: "It wasn't replaced. Try again." }));
    } finally {
      setSaving(false);
    }
  };

  return (
    <>
      <Button size="sm" variant="ghost" onPress={() => setOpen(true)}>
        {label}
      </Button>
      {done && (
        <span role="status" className="text-xs">
          {t('agents:SECRET.DONE', { defaultValue: 'Replaced. The server is checked again.' })}
        </span>
      )}
      <Dialog isOpen={open} onClose={() => setOpen(false)} aria-label={label}>
        <div className="flex flex-col gap-3">
          <h2 className="font-medium">{label}</h2>
          <Input
            type="password"
            label={
              isKey
                ? t('agents:WIZARD.API_KEY', { defaultValue: 'API key' })
                : t('agents:WIZARD.CLIENT_SECRET', { defaultValue: 'Client secret' })
            }
            value={value}
            onChange={setValue}
          />
          <p className="text-xs opacity-70">
            {t('agents:WIZARD.SECRET_NOTE', {
              defaultValue: 'It is stored encrypted and never shown again.',
            })}
          </p>
          {error && <p role="alert">{error}</p>}
          <div className="flex justify-end gap-2">
            <Button variant="ghost" onPress={() => setOpen(false)}>
              {t('agents:SERVERS.CANCEL', { defaultValue: 'Cancel' })}
            </Button>
            <Button variant="primary" isDisabled={!value || saving} onPress={() => void save()}>
              {t('agents:SECRET.SAVE', { defaultValue: 'Replace' })}
            </Button>
          </div>
        </div>
      </Dialog>
    </>
  );
}
