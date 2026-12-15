/**
 * SourceSettingsDialog — change a watched source's settings.
 *
 * Saves through the same idempotent `PUT /connectors/{id}/sources/{ref}` that watches a
 * source, with `config` only: the label is kept, the connector observes the source again
 * right away, and from that observation on the source is divided and announced as the
 * new settings say. Assets already derived are kept.
 */

import { useState } from 'react';
import { useI18n } from '@/i18n';
import { Button, Dialog, toast } from '@/shared/components/ui/primitives';
import { ApiError } from '@/shared/api';
import { useWatchSource } from '../../api/sources';
import type { SourcesKeys } from '../../model/typePages';
import type { ConnectorSource } from '../../types';
import { SourceSettingsForm, type SourceSettingsState } from './SourceSettingsForm';
import type { SourceDeclaration } from './sourceDeclaration';

export interface SourceSettingsDialogProps {
  connectorId: string;
  declaration: SourceDeclaration;
  source: ConnectorSource;
  isOpen: boolean;
  onClose: () => void;
  /** The connector type's own wording (`model/typePages`); the generic one when absent. */
  wording?: Pick<SourcesKeys, 'settingsDesc'>;
}

export function SourceSettingsDialog({
  connectorId,
  declaration,
  source,
  isOpen,
  onClose,
  wording,
}: SourceSettingsDialogProps) {
  const { t } = useI18n(['settings', 'common']);
  const watchSource = useWatchSource();
  const [state, setState] = useState<SourceSettingsState>({
    config: { ...(declaration.sourceDefaults ?? {}), ...(source.config ?? {}) },
    isValid: true,
  });
  const [refusal, setRefusal] = useState<unknown>(null);
  const label = source.label || source.sourceRef;

  const handleSave = () => {
    setRefusal(null);
    watchSource.mutate(
      { connectorId, sourceRef: source.sourceRef, config: state.config },
      {
        onSuccess: () => {
          toast.success(t('CONNECTORS.SOURCES.TOAST.SETTINGS_SAVED', { label }));
          onClose();
        },
        onError: (error) => {
          setRefusal(error);
          if (!(ApiError.isApiError(error) && error.details)) {
            toast.error(
              ApiError.isApiError(error) && error.message
                ? error.message
                : t('CONNECTORS.SOURCES.TOAST.SETTINGS_FAILED')
            );
          }
        },
      }
    );
  };

  return (
    <Dialog
      isOpen={isOpen}
      onClose={onClose}
      size="lg"
      aria-label={t('CONNECTORS.SOURCES.SETTINGS_TITLE', { label })}
    >
      <h2 className="mb-1 text-lg font-semibold text-text">
        {t('CONNECTORS.SOURCES.SETTINGS_TITLE', { label })}
      </h2>
      <p className="mb-4 text-sm text-text-secondary">
        {t(wording?.settingsDesc ?? 'CONNECTORS.SOURCES.SETTINGS_DESC')}
      </p>
      <SourceSettingsForm
        declaration={declaration}
        initial={source.config}
        onChange={setState}
        refusal={refusal}
      />
      <div className="mt-6 flex justify-end gap-2">
        <Button variant="ghost" onPress={onClose} isDisabled={watchSource.isPending}>
          {t('common:ACTIONS.CANCEL')}
        </Button>
        <Button
          onPress={handleSave}
          isDisabled={!state.isValid || watchSource.isPending}
          isPending={watchSource.isPending}
          data-testid="save-source-settings"
        >
          {t('common:ACTIONS.SAVE')}
        </Button>
      </div>
    </Dialog>
  );
}
