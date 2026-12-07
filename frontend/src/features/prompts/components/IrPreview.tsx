/**
 * IrPreview — compile the draft and render the intermediate representation.
 *
 * The IR is the contract boundary: the Models Service reads a
 * `CompileResult` and nothing else about the prompt. So this preview deliberately
 * shows the *whole* result rather than a chat transcript — the parts of each
 * message by type, the tool definitions, the resolved output schema, the bindings
 * still awaiting values, and which slots were redacted. Those are exactly the fields
 * that decide whether an invocation will route and succeed, and they are invisible
 * in a rendered-text view.
 *
 * Slot values are supplied as JSON because `/compile` accepts slots only; a
 * `variables` key would be a 422 naming the unknown field rather than a silently
 * empty render.
 */

import { useState } from 'react';
import { Play } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button, Chip, Surface, TextArea } from '@/shared/components/ui/primitives';
import { useCompileDraft } from '../api';
import type { CompileResult, IrMessage, IrPart } from '../types';
import { contentTypeLabelKey, roleLabelKey } from '../utils/labels';

interface IrPreviewProps {
  promptId: string;
  canExecute: boolean;
}

export function IrPreview({ promptId, canExecute }: IrPreviewProps) {
  const { t } = useI18n('prompts');
  const compileMutation = useCompileDraft(promptId);
  const [slotsText, setSlotsText] = useState('{}');
  const [jsonError, setJsonError] = useState(false);
  const [result, setResult] = useState<CompileResult | null>(null);

  const handleCompile = () => {
    let slots: Record<string, unknown>;
    try {
      const parsed: unknown = slotsText.trim() ? JSON.parse(slotsText) : {};
      if (parsed === null || typeof parsed !== 'object' || Array.isArray(parsed)) {
        setJsonError(true);
        return;
      }
      slots = parsed as Record<string, unknown>;
    } catch {
      setJsonError(true);
      return;
    }
    setJsonError(false);
    compileMutation.mutate(
      { slots },
      {
        onSuccess: setResult,
        // A failed compile must not keep showing the previous run's IR as if
        // it were the current draft's output.
        onError: () => setResult(null),
      }
    );
  };

  const compileError = compileMutation.isError
    ? compileMutation.error instanceof Error && compileMutation.error.message
      ? compileMutation.error.message
      : t('PREVIEW.COMPILE_FAILED_GENERIC')
    : null;

  return (
    <Surface variant="card" className="space-y-4 p-5">
      <div>
        <h3 className="text-sm font-medium text-text">{t('PREVIEW.TITLE')}</h3>
        <p className="mt-0.5 text-xs text-text-secondary">{t('PREVIEW.SUBTITLE')}</p>
      </div>

      <TextArea
        label={t('PREVIEW.SLOTS_JSON')}
        value={slotsText}
        onChange={(value) => {
          setSlotsText(value);
          if (jsonError) setJsonError(false);
        }}
        placeholder={t('PREVIEW.SLOTS_PLACEHOLDER')}
        rows={4}
      />
      {jsonError ? (
        <p className="text-xs text-status-error-text">{t('PREVIEW.INVALID_JSON')}</p>
      ) : null}

      <div className="flex justify-end">
        <Button
          variant="secondary"
          size="sm"
          onPress={handleCompile}
          isDisabled={!canExecute || compileMutation.isPending}
          isPending={compileMutation.isPending}
        >
          <Play className="mr-1 h-4 w-4" />
          {t('PREVIEW.COMPILE')}
        </Button>
      </div>

      {compileError ? (
        <div className="rounded-lg bg-status-error-bg px-3 py-2">
          <p className="text-xs font-semibold text-status-error-text">
            {t('PREVIEW.COMPILE_FAILED')}
          </p>
          <p className="text-xs text-status-error-text">{compileError}</p>
        </div>
      ) : null}

      {result ? (
        <CompiledResult result={result} />
      ) : compileError ? null : (
        <p className="text-sm text-text-secondary">{t('PREVIEW.EMPTY')}</p>
      )}
    </Surface>
  );
}

// Result

