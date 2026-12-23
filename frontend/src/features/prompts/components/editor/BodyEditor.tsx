/**
 * The prompt body editor: a plain textarea with a highlighted mirror
 * behind it, `{{` autocomplete, and an Insert menu — so an author sees variables,
 * roles, blocks and cache markers as chips and never has to type the syntax.
 *
 * A textarea rather than a code-editor dependency: the body is prose with a handful
 * of tags, the mirror gives the colour, and a textarea keeps every accessibility
 * behaviour (selection, IME, screen readers) that a contenteditable loses.
 */

import { useCallback, useMemo, useRef, useState, type KeyboardEvent } from 'react';
import { useI18n } from '@/i18n';
import { Button, Menu, MenuItem } from '@/shared/components/ui/primitives';
import { Plus } from 'lucide-react';
import type { PromptVariable, VariableType } from '../../types';
import {
  CONSTRUCTS,
  completionsFor,
  referenceFor,
  tokenize,
  type Completion,
  type TokenKind,
} from '../../utils/template';

const TOKEN_CLASSES: Record<TokenKind, string> = {
  text: '',
  variable: 'rounded bg-primary/15 text-primary',
  media: 'rounded bg-secondary/15 text-secondary',
  role: 'rounded bg-status-info-bg text-status-info-text font-medium',
  block: 'rounded bg-surface-elevated-bg text-text-secondary',
  cache: 'rounded bg-status-warning-bg text-status-warning-text',
  output: 'rounded bg-status-success-bg text-status-success-text',
  bad: 'rounded bg-status-error-bg text-status-error-text underline decoration-wavy',
};

export interface BodyEditorProps {
  value: string;
  onChange: (next: string) => void;
  variables: PromptVariable[];
  /** The author asked to add a variable that the body names but does not declare. */
  onDeclareVariable?: (name: string, type: VariableType) => void;
  readOnly?: boolean;
  label: string;
  rows?: number;
  'data-testid'?: string;
}

