/**
 * JsonEditorField — the node-form adapter around the shared {@link JsonEditor}.
 *
 * Only form plumbing lives here: the descriptor's label and description, the
 * surrounding form's error/touched state, and the canvas typography. The
 * description and error are associated with the editor by id
 * (`aria-describedby`, threaded through `CodeEditor` onto Monaco's own
 * textarea), so the accessible NAME stays the label alone.
 *
 * The parse-and-commit semantics — local text, commit only parsed JSON, so a keystroke
 * that momentarily breaks the syntax cannot clobber the committed object — moved to
 * `@/shared/components/editor` when the template import form needed exactly the same
 * behaviour. Keeping that in one place matters more than the few lines it saves: it is
 * the subtle part, and the bug it prevents (a string replacing an object in a
 * `type: object` field) is invisible until a schema rejects it much later.
 */

import { useId, useRef, useState } from 'react';
import { clsx } from 'clsx';
import { Label } from '@/config/design-system';
import { JsonEditor, type CodeEditorHandle } from '@/shared/components/editor';
import { ReferenceControl, type UpstreamNode } from '../ReferencePicker';
import { jsonInsertion } from '../../utils/jsonReferenceInsertion';
import { useI18n } from '@/i18n';

const EDITOR_HEIGHT = 220;

export interface JsonEditorFieldProps {
  /** Field label, already translated. */
  label: string;
  /** Optional translated description rendered under the editor. */
  description?: string;
  /** Current form value — an object, or a string while it is unparseable. */
  value: unknown;
  /** Called with the PARSED value whenever the text is valid JSON. */
  onChange: (value: unknown) => void;
  required?: boolean;
  disabled?: boolean;
  /** Schema-level error from the surrounding form. */
  error?: string;
  touched?: boolean;
  className?: string;
  /**
   * The nodes this one can read from. When given, the label row offers "Insert a
   * reference", which writes at the CARET: the whole value when the field is
   * empty or already one reference, otherwise inside the JSON — quoted when the
   * caret is not already in a string. See `jsonReferenceInsertion`.
   */
  upstream?: UpstreamNode[];
  referenceLabel?: string;
}

export function JsonEditorField({
  label,
  description,
  value,
  onChange,
  required = false,
  disabled = false,
  error,
  touched = false,
  className,
  upstream,
  referenceLabel,
}: JsonEditorFieldProps) {
  const { t } = useI18n('workflows');
  const [parseError, setParseError] = useState<string | null>(null);
  const editor = useRef<CodeEditorHandle | null>(null);

  // Through the editor, not `onChange`: an edit made there goes on Monaco's undo
  // stack and runs JsonEditor's parse-and-commit path exactly as typing does.
  const insertReference = (reference: string) => {
    const h = editor.current;
    if (!h) return;
    const plan = jsonInsertion(h.getText(), h.getCursorOffset(), reference);
    if (plan.mode === 'replace') h.replaceAll(plan.text);
    else h.insertText(plan.text);
  };
  const baseId = useId();
  const descriptionId = `${baseId}-description`;
  const errorId = `${baseId}-error`;

  const invalid = Boolean(parseError) || Boolean(touched && error);
  const shownError = parseError ? `${t('FORM.INVALID_JSON')}: ${parseError}` : touched && error;

  // The editor's accessible NAME is the label alone; the description and the
  // current error are DESCRIPTIONS, associated by id. (They used to be folded
  // into the label because there was no path to `aria-describedby` on Monaco's
  // internal textarea — `CodeEditor`/`MonacoCodeEditor` now thread one through.)
  const describedBy =
    [description ? descriptionId : null, shownError ? errorId : null].filter(Boolean).join(' ') ||
    undefined;

  return (
    <div className={clsx('flex flex-col gap-1', className)}>
      <div className="flex items-center justify-between gap-2">
        <Label className="text-small font-medium">
          {label}
          {required && <span className="text-danger ml-1">*</span>}
        </Label>
        {!disabled && referenceLabel && (
          <ReferenceControl upstream={upstream} label={referenceLabel} onInsert={insertReference} />
        )}
      </div>

      <JsonEditor
        handleRef={editor}
        value={value}
        onChange={onChange}
        onParseErrorChange={setParseError}
        height={EDITOR_HEIGHT}
        readOnly={disabled}
        ariaLabel={label}
        ariaDescribedBy={describedBy}
        invalid={invalid}
      />

      {description && (
        <p id={descriptionId} className="text-tiny text-wf-text-muted">
          {description}
        </p>
      )}

      {parseError ? (
        <p id={errorId} className="text-tiny text-danger">
          {t('FORM.INVALID_JSON')}
          {': '}
          {parseError}
        </p>
      ) : (
        touched &&
        error && (
          <p id={errorId} className="text-tiny text-danger">
            {error}
          </p>
        )
      )}
    </div>
  );
}

export default JsonEditorField;
