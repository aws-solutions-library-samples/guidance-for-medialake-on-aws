/**
 * Source view: the whole prompt as YAML in the template `body.yaml` shape —
 * the draft or a published version — with Copy and Download, and Import, which
 * creates a new prompt from a `body.yaml` the author pastes or drops in. Validation
 * happens on the server (`POST /prompts/import` validates as a draft), so the
 * browser needs no YAML parser of its own.
 */

import { useEffect, useState } from 'react';
import { useNavigate } from '@tanstack/react-router';
import { useI18n } from '@/i18n';
import { Button, Dialog, Spinner, TextArea, toast } from '@/shared/components/ui/primitives';
import { logger } from '@/utils/logger';
import { exportPromptYaml, useImportPrompt } from '../api';

interface SourceDialogProps {
  promptId: string;
  slug: string;
  version?: string;
  onClose: () => void;
}

export function SourceDialog({ promptId, slug, version, onClose }: SourceDialogProps) {
  const { t } = useI18n(['prompts', 'common']);
  const navigate = useNavigate();
  const importPrompt = useImportPrompt();
  const [yaml, setYaml] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [importText, setImportText] = useState('');

  useEffect(() => {
    let cancelled = false;
    exportPromptYaml(promptId, version)
      .then((text) => {
        if (!cancelled) setYaml(text);
      })
      .catch((e: unknown) => {
        logger.error('[Prompt] Export failed', {
          message: e instanceof Error ? e.message : String(e),
        });
        if (!cancelled) setError(t('SOURCE.EXPORT_FAILED'));
      });
    return () => {
      cancelled = true;
    };
  }, [promptId, version, t]);

  const download = () => {
    if (!yaml) return;
    const blob = new Blob([yaml], { type: 'application/yaml' });
    const url = URL.createObjectURL(blob);
    const a = document.createElement('a');
    a.href = url;
    a.download = `${slug || promptId}${version ? `-${version}` : ''}.yaml`;
    a.click();
    URL.revokeObjectURL(url);
  };

  const copy = async () => {
    if (!yaml) return;
    try {
      await navigator.clipboard.writeText(yaml);
      toast.success(t('SOURCE.COPIED'));
    } catch {
      toast.error(t('SOURCE.COPY_FAILED'));
    }
  };

  return (
    <Dialog isOpen onClose={onClose} size="xl" aria-label={t('SOURCE.TITLE')}>
      <div className="flex flex-col gap-4" data-testid="source-dialog">
        <h2 className="text-lg font-semibold text-text">{t('SOURCE.TITLE')}</h2>
        {error && <p className="text-sm text-status-error-text">{error}</p>}
        {yaml === null && !error ? (
          <Spinner size="md" />
        ) : (
          <pre className="max-h-[50vh] overflow-auto rounded-lg border border-border bg-surface-elevated-bg p-3 font-mono text-xs text-text">
            {yaml}
          </pre>
        )}
        <div className="flex flex-wrap gap-2">
          <Button size="sm" variant="secondary" onPress={copy} isDisabled={!yaml}>
            {t('SOURCE.COPY')}
          </Button>
          <Button size="sm" variant="secondary" onPress={download} isDisabled={!yaml}>
            {t('SOURCE.DOWNLOAD')}
          </Button>
        </div>
        <details>
          <summary className="cursor-pointer text-sm font-medium text-text">
            {t('SOURCE.IMPORT')}
          </summary>
          <p className="mt-1 text-xs text-text-secondary">{t('SOURCE.IMPORT_HELP')}</p>
          <TextArea
            aria-label={t('SOURCE.IMPORT')}
            rows={8}
            textAreaClassName="font-mono text-xs"
            value={importText}
            onChange={setImportText}
          />
          <div className="mt-2 flex justify-end">
            <Button
              size="sm"
              variant="primary"
              isDisabled={!importText.trim() || importPrompt.isPending}
              isPending={importPrompt.isPending}
              onPress={() =>
                importPrompt.mutate(importText, {
                  onSuccess: (created) => {
                    toast.success(t('SOURCE.IMPORTED', { name: created.name }));
                    onClose();
                    navigate({
                      to: '/workflows/prompts/$promptId',
                      params: { promptId: created.promptId },
                    });
                  },
                  onError: (e) =>
                    toast.error(e instanceof Error ? e.message : t('SOURCE.IMPORT_FAILED')),
                })
              }
            >
              {t('SOURCE.IMPORT_AS_NEW')}
            </Button>
          </div>
        </details>
        <div className="flex justify-end">
          <Button variant="ghost" onPress={onClose}>
            {t('common:CLOSE')}
          </Button>
        </div>
      </div>
    </Dialog>
  );
}