export function BodyEditor({
  value,
  onChange,
  variables,
  onDeclareVariable,
  readOnly,
  label,
  rows = 18,
  'data-testid': testId,
}: BodyEditorProps) {
  const { t } = useI18n(['prompts']);
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const mirrorRef = useRef<HTMLPreElement>(null);
  const [completion, setCompletion] = useState<{
    start: number;
    prefix: string;
    index: number;
  } | null>(null);

  const tokens = useMemo(() => tokenize(value), [value]);
  const options: Completion[] = useMemo(
    () => (completion ? completionsFor(variables, completion.prefix) : []),
    [completion, variables]
  );
  // The typed prefix can shrink the list under the selection; clamp rather than reset.
  const activeIndex = completion && options.length ? completion.index % options.length : 0;

  // The mirror scrolls with the textarea so the colour stays under the text.
  const syncScroll = useCallback(() => {
    if (mirrorRef.current && textareaRef.current) {
      mirrorRef.current.scrollTop = textareaRef.current.scrollTop;
      mirrorRef.current.scrollLeft = textareaRef.current.scrollLeft;
    }
  }, []);

  const insertAt = useCallback(
    (text: string, start: number, end: number, caret?: number) => {
      const next = value.slice(0, start) + text + value.slice(end);
      onChange(next);
      const position = start + (caret ?? text.length);
      requestAnimationFrame(() => {
        textareaRef.current?.focus();
        textareaRef.current?.setSelectionRange(position, position);
      });
    },
    [onChange, value]
  );

  const insertAtCaret = useCallback(
    (text: string, caret?: number) => {
      const el = textareaRef.current;
      const start = el?.selectionStart ?? value.length;
      const end = el?.selectionEnd ?? value.length;
      insertAt(text, start, end, caret);
    },
    [insertAt, value.length]
  );

  const handleChange = (next: string) => {
    onChange(next);
    const el = textareaRef.current;
    const caret = el?.selectionStart ?? next.length;
    // Open after `{{`, keep open while the author types a name.
    const before = next.slice(0, caret);
    const open = before.lastIndexOf('{{');
    if (
      open >= 0 &&
      !before.slice(open).includes('}}') &&
      /^\{\{[\w"#/ ]*$/.test(before.slice(open))
    ) {
      setCompletion({ start: open, prefix: before.slice(open + 2), index: 0 });
    } else {
      setCompletion(null);
    }
  };

  const accept = (option: Completion) => {
    if (!completion) return;
    const el = textareaRef.current;
    const caret = el?.selectionStart ?? value.length;
    insertAt(option.insert, completion.start, caret, option.caret);
    setCompletion(null);
  };

  const handleKeyDown = (event: KeyboardEvent<HTMLTextAreaElement>) => {
    if (!completion || options.length === 0) return;
    if (event.key === 'ArrowDown') {
      event.preventDefault();
      setCompletion({ ...completion, index: (completion.index + 1) % options.length });
    } else if (event.key === 'ArrowUp') {
      event.preventDefault();
      setCompletion({
        ...completion,
        index: (completion.index - 1 + options.length) % options.length,
      });
    } else if (event.key === 'Enter' || event.key === 'Tab') {
      event.preventDefault();
      accept(options[activeIndex]);
    } else if (event.key === 'Escape') {
      setCompletion(null);
    }
  };

  const undeclared = useMemo(() => {
    const declared = new Set(variables.map((v) => v.name));
    const names = new Set<string>();
    for (const token of tokens)
      if (token.name && token.name !== 'this' && !declared.has(token.name)) names.add(token.name);
    return [...names];
  }, [tokens, variables]);

  const insertMenu = (key: React.Key) => {
    const id = String(key);
    if (id.startsWith('var:')) {
      const variable = variables.find((v) => v.name === id.slice(4));
      if (variable) insertAtCaret(referenceFor(variable.name, variable.type));
      return;
    }
    if (id === 'media') {
      const name = nextName('media', variables);
      onDeclareVariable?.(name, 'image');
      insertAtCaret(`{{media ${name}}}`);
      return;
    }
    const construct = CONSTRUCTS.find((c) => c.label === id);
    if (construct) insertAtCaret(construct.insert, construct.caret);
  };

  return (
    <div className="flex flex-col gap-2">
      <div className="flex items-center justify-between gap-2">
        <span className="text-sm font-medium text-text">{label}</span>
        {!readOnly && (
          <Menu
            onAction={insertMenu}
            aria-label={t('EDITOR.INSERT')}
            placement="bottom end"
            // The primitive's children are the TRIGGER; items go in menuChildren,
            // or RAC renders them outside a collection and the page errors.
            menuChildren={
              <>
                {variables.map((v) => (
                  <MenuItem key={`var:${v.name}`} id={`var:${v.name}`}>
                    {t('EDITOR.INSERT_VARIABLE', { name: v.name })}
                  </MenuItem>
                ))}
                <MenuItem id="media">{t('EDITOR.INSERT_MEDIA')}</MenuItem>
                {CONSTRUCTS.map((c) => (
                  <MenuItem key={c.label} id={c.label}>
                    {c.label}
                  </MenuItem>
                ))}
              </>
            }
          >
            <Button variant="ghost" size="sm" aria-label={t('EDITOR.INSERT')}>
              <Plus className="h-4 w-4" aria-hidden="true" />
              {t('EDITOR.INSERT')}
            </Button>
          </Menu>
        )}
      </div>
      <div className="relative">
        <pre
          ref={mirrorRef}
          aria-hidden="true"
          className="pointer-events-none absolute inset-0 m-0 overflow-hidden whitespace-pre-wrap break-words rounded-lg border border-transparent px-3 py-2 font-mono text-sm leading-6 text-text"
        >
          {tokens.map((token, i) => (
            <span key={i} className={TOKEN_CLASSES[token.kind]}>
              {token.text}
            </span>
          ))}
          {'\n'}
        </pre>
        <textarea
          ref={textareaRef}
          data-testid={testId}
          aria-label={label}
          value={value}
          rows={rows}
          readOnly={readOnly}
          spellCheck={false}
          onChange={(e) => handleChange(e.target.value)}
          onKeyDown={handleKeyDown}
          onScroll={syncScroll}
          onBlur={() => setCompletion(null)}
          className="relative w-full resize-y rounded-lg border border-border bg-transparent px-3 py-2 font-mono text-sm leading-6 text-transparent caret-text outline-none focus-visible:ring-2 focus-visible:ring-primary"
        />
        {completion && options.length > 0 && (
          <ul
            role="listbox"
            aria-label={t('EDITOR.AUTOCOMPLETE')}
            className="surface-elevated-backdrop absolute left-3 top-full z-20 mt-1 max-h-56 w-72 overflow-auto rounded-lg border border-border p-1 shadow-lg"
          >
            {options.map((option, i) => (
              <li
                key={`${option.kind}:${option.label}`}
                role="option"
                aria-selected={i === activeIndex}
                className={`flex cursor-pointer items-center justify-between rounded px-2 py-1 text-sm ${
                  i === activeIndex ? 'bg-primary/15 text-primary' : 'text-text'
                }`}
                onMouseDown={(e) => {
                  e.preventDefault();
                  accept(option);
                }}
              >
                <span className="font-mono">{option.label}</span>
                <span className="text-xs text-text-secondary">
                  {option.kind === 'variable'
                    ? t('EDITOR.KIND_VARIABLE')
                    : t('EDITOR.KIND_CONSTRUCT')}
                </span>
              </li>
            ))}
          </ul>
        )}
      </div>
      {undeclared.length > 0 && !readOnly && (
        <div className="flex flex-wrap items-center gap-2 text-sm text-text-secondary">
          <span>{t('EDITOR.UNDECLARED')}</span>
          {undeclared.map((name) => (
            <Button
              key={name}
              size="sm"
              variant="secondary"
              onPress={() => onDeclareVariable?.(name, 'text')}
            >
              {t('EDITOR.DECLARE', { name })}
            </Button>
          ))}
        </div>
      )}
    </div>
  );
}

function nextName(base: string, variables: PromptVariable[]): string {
  const taken = new Set(variables.map((v) => v.name));
  if (!taken.has(base)) return base;
  let n = 2;
  while (taken.has(`${base}_${n}`)) n += 1;
  return `${base}_${n}`;
}
