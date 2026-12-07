/**
 * CodeEditor — the app's shared Monaco editor: theme-aware, bordered, and lazy.
 *
 * Use this anywhere a user types code, JSON, a query or any other structured text.
 * It is deliberately unopinionated about labels, validation and form plumbing —
 * that belongs to the caller, so the same editor serves a node's config field, a
 * console query box and a payload editor without any of them leaking into the
 * others.
 *
 * LAZY BY DEFAULT, ON PURPOSE
 *
 * Monaco is ~2.7 MB and its setup module imports the package statically, so a
 * static import anywhere would put the editor in that route's chunk whether or not
 * one is ever rendered. The Monaco half lives in `MonacoCodeEditor` behind
 * `React.lazy`, which means callers get the right behaviour by default rather than
 * having to remember to lazy-load it themselves — the mistake this indirection
 * exists to prevent.
 */

import { Suspense, lazy, type Ref } from 'react';
import type { CodeEditorHandle } from './codeEditorHandle';
import { clsx } from 'clsx';
import { Spinner } from '@/shared/components/ui/primitives';
import { surfaceClasses } from '@/config/surface';

const MonacoCodeEditor = lazy(() =>
  import('./MonacoCodeEditor').then((m) => ({ default: m.MonacoCodeEditor }))
);

export interface CodeEditorProps {
  /** Current text. */
  value: string;
  /** Called on every edit. Omit for a read-only view. */
  onChange?: (value: string) => void;
  /** Monaco language id — 'json', 'markdown', 'sql', 'plaintext', … */
  language?: string;
  /** Editor height in px, or any CSS length. */
  height?: number | string;
  readOnly?: boolean;
  /** Names the editor's textarea to assistive tech. */
  ariaLabel?: string;
  /**
   * Ids of elements that DESCRIBE the editor (a field description, an error).
   * Threaded onto Monaco's own textarea, so a caller no longer has to fold its
   * description into `ariaLabel` and conflate the accessible name with it.
   */
  ariaDescribedBy?: string;
  minimap?: boolean;
  /** Draw the border in the danger colour — for a caller showing an error. */
  invalid?: boolean;
  className?: string;
  /** Optional handle for cursor-aware edits (insert at the caret). */
  handleRef?: Ref<CodeEditorHandle>;
}

export function CodeEditor({
  value,
  onChange,
  language = 'json',
  height = 220,
  readOnly = false,
  ariaLabel,
  ariaDescribedBy,
  minimap = false,
  invalid = false,
  className,
  handleRef,
}: CodeEditorProps) {
  return (
    // The wrapper owns the WHOLE input-well chrome — background, border, inner
    // shadow, focus ring — via surfaceClasses('input'), the same recessed-solid
    // treatment every other form field gets (an editor on a glass panel is a form
    // field, not a glass-on-glass panel). The Monaco theme paints its background
    // TRANSPARENT (see editorTheme.ts) so the well shows through and the invalid/
    // focus states live in exactly one place. Mirrors the Input primitive's
    // invalid convention: border-danger wins over the well border and the
    // focus-within accent alike.
    //
    // No aria-label on the wrapper: a roleless div's label never reaches assistive
    // tech, so it would silently do nothing. Monaco names its own textarea.
    <div
      className={clsx(
        surfaceClasses('input', { rounded: 'lg' }),
        'overflow-hidden',
        invalid && 'border-danger focus-within:border-danger',
        className
      )}
    >
      <Suspense
        fallback={
          // Transparent: the wrapper's input-well background is already the
          // loading surface; painting bg-surface here flashed a different fill.
          <div className="flex items-center justify-center" style={{ height }}>
            <Spinner />
          </div>
        }
      >
        <MonacoCodeEditor
          handleRef={handleRef}
          value={value}
          onChange={onChange}
          language={language}
          height={height}
          readOnly={readOnly}
          ariaLabel={ariaLabel}
          ariaDescribedBy={ariaDescribedBy}
          minimap={minimap}
        />
      </Suspense>
    </div>
  );
}

export default CodeEditor;
