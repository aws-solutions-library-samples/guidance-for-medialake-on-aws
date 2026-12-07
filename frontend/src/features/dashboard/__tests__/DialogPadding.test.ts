/**
 * Dialog Padding Invariant
 *
 * The `Dialog` primitive applies its own `p-6`. Every dashboard dialog used to
 * add another `px-6` (and `py-4`) on each of its sections, so the content sat
 * double-inset and lined up with neither the panel edge nor a consistent
 * rhythm — the reported "text doesn't line up with the right of the box".
 *
 * This is a source-level guard rather than a render assertion because the defect
 * is a class of mistake spread across eight dialogs, and a rendered test would
 * have to mount each one (several only reachable through a menu) to catch it.
 */

import { describe, it, expect } from 'vitest';
import { readFileSync, readdirSync } from 'node:fs';
import { join } from 'node:path';

const COMPONENTS_DIR = join(
  // eslint-disable-next-line no-undef -- Node context: vitest runs this from the frontend root
  process.cwd(),
  'src/features/dashboard/components'
);

/** Every .tsx under components/, recursively. */
function componentFiles(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) return entry.name === '__tests__' ? [] : componentFiles(path);
    return entry.name.endsWith('.tsx') ? [path] : [];
  });
}

/**
 * The opening `<Dialog …>` tags in a source file.
 *
 * Scans to the tag's real end rather than the first `>`: these tags carry
 * arrow-function props (`onClose={() => setOpen(false)}`), so a `[^>]*` or lazy
 * `[\s\S]*?>` match stops inside the arrow and reports the tag as unnamed.
 * Tracks brace depth and only accepts a `>` outside any `{…}` expression.
 */
function dialogOpeningTags(source: string): string[] {
  const tags: string[] = [];
  const marker = /<Dialog\b/g;
  let match: RegExpExecArray | null;
  while ((match = marker.exec(source)) !== null) {
    let depth = 0;
    for (let i = match.index; i < source.length; i += 1) {
      const char = source[i];
      if (char === '{') depth += 1;
      else if (char === '}') depth -= 1;
      else if (char === '>' && depth === 0) {
        tags.push(source.slice(match.index, i + 1));
        break;
      }
    }
  }
  return tags;
}

describe('dashboard dialogs — single padding box', () => {
  it('no dialog section re-applies the padding the Dialog primitive owns', () => {
    const offenders = componentFiles(COMPONENTS_DIR).filter((file) => {
      const source = readFileSync(file, 'utf8');
      // Only files that actually render a Dialog can double-pad one.
      if (!source.includes('<Dialog')) return false;
      return /className="[^"]*\bpx-6\b/.test(source);
    });

    expect(offenders).toEqual([]);
  });

  it('every dialog declares an accessible name', () => {
    // The dialogs title themselves with a styled span or <h3>, neither of which
    // sets aria-labelledby, so each needs an explicit aria-label — RAC warns,
    // and a screen reader announces an unnamed dialog, without one. Checked per
    // opening tag: a file-wide count would be satisfied by an aria-label on some
    // unrelated element (a close button, say).
    const offenders = componentFiles(COMPONENTS_DIR).filter((file) =>
      dialogOpeningTags(readFileSync(file, 'utf8')).some((tag) => !/\baria-label=/.test(tag))
    );

    expect(offenders).toEqual([]);
  });

  it('detects an unnamed dialog', () => {
    // Guards the guard: the scanner must see past an arrow-function prop, which
    // a naive `<Dialog[^>]*>` match stops inside.
    expect(dialogOpeningTags('<Dialog isOpen={x} onClose={() => set(false)} size="sm">')).toEqual([
      '<Dialog isOpen={x} onClose={() => set(false)} size="sm">',
    ]);
    expect(
      dialogOpeningTags('<Dialog onClose={() => set(false)} aria-label="X">').some(
        (tag) => !/\baria-label=/.test(tag)
      )
    ).toBe(false);
    expect(
      dialogOpeningTags('<Dialog onClose={() => set(false)}>').some(
        (tag) => !/\baria-label=/.test(tag)
      )
    ).toBe(true);
  });
});
