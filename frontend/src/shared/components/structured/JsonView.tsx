/**
 * JsonView — a small, read-only, collapsible tree for a structured value.
 *
 * For the places a value is read IN PASSING: the fields of a log line, a step's
 * input, a state entry. A tree lets the reader open the one branch they want and
 * leave the rest shut, which a `<pre>` of pretty-printed JSON cannot do.
 *
 * It is NOT a replacement for `CodeEditor`. A whole document — a step's output,
 * a recorded request — still belongs in Monaco, which gives search, folding and
 * a scroll position. Monaco is also far too heavy to mount once per row, which is
 * the gap this component fills.
 *
 * Secret-looking keys are masked before anything is rendered (see `maskSecrets`).
 *
 * The tree itself is `react-json-view-lite`: no dependencies, keyboard-navigable
 * (`role="tree"`), and styled entirely through class names, so every colour here
 * is a semantic token and the library's own stylesheet is never loaded.
 */

import { JsonView as JsonTree, type Props as JsonTreeProps } from 'react-json-view-lite';
import { clsx } from 'clsx';
import { useI18n } from '@/i18n';
import { maskSecrets } from './maskSecrets';

type JsonTreeStyle = NonNullable<JsonTreeProps['style']>;

const POINTER = 'cursor-pointer';
const EXPANDER = clsx(POINTER, 'mr-1 select-none text-text-secondary');

/** Class names only — semantic tokens, no palette colours. */
const TREE_STYLE: Omit<JsonTreeStyle, 'ariaLables'> = {
  container: 'whitespace-pre-wrap break-words font-mono text-xs leading-5 text-text',
  basicChildStyle: 'm-0 py-0 pl-4 pr-0',
  childFieldsContainer: 'm-0 p-0',
  label: 'mr-1 text-text-secondary',
  clickableLabel: clsx(POINTER, 'mr-1 text-text-secondary'),
  nullValue: 'text-text-tertiary',
  undefinedValue: 'text-text-tertiary',
  numberValue: 'text-primary',
  stringValue: 'text-success',
  booleanValue: 'text-status-warning-text',
  otherValue: 'text-text',
  punctuation: 'mr-1 text-text-tertiary',
  expandIcon: clsx(EXPANDER, "after:content-['▸']"),
  collapseIcon: clsx(EXPANDER, "after:content-['▾']"),
  collapsedContent: clsx(POINTER, "mr-1 text-text-tertiary after:content-['…']"),
  noQuotesForStringValues: false,
  quotesForFieldNames: false,
  stringifyStringValues: false,
};

export interface JsonViewProps {
  /** The value to show. Objects and arrays render as a tree; anything else as text. */
  value: unknown;
  /**
   * How many levels start open. `1` shows the top-level keys with their children
   * shut, which is the right default for a value read in passing. `'all'` opens
   * everything, for a view that replaces a fully printed payload.
   */
  expandDepth?: number | 'all';
  /**
   * Mask secret-looking keys (the default). Pass `false` ONLY where the value
   * was already shown unmasked by design and its keys are known to trip the
   * name-based mask without being credentials — the mask matches on key NAMES,
   * so a field such as `next_token` or `token_count` reads as a secret to it.
   */
  mask?: boolean;
  /** Names the tree to assistive tech. */
  ariaLabel?: string;
  className?: string;
}

export function JsonView({
  value,
  expandDepth = 1,
  mask = true,
  ariaLabel,
  className,
}: JsonViewProps) {
  const { t } = useI18n('common');
  const masked = mask ? maskSecrets(value) : value;

  // The tree only takes objects and arrays. A bare string or number is still a
  // legitimate value to be handed, so it renders as itself rather than throwing.
  if (masked === null || typeof masked !== 'object') {
    return (
      <span
        className={clsx('break-words font-mono text-xs text-text', className)}
        data-testid="json-view-scalar"
      >
        {masked === undefined ? 'undefined' : JSON.stringify(masked)}
      </span>
    );
  }

  return (
    <div className={className} data-testid="json-view">
      <JsonTree
        data={masked}
        shouldExpandNode={(level) => expandDepth === 'all' || level < expandDepth}
        clickToExpandNode
        aria-label={ariaLabel}
        style={{
          ...TREE_STYLE,
          ariaLables: {
            collapseJson: t('ACTIONS.COLLAPSE'),
            expandJson: t('ACTIONS.EXPAND'),
          },
        }}
      />
    </div>
  );
}
