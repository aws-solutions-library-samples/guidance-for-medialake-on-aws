/**
 * ModelChip and ModelPicker. The chip names the model the next
 * message will use; the picker lists the chat's models with their modalities.
 * A change applies from the next message, and an answer still streaming keeps
 * its model.
 */
import { useState } from 'react';
import { useAuiState } from '@assistant-ui/react';
import { useI18n } from '@/i18n';
import { Button, Checkbox, Popover } from '@/shared/components/ui/primitives';
import { chipLabel, chipModelId } from './modelLabel';
import { useResolvedModel } from './resolvedModels';
import { useChatOptions, useSessionModel, useSetModel } from './useChatOptions';

export function ModelChip({
  sessionId,
  agentName,
}: {
  sessionId: string | null;
  agentName?: string;
}) {
  const { t } = useI18n(['chat']);
  const options = useChatOptions(sessionId);
  const selected = useSessionModel(sessionId);
  const resolved = useResolvedModel(sessionId);
  const setModel = useSetModel(sessionId);
  const running = useAuiState((s) => s.thread.isRunning);
  const [saveAsDefault, setSaveAsDefault] = useState(false);
  const [note, setNote] = useState<string | null>(null);
  const [pending, setPending] = useState<string | null>(null);
  // The note describes a change that has not happened yet. It clears when the
  // message that uses the new model starts: the next one, or, when the switch was
  // made mid-answer, the one after the answer that was streaming.
  const [noteClearsOn, setNoteClearsOn] = useState<'answer-end' | 'next-start' | null>(null);
  const [wasRunning, setWasRunning] = useState(running);
  if (wasRunning !== running) {
    setWasRunning(running);
    if (noteClearsOn === 'answer-end' && !running) setNoteClearsOn('next-start');
    if (noteClearsOn === 'next-start' && running) {
      setNoteClearsOn(null);
      setNote(null);
    }
  }

  if (!sessionId || !options.data) return null;
  const currentId = pending ?? chipModelId(options.data, resolved, selected.data);
  const label = pending
    ? (options.data.models.find((m) => m.modelProfileId === pending)?.displayName ?? pending)
    : chipLabel(options.data, resolved, selected.data);

  const choose = (modelProfileId: string, close: () => void) => {
    setPending(modelProfileId);
    setModel.mutate(
      { modelProfileId, saveAsDefault },
      {
        onSuccess: () => {
          setNoteClearsOn(running ? 'answer-end' : 'next-start');
          setNote(
            running
              ? t('chat:MODEL.APPLIES_NEXT_STREAMING', {
                  defaultValue: 'Will apply to your next message.',
                })
              : t('chat:MODEL.APPLIES_NEXT', { defaultValue: 'Applies from your next message.' })
          );
        },
        onError: () => {
          setPending(null);
          setNote(
            t('chat:MODEL.UNAVAILABLE', { defaultValue: "That model isn't available any more." })
          );
        },
      }
    );
    close();
  };

  return (
    <div className="flex items-center gap-2">
      <Popover
        trigger={
          <Button
            variant="ghost"
            size="sm"
            aria-label={t('chat:MODEL.CHIP_LABEL', {
              defaultValue: 'Model: {{name}}',
              name: label,
            })}
          >
            {label}
          </Button>
        }
        placement="top start"
      >
        {({ close }) => (
          <div
            className="flex w-64 flex-col gap-1 p-2"
            role="listbox"
            aria-label={t('chat:MODEL.PICKER', { defaultValue: 'Choose a model' })}
          >
            {options.data!.models.length <= 1 && (
              <p className="text-xs opacity-70">
                {t('chat:MODEL.ONLY_ONE', {
                  defaultValue: 'No other models are available for this agent.',
                })}
              </p>
            )}
            {options.data!.models.map((m) => (
              <button
                key={m.modelProfileId}
                type="button"
                role="option"
                aria-selected={m.modelProfileId === currentId}
                className="flex flex-col rounded px-2 py-1 text-left text-sm hover:bg-[var(--color-surface-hover)] aria-selected:font-medium"
                onClick={() => choose(m.modelProfileId, close)}
              >
                <span>{m.displayName}</span>
                {m.modalities?.length ? (
                  <span className="text-xs opacity-70">{m.modalities.join(', ')}</span>
                ) : null}
              </button>
            ))}
            <Checkbox isSelected={saveAsDefault} onChange={setSaveAsDefault}>
              {t('chat:MODEL.SAVE_DEFAULT', {
                defaultValue: 'Make this my default for {{agent}}',
                agent: agentName ?? t('chat:TITLE', { defaultValue: 'AI Assistant' }),
              })}
            </Checkbox>
          </div>
        )}
      </Popover>
      {note && (
        <span role="status" className="text-xs opacity-70">
          {note}
        </span>
      )}
    </div>
  );
}
