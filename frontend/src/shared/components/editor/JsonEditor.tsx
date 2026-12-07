/**
 * JsonEditor — a {@link CodeEditor} that emits PARSED JSON, never a string.
 *
 * The chrome is the caller's: label, description, layout and error placement differ
 * between a node config panel and a template import form, and neither should inherit
 * the other's. What is shared is the part that is easy to get wrong, and was:
 *
 * IT COMMITS AN OBJECT, NOT A STRING
 *
 * Both known consumers declare their target `type: object` — a node's `config_schema`
 * for `input_template`, and a template variable substituted whole-value into a
 * resource body. Passing the raw editor text to `onChange` replaces that object with
 * a string on the first keystroke, which the destination's own schema validation then
 * rejects. In the canvas that was a latent corruption, dormant only because nothing
 * rendered those fields; in the import form it would land a string in a published
 * resource body.
 *
 * So: the text being edited is LOCAL state, and the caller's value is updated only
 * with successfully parsed JSON. A keystroke that momentarily breaks the syntax
 * cannot clobber the committed value, and the parse error is reported to the caller
 * as it happens rather than resurfacing later as a schema violation about a field
 * whose contents are no longer on screen.
 *
 * Empty text commits `undefined`, which is what "no value" means to both consumers:
 * an unset node config key, and an unsupplied variable that must fall back to the
 * manifest default.
 */

import { useState, type Ref } from 'react';
import type { CodeEditorHandle } from './codeEditorHandle';
import { CodeEditor } from './CodeEditor';

export interface JsonEditorProps {
  /** Current value — an object/array, or a string while it is unparseable. */
  value: unknown;
  /** Called with the PARSED value when the text is valid JSON, `undefined` when empty. */
  onChange: (value: unknown) => void;
  /**
   * Called whenever the parse state changes: the message while the text is invalid,
   * `null` once it parses. Lets the caller place the message in its own layout.
   */
  onParseErrorChange?: (message: string | null) => void;
  /** Draw the border in the danger colour — combine with the caller's own error state. */
  invalid?: boolean;
  readOnly?: boolean;
  ariaLabel?: string;
  /** Ids of elements describing the editor — see {@link CodeEditor}. */
  ariaDescribedBy?: string;
  height?: number | string;
  className?: string;
  /** Optional handle for cursor-aware edits — see {@link CodeEditorHandle}. */
  handleRef?: Ref<CodeEditorHandle>;
}

/** Render a value as editable text without destroying what the user typed. */
/**
 * A value that is ONE pipeline reference, e.g. `{{nodes.audio_proxy.output.proxy.technical}}`.
 *
 * Not JSON, but a legitimate value for a JSON parameter: the engine resolves it
 * to the upstream object at run time. 600 of the 663 references that shipped
 * pipelines keep in JSON parameters have exactly this shape. Refusing it as a
 * parse error made every such field uneditable — the text could be typed but
 * never committed. Whether a given parameter ACCEPTS a reference is the
 * schema's call (`allow_expression`), made by the form's validation, not here.
 */
export function isWholeReference(text: string): boolean {
  return /^\{\{\s*nodes\.[A-Za-z0-9_-]+\.[^{}]*\}\}$/.test(text.trim());
}

function jsonToText(value: unknown): string {
  if (typeof value === 'string') return value;
  if (value === undefined || value === null) return '';
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    // Circular or otherwise unserialisable: show nothing rather than crash the
    // surrounding panel and take every other field down with it.
    return '';
  }
}

export function JsonEditor({
  value,
  onChange,
  onParseErrorChange,
  invalid = false,
  readOnly = false,
  ariaLabel,
  ariaDescribedBy,
  height = 220,
  className,
  handleRef,
}: JsonEditorProps) {
  // Initialised once. Re-deriving from `value` on every render would reformat the
  // document under the cursor while the user is typing in it.
  const [text, setText] = useState(() => jsonToText(value));
  const [parseError, setParseError] = useState<string | null>(null);

  const report = (message: string | null) => {
    setParseError(message);
    onParseErrorChange?.(message);
  };

  const handleChange = (next: string) => {
    setText(next);

    if (next.trim() === '') {
      report(null);
      onChange(undefined);
      return;
    }

    if (isWholeReference(next)) {
      onChange(next.trim());
      report(null);
      return;
    }
    try {
      onChange(JSON.parse(next));
      report(null);
    } catch (err) {
      // Held back deliberately: committing a string here is the corruption this
      // component exists to prevent. The last valid value stands until it parses.
      report(err instanceof Error ? err.message : String(err));
    }
  };

  /** Pretty-print on blur, but only when the text is known to parse. */
  const handleBlur = () => {
    if (parseError || text.trim() === '') return;
    try {
      setText(JSON.stringify(JSON.parse(text), null, 2));
    } catch {
      // Unreachable while parseError is null; harmless if it ever is not.
    }
  };

  return (
    <div onBlur={handleBlur} className={className}>
      <CodeEditor
        handleRef={handleRef}
        value={text}
        onChange={handleChange}
        language="json"
        height={height}
        readOnly={readOnly}
        ariaLabel={ariaLabel}
        ariaDescribedBy={ariaDescribedBy}
        invalid={invalid || Boolean(parseError)}
      />
    </div>
  );
}

export default JsonEditor;