function CompiledResult({ result }: { result: CompileResult }) {
  const { t } = useI18n('prompts');

  return (
    <div className="space-y-4">
      <div className="flex flex-wrap gap-2">
        <Chip size="sm" className="bg-surface text-text-secondary">
          {t('PREVIEW.ESTIMATED_TOKENS')}{' '}
          <span className="text-text">{result.ir.estimatedTokens}</span>
        </Chip>
        <Chip size="sm" className="bg-surface text-text-secondary">
          {t('PREVIEW.VERSION')} <span className="text-text">{result.version}</span>
        </Chip>
        {result.redactedSlots.length > 0 ? (
          <Chip size="sm" className="bg-status-warning-bg text-status-warning-text">
            {t('PREVIEW.REDACTED_SLOTS', { names: result.redactedSlots.join(', ') })}
          </Chip>
        ) : null}
      </div>

      {/* Awaiting bindings come first: they are the reason a compile that "worked"
          still cannot be invoked, so burying them under the messages hides the
          actionable part of the result. */}
      {result.awaitingBindings.length > 0 ? (
        <div className="space-y-1 rounded-lg bg-status-warning-bg px-3 py-2">
          <p className="text-xs font-semibold text-status-warning-text">
            {t('PREVIEW.AWAITING_BINDINGS')}
          </p>
          {result.awaitingBindings.map((binding) => (
            <p
              key={`${binding.bindingType}-${binding.placeholder}`}
              className="text-xs text-status-warning-text"
            >
              <span className="font-mono">{binding.placeholder}</span>
              {' — '}
              {binding.bindingType}
              {binding.required ? ` (${t('EDITOR.REQUIRED')})` : ''}
              {binding.description ? ` · ${binding.description}` : ''}
            </p>
          ))}
        </div>
      ) : null}

      <div className="space-y-2">
        {result.ir.messages.map((message, index) => (
          <IrMessageView key={`${message.role}-${index}`} message={message} />
        ))}
      </div>

      {result.ir.entityAnchors.length > 0 ? (
        <div className="space-y-1">
          <span className="text-xs font-semibold text-text-secondary">
            {t('PREVIEW.ENTITY_ANCHORS')}
          </span>
          <div className="flex flex-wrap gap-1">
            {result.ir.entityAnchors.map((anchor) => (
              <Chip key={anchor.name} size="sm" className="bg-surface text-text-secondary">
                {anchor.name}
              </Chip>
            ))}
          </div>
        </div>
      ) : null}

      {result.toolDefinitions.length > 0 ? (
        <div className="space-y-2">
          <span className="text-xs font-semibold text-text-secondary">
            {t('PREVIEW.TOOL_DEFINITIONS')}
          </span>
          {result.toolDefinitions.map((tool) => (
            <div key={tool.name} className="rounded-lg border border-border p-2">
              <p className="text-xs font-medium text-text">{tool.name}</p>
              {tool.description ? (
                <p className="text-xs text-text-secondary">{tool.description}</p>
              ) : null}
              <JsonBlock value={tool.inputSchema} />
            </div>
          ))}
        </div>
      ) : null}

      {result.resolvedOutputSchema ? (
        <div className="space-y-1">
          <span className="text-xs font-semibold text-text-secondary">
            {t('PREVIEW.RESOLVED_OUTPUT_SCHEMA')}
          </span>
          <p className="text-xs text-text-secondary">{t('PREVIEW.RESOLVED_OUTPUT_SCHEMA_HINT')}</p>
          <JsonBlock value={result.resolvedOutputSchema} />
        </div>
      ) : null}
    </div>
  );
}

// One IR message

function IrMessageView({ message }: { message: IrMessage }) {
  const { t } = useI18n('prompts');

  return (
    <div className="rounded-lg border border-border/50 bg-surface/50 p-3">
      <div className="mb-2 flex items-center gap-2">
        <span className="text-xs font-semibold uppercase text-text-secondary">
          {t(roleLabelKey(message.role))}
        </span>
        <span className="text-xs text-text-secondary">
          {t('PREVIEW.PART_COUNT', { count: message.parts.length })}
        </span>
      </div>
      <div className="space-y-2">
        {message.parts.map((part, index) => (
          <IrPartView key={`${part.type}-${index}`} part={part} />
        ))}
      </div>
    </div>
  );
}

/**
 * One IR part, rendered by type.
 *
 * A part is not always text — it can be a media reference, an entity anchor, or an
 * embedded schema — and flattening all of them to a string is precisely the v1
 * behaviour that made it impossible to tell whether a multimodal prompt had actually
 * produced an image part.
 */
function IrPartView({ part }: { part: IrPart }) {
  const { t } = useI18n('prompts');

  return (
    <div className="space-y-1">
      <div className="flex flex-wrap items-center gap-2">
        <Chip size="sm" className="bg-surface text-text-secondary">
          {t(contentTypeLabelKey(part.type))}
        </Chip>
        {part.entityName ? (
          <Chip size="sm" className="bg-status-info-bg text-status-info-text">
            {part.entityName}
          </Chip>
        ) : null}
        {part.cacheable ? (
          <Chip size="sm" className="bg-surface text-text-secondary">
            {t('EDITOR.CACHEABLE')}
          </Chip>
        ) : null}
      </div>

      {part.text ? (
        <pre className="whitespace-pre-wrap break-words font-sans text-sm text-text">
          {part.text}
        </pre>
      ) : null}

      {part.mediaUrl ? (
        <p className="break-all font-mono text-xs text-text-secondary">
          {part.mediaUrl}
          {part.mediaType ? ` (${part.mediaType})` : ''}
        </p>
      ) : null}

      {part.jsonSchema ? <JsonBlock value={part.jsonSchema} /> : null}
    </div>
  );
}

/** Pretty-printed opaque JSON; never re-keyed, so it reads as the wire sends it. */
function JsonBlock({ value }: { value: Record<string, unknown> }) {
  let text: string;
  try {
    text = JSON.stringify(value, null, 2);
  } catch {
    text = '';
  }
  return (
    <pre className="max-h-64 overflow-auto rounded-lg bg-surface p-2 font-mono text-xs text-text">
      {text}
    </pre>
  );
}
