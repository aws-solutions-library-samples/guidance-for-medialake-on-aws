/**
 * EditIntegrationDialog
 *
 * Edits an integration's METADATA — display name, description, tags and rotation
 * schedule. Credential values are deliberately not editable here: replacing secret
 * material is a rotation (it versions the secret and emits `CredentialRotated`),
 * so it lives in `RotateCredentialsDialog`.
 *
 * Sends the record's `version` for optimistic concurrency; a concurrent edit
 * surfaces as a conflict rather than silently overwriting.
 *
 * Form state is seeded from `integration` by the `useState` initialisers, which only
 * run on mount — so the caller **must** give this a `key` that changes when the
 * dialog opens or the integration changes, otherwise a reopened dialog shows (and can
 * re-submit) the metadata it was first constructed with. `IntegrationsPage` does this.
 */

import { useCallback, useState } from 'react';
import { useI18n } from '@/i18n';
import { Dialog, Button, Input, TextArea, Switch, Badge } from '@/shared/components/ui/primitives';
import { toast } from '@/shared/toast';
import { useUpdateIntegration } from '@/features/integrations/api';
import type { Integration } from '@/features/integrations/types';
import { IntegrationAccessFields } from './IntegrationAccessFields';

export interface EditIntegrationDialogProps {
  isOpen: boolean;
  onClose: () => void;
  integration: Integration;
}

const MAX_TAGS = 20;
const MIN_INTERVAL = 1;
const MAX_INTERVAL = 365;

export function EditIntegrationDialog({
  isOpen,
  onClose,
  integration,
}: EditIntegrationDialogProps) {
  const { t } = useI18n(['integrations', 'common']);
  const updateIntegration = useUpdateIntegration();

  const [displayName, setDisplayName] = useState(integration.displayName ?? '');
  const [description, setDescription] = useState(integration.description ?? '');
  const [tags, setTags] = useState<string[]>(integration.tags ?? []);
  const [nodeTypes, setNodeTypes] = useState<string[]>(integration.nodeTypes ?? []);
  const [allowedHosts, setAllowedHosts] = useState<string[]>(integration.allowedHosts ?? []);
  const [tagInput, setTagInput] = useState('');
  const [rotationEnabled, setRotationEnabled] = useState(
    integration.rotationConfig?.enabled ?? false
  );
  const [intervalDays, setIntervalDays] = useState(
    String(integration.rotationConfig?.intervalDays ?? 90)
  );
  const [error, setError] = useState<string | null>(null);

  const addTag = useCallback(() => {
    const value = tagInput.trim();
    if (!value || tags.includes(value) || tags.length >= MAX_TAGS) return;
    setTags((prev) => [...prev, value]);
    setTagInput('');
  }, [tagInput, tags]);

  const removeTag = useCallback((tag: string) => {
    setTags((prev) => prev.filter((candidate) => candidate !== tag));
  }, []);

  const handleSave = useCallback(() => {
    const interval = Number(intervalDays);
    if (
      rotationEnabled &&
      (!Number.isFinite(interval) || interval < MIN_INTERVAL || interval > MAX_INTERVAL)
    ) {
      setError(t('ERRORS.INVALID_INTERVAL'));
      return;
    }

    updateIntegration.mutate(
      {
        id: integration.integrationId,
        data: {
          displayName,
          description,
          tags,
          nodeTypes,
          allowedHosts,
          // Sent verbatim so a disabled schedule is persisted as disabled rather
          // than being dropped from the payload.
          rotationConfig: {
            enabled: rotationEnabled,
            intervalDays: interval || 90,
            reminderDaysBefore: integration.rotationConfig?.reminderDaysBefore,
          },
          version: integration.version,
        },
      },
      {
        onSuccess: () => {
          toast.success(t('TOAST.UPDATE_SUCCESS'));
          onClose();
        },
        onError: (err: unknown) => {
          const status = (err as { response?: { status?: number } })?.response?.status;
          // 409 means someone else changed the record since it was loaded.
          setError(status === 409 ? t('ERRORS.VERSION_CONFLICT') : t('ERRORS.UPDATE_FAILED'));
        },
      }
    );
  }, [
    intervalDays,
    rotationEnabled,
    updateIntegration,
    integration,
    displayName,
    description,
    tags,
    nodeTypes,
    allowedHosts,
    t,
    onClose,
  ]);

  return (
    <Dialog isOpen={isOpen} onClose={onClose} size="md" aria-label={t('DIALOGS.EDIT_TITLE')}>
      <div className="space-y-4">
        <div>
          <h2 className="text-lg font-semibold text-[var(--color-text)]">
            {t('DIALOGS.EDIT_TITLE')}
          </h2>
          <p className="text-sm text-[var(--color-text-secondary)] mt-1">{integration.name}</p>
        </div>

        <Input
          label={t('FORM.DISPLAY_NAME')}
          value={displayName}
          onChange={setDisplayName}
          maxLength={255}
        />
        <TextArea
          label={t('FORM.DESCRIPTION')}
          value={description}
          onChange={setDescription}
          maxLength={500}
          rows={3}
        />

        <div className="space-y-2">
          <div className="flex gap-2">
            <Input
              label={t('FORM.TAGS')}
              value={tagInput}
              onChange={setTagInput}
              placeholder={t('FORM.TAGS_PLACEHOLDER')}
            />
            <div className="flex items-end">
              <Button variant="ghost" size="sm" onPress={addTag} isDisabled={!tagInput.trim()}>
                {t('common:ACTIONS.ADD')}
              </Button>
            </div>
          </div>
          {tags.length > 0 && (
            <div className="flex flex-wrap gap-2">
              {tags.map((tag) => (
                <Badge key={tag} variant="default">
                  <Button
                    variant="ghost"
                    size="sm"
                    onPress={() => removeTag(tag)}
                    aria-label={`${t('common:ACTIONS.REMOVE')} ${tag}`}
                    className="ml-1"
                  >
                    {tag} ×
                  </Button>
                </Badge>
              ))}
            </div>
          )}
        </div>

        <IntegrationAccessFields
          nodeTypes={nodeTypes}
          onNodeTypesChange={setNodeTypes}
          allowedHosts={allowedHosts}
          onAllowedHostsChange={setAllowedHosts}
        />

        <Switch isSelected={rotationEnabled} onChange={setRotationEnabled}>
          {t('FORM.ROTATION_ENABLED')}
        </Switch>
        {rotationEnabled && (
          <Input
            label={t('FORM.ROTATION_INTERVAL')}
            type="number"
            value={intervalDays}
            onChange={setIntervalDays}
          />
        )}

        {error && <p className="text-sm text-danger">{error}</p>}

        <div className="flex justify-end gap-2">
          <Button variant="ghost" onPress={onClose}>
            {t('common:ACTIONS.CANCEL')}
          </Button>
          <Button variant="primary" onPress={handleSave} isPending={updateIntegration.isPending}>
            {t('common:ACTIONS.SAVE')}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}
