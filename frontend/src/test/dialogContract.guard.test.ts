/**
 * Dialog contract, repo-wide.
 *
 * Two invariants the `Dialog` primitive cannot enforce from its own call site:
 *
 * 1. **One padding box.** The primitive owns `p-6`. A section that re-applies
 *    `px-6` inside it is double-inset, which is what "the text doesn't line up
 *    with the right of the box" on the dashboard Reset modal turned out to be.
 * 2. **An accessible name.** These dialogs title themselves with a styled `span`
 *    or an `h3`, neither of which sets `aria-labelledby`, so without an explicit
 *    `aria-label` RAC warns on every open and a screen reader announces an
 *    unnamed dialog.
 *
 * `features/dashboard/__tests__/DialogPadding.test.ts` already guards both for the
 * nine dashboard dialogs. It was scoped there because that is where the defect was
 * found, and the ticket that fixed them noted the guard belonged wider — the
 * primitive's padding is not visible from a call site, so nothing stops the next
 * feature repeating it.
 *
 * ## Why this one is element-scoped, and the dashboard one is not
 *
 * The dashboard guard asks "does this file render a Dialog AND contain
 * `className="…px-6"`". That is sound in `features/dashboard/components`, where a
 * file is one dialog. Repo-wide it is not: a page component can hold both a page
 * container (`px-6` on a `max-w-screen-2xl` wrapper) and a Dialog, and a
 * file-scoped check reports it. Audited against `main`, the file-scoped question
 * produced three hits and all three were false:
 *
 *   - `ProfileEditorDialog` — a sticky footer that FIRST cancels the dialog's
 *     padding with `-mx-6 -mb-6` so the bar spans full width, then re-adds `px-6`
 *     for its own content. Deliberate, and documented in place.
 *   - `WizardRoute` — `px-6` on the route's own `<header>`, outside the Dialog.
 *   - `IntegrationsPage` — `px-6` on the page container.
 *
 * So this guard reads only the className attributes that sit BETWEEN a `<Dialog`
 * tag and its matching `</Dialog>`, and treats a negative margin on the same
 * element as the full-bleed pattern rather than a violation. A guard that cried
 * wolf on three legitimate files would be turned off.
 */

import { describe, it, expect } from 'vitest';
import { readFileSync, readdirSync } from 'node:fs';
import { join, relative, sep } from 'node:path';

const SRC_DIR = join(
  // eslint-disable-next-line no-undef -- Node context: vitest runs this from the frontend root
  process.cwd(),
  'src'
);

/** Every .tsx under src/, excluding test directories. */
function componentFiles(dir: string): string[] {
  return readdirSync(dir, { withFileTypes: true }).flatMap((entry) => {
    const path = join(dir, entry.name);
    if (entry.isDirectory()) {
      return entry.name === '__tests__' || entry.name === 'test' ? [] : componentFiles(path);
    }
    return entry.name.endsWith('.tsx') ? [path] : [];
  });
}

/**
 * The opening `<Dialog …>` tags in a source file.
 *
 * Scans to the tag's real end rather than the first `>`: these tags carry
 * arrow-function props (`onClose={() => setOpen(false)}`), so a `[^>]*` match
 * stops inside the arrow and reports every named dialog as unnamed. Ported
 * deliberately from the dashboard guard rather than rewritten — the ticket
 * explicitly warned against reinventing it.
 */
export function dialogOpeningTags(source: string): string[] {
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

/**
 * Whether a `<Dialog …>` opening tag carries a usable accessible name.
 *
 * Stricter than testing for the substring, in two ways that each let an unnamed
 * dialog through:
 *
 *   * `\baria-label` also matches `data-aria-label`, which names nothing. The
 *     lookbehind requires the attribute to start at a real attribute boundary.
 *   * `aria-label=""` is present and empty, which is not a name — RAC still warns
 *     and a screen reader still announces an unnamed dialog. An empty string, and
 *     the expression forms that evaluate to one, are refused.
 *
 * An `{expression}` value is accepted on faith apart from the literal empties: a
 * guard cannot evaluate `aria-label={t(...)}`, and refusing every expression would
 * fail the dialogs that are correctly named.
 */
export function hasAccessibleName(tag: string): boolean {
  const attribute =
    /(?<![\w-])aria-(?:label|labelledby)\s*=\s*(?:"([^"]*)"|'([^']*)'|\{([^}]*)\})/g;
  let match: RegExpExecArray | null;
  while ((match = attribute.exec(tag)) !== null) {
    const quoted = match[1] ?? match[2];
    if (quoted !== undefined) {
      if (quoted.trim() !== '') return true;
      continue;
    }
    const expression = (match[3] ?? '').trim();
    if (expression === '') continue;
    // `{''}`, `{""}`, `{``}`, `{undefined}`, `{null}` are all "no name".
    if (/^(''|""|``|undefined|null)$/.test(expression)) continue;
    return true;
  }
  return false;
}

/**
 * The source regions between each `<Dialog …>` and its matching `</Dialog>`.
 *
 * Counts nesting so a Dialog rendered inside another Dialog's subtree does not
 * end the outer region early. A SELF-CLOSING `<Dialog … />` contributes no region:
 * it has no body, and scanning on from it would run to some later, unrelated
 * `</Dialog>` and report that dialog's padding against this one.
 */
export function dialogBodies(source: string): string[] {
  return dialogRegions(source).map((r) => r.body);
}

/**
 * Each `<Dialog …>` with its body — the tag is needed to read the dialog's OWN
 * `className`, which is where a consumer opts out of the primitive's padding.
 */
export function dialogRegions(source: string): { tag: string; body: string }[] {
  const bodies: { tag: string; body: string }[] = [];
  const openTag = /<Dialog\b/g;
  let match: RegExpExecArray | null;
  while ((match = openTag.exec(source)) !== null) {
    let depth = 0;
    let cursor: number | undefined;
    // Step past the opening tag first, honouring braces as above.
    for (let i = match.index; i < source.length; i += 1) {
      const char = source[i];
      if (char === '{') depth += 1;
      else if (char === '}') depth -= 1;
      else if (char === '>' && depth === 0) {
        // Self-closing: no body to scan, and no `</Dialog>` of its own.
        if (!/\/\s*>$/.test(source.slice(match.index, i + 1))) cursor = i + 1;
        break;
      }
    }
    if (cursor === undefined) continue;
    const tag = source.slice(match.index, cursor);
    let nesting = 1;
    const scanner = /<Dialog\b[^>]*?\/>|<Dialog\b|<\/Dialog>/g;
    scanner.lastIndex = cursor;
    let inner: RegExpExecArray | null;
    while ((inner = scanner.exec(source)) !== null) {
      // A nested SELF-CLOSING Dialog is neither an open nor a close: it has no
      // `</Dialog>` of its own, so counting it as an open left the outer body
      // never reaching zero, and every className after it went unchecked. The
      // alternative in the union matches it first so it is consumed, not counted.
      if (inner[0].endsWith('/>')) continue;
      nesting += inner[0] === '</Dialog>' ? -1 : 1;
      if (nesting === 0) {
        bodies.push({ tag, body: source.slice(cursor, inner.index) });
        break;
      }
    }
  }
  return bodies;
}

/**
 * Whether a `<Dialog …>` tag switches the primitive's own padding OFF.
 *
 * The primitive routes its `className` through tailwind-merge precisely so a consumer
 * can pass `p-0` and win. A dialog that does so has moved the ONE padding box from
 * the primitive to itself — header, scrolling body and footer each padded, so the
 * footer can be a fixed sibling of the body rather than a sticky element drifting
 * inside a padded scroll container. Its regions padding themselves is the contract
 * being honoured, not broken, so the check below does not apply to them.
 */
export function dialogOptsOutOfPadding(tag: string): boolean {
  const attribute =
    /className\s*=\s*(?:"([^"]*)"|'([^']*)'|\{\s*(?:"([^"]*)"|'([^']*)'|`([^`$]*)`)\s*\})/;
  const match = attribute.exec(tag);
  const value = match ? (match[1] ?? match[2] ?? match[3] ?? match[4] ?? match[5] ?? '') : '';
  return /\bp-0\b/.test(value);
}

/**
 * className values inside a Dialog body that re-apply the primitive's padding.
 *
 * Reads the expression forms too, not just `className="…"`: `className={'px-6'}`
 * and a static template literal are ordinary TSX and would otherwise walk straight
 * past the guard. A dynamic expression (`className={cn(base, x && 'px-6')}`) is not
 * matched — evaluating one is beyond a source scan, and guessing at it would
 * produce the false positives that get a guard switched off.
 */
export function doublePaddedClassNames(body: string): string[] {
  const offenders: string[] = [];
  const attribute =
    /className\s*=\s*(?:"([^"]*)"|'([^']*)'|\{\s*(?:"([^"]*)"|'([^']*)'|`([^`$]*)`)\s*\})/g;
  for (const match of body.matchAll(attribute)) {
    const value = match[1] ?? match[2] ?? match[3] ?? match[4] ?? match[5] ?? '';
    if (!/\bpx-6\b/.test(value)) continue;
    // The full-bleed pattern: cancel the dialog's inset with a negative margin,
    // then re-add the padding on the element that now spans the full width. That
    // is one padding box, not two.
    if (/-mx-6\b|-m-6\b/.test(value)) continue;
    offenders.push(value);
  }
  return offenders;
}

/**
 * A repo-relative, forward-slash path.
 *
 * `sep` is `\` on Windows, and both the baseline below and the failure messages
 * are written with `/` — comparing raw paths would report every baseline entry as
 * new on a Windows checkout.
 */
function asRepoPath(file: string): string {
  return `src/${relative(SRC_DIR, file).split(sep).join('/')}`;
}

describe('Dialog padding — repo-wide, element-scoped', () => {
  it('no section inside a Dialog re-applies the padding the primitive owns', () => {
    const offenders = componentFiles(SRC_DIR).flatMap((file) => {
      const source = readFileSync(file, 'utf8');
      if (!source.includes('<Dialog')) return [];
      return dialogRegions(source)
        .filter((region) => !dialogOptsOutOfPadding(region.tag))
        .flatMap((region) => doublePaddedClassNames(region.body))
        .map((className) => `${asRepoPath(file)}: ${className}`);
    });

    expect(offenders).toEqual([]);
  });

  it('reads only inside the Dialog, so a page container is not a violation', () => {
    // The IntegrationsPage / WizardRoute shape: page padding outside the dialog.
    const source = `
      <div className="mx-auto max-w-screen-2xl px-6 py-6">
        <Dialog isOpen={open} onClose={() => setOpen(false)} aria-label="X">
          <div className="space-y-3">body</div>
        </Dialog>
      </div>`;
    expect(dialogBodies(source).flatMap(doublePaddedClassNames)).toEqual([]);
  });

  it('allows regions to pad themselves when the Dialog opted out of its own padding', () => {
    const source = `
      <Dialog isOpen aria-label="x" className="flex max-h-full flex-col p-0 overflow-hidden">
        <header className="shrink-0 px-6 pt-6">title</header>
        <div className="min-h-0 flex-1 overflow-y-auto px-6 py-6">body</div>
        <footer className="shrink-0 px-6 py-4">save</footer>
      </Dialog>`;
    const offenders = dialogRegions(source)
      .filter((r) => !dialogOptsOutOfPadding(r.tag))
      .flatMap((r) => doublePaddedClassNames(r.body));
    expect(offenders).toEqual([]);
  });

  it('still reports re-applied padding when the Dialog keeps its own', () => {
    const source = `
      <Dialog isOpen aria-label="x">
        <section className="px-6 py-4">body</section>
      </Dialog>`;
    const offenders = dialogRegions(source)
      .filter((r) => !dialogOptsOutOfPadding(r.tag))
      .flatMap((r) => doublePaddedClassNames(r.body));
    expect(offenders).toEqual(['px-6 py-4']);
  });

  it('allows the full-bleed footer that cancels the inset first', () => {
    // The ProfileEditorDialog shape.
    const source = `
      <Dialog isOpen onClose={() => x(false)} aria-label="X">
        <footer className="sticky bottom-0 -mx-6 -mb-6 border-t px-6 py-4">save</footer>
      </Dialog>`;
    expect(dialogBodies(source).flatMap(doublePaddedClassNames)).toEqual([]);
  });

  it('catches a genuine double-pad inside the Dialog', () => {
    // Guards the guard — the defect this exists for.
    const source = `
      <Dialog isOpen onClose={() => x(false)} aria-label="X">
        <section className="px-6 py-4">body</section>
      </Dialog>`;
    expect(dialogBodies(source).flatMap(doublePaddedClassNames)).toEqual(['px-6 py-4']);
  });

  it('does not end the region early on a nested Dialog', () => {
    const source = `
      <Dialog isOpen aria-label="outer">
        <Dialog isOpen aria-label="inner"><p>inner</p></Dialog>
        <section className="px-6">outer body, after the inner dialog closed</section>
      </Dialog>`;
    expect(dialogBodies(source).flatMap(doublePaddedClassNames)).toEqual(['px-6']);
  });

  it('gives a self-closing Dialog no body, so it cannot borrow a later one', () => {
    // Raised in review. A self-closing tag has no `</Dialog>` of its own, so
    // scanning on from it ran to the NEXT dialog's closing tag and reported that
    // dialog's padding against this one — the opposite of what the docstring
    // claimed. Only the second dialog's own section should be reported.
    const source = `
      <Dialog isOpen aria-label="self-closing" />
      <div className="px-6">page chrome between them, not in any dialog</div>
      <Dialog isOpen aria-label="real">
        <section className="px-6 py-4">body</section>
      </Dialog>`;
    const bodies = dialogBodies(source);
    expect(bodies).toHaveLength(1);
    expect(bodies.flatMap(doublePaddedClassNames)).toEqual(['px-6 py-4']);
  });

  it('handles a self-closing tag whose props contain braces and a slash', () => {
    const source = '<Dialog isOpen={a > b} onClose={() => x(false)} aria-label="X" />';
    expect(dialogBodies(source)).toEqual([]);
  });

  it('does not lose the outer body to a NESTED self-closing Dialog', () => {
    // Raised in review. A nested `<Dialog … />` was counted as an opening tag, so
    // the outer region never reached nesting zero and every className after it went
    // unchecked — the guard silently stopped guarding the rest of the dialog.
    const source = `
      <Dialog isOpen aria-label="outer">
        <Dialog isOpen aria-label="nested self-closing" />
        <section className="px-6 py-4">after the nested tag</section>
      </Dialog>`;
    expect(dialogBodies(source).flatMap(doublePaddedClassNames)).toEqual(['px-6 py-4']);
  });

  it('reads className expressions, not just string literals', () => {
    // Raised in review: `className={'px-6'}` and a static template literal are
    // ordinary TSX and walked straight past a `className="…"`-only matcher.
    expect(doublePaddedClassNames(`<div className={'px-6 py-4'}>x</div>`)).toEqual(['px-6 py-4']);
    expect(doublePaddedClassNames('<div className={`px-6 py-4`}>x</div>')).toEqual(['px-6 py-4']);
    expect(doublePaddedClassNames(`<div className='px-6'>x</div>`)).toEqual(['px-6']);
  });

  it('leaves a dynamic className expression alone', () => {
    // A computed value cannot be evaluated by a source scan, and guessing would
    // produce the false positives that get a guard switched off. The full-bleed
    // exemption also still applies inside an expression.
    expect(doublePaddedClassNames(`<div className={cn(base, x && 'px-6')}>x</div>`)).toEqual([]);
    expect(doublePaddedClassNames(`<div className={'-mx-6 px-6'}>x</div>`)).toEqual([]);
  });
});

describe('accessible-name detection', () => {
  it('accepts a literal, an expression, and aria-labelledby', () => {
    expect(hasAccessibleName('<Dialog aria-label="Delete user">')).toBe(true);
    expect(hasAccessibleName('<Dialog aria-label={t("X.TITLE")}>')).toBe(true);
    expect(hasAccessibleName('<Dialog aria-labelledby={titleId}>')).toBe(true);
  });

  it('rejects a bare tag', () => {
    expect(hasAccessibleName('<Dialog isOpen onClose={() => x(false)}>')).toBe(false);
  });

  it('rejects data-aria-label, which names nothing', () => {
    // Raised in review: `\baria-label` matches inside `data-aria-label`, because
    // `-` is a word boundary. A dialog carrying only that is unnamed.
    expect(hasAccessibleName('<Dialog data-aria-label="not a name">')).toBe(false);
    expect(hasAccessibleName('<Dialog data-aria-labelledby="x">')).toBe(false);
    // ...but the real attribute alongside it still counts.
    expect(hasAccessibleName('<Dialog data-aria-label="x" aria-label="Real">')).toBe(true);
  });

  it('rejects an empty name, which RAC still warns about', () => {
    expect(hasAccessibleName('<Dialog aria-label="">')).toBe(false);
    expect(hasAccessibleName('<Dialog aria-label="   ">')).toBe(false);
    expect(hasAccessibleName("<Dialog aria-label={''}>")).toBe(false);
    expect(hasAccessibleName('<Dialog aria-label={""}>')).toBe(false);
    expect(hasAccessibleName('<Dialog aria-label={undefined}>')).toBe(false);
    expect(hasAccessibleName('<Dialog aria-label={null}>')).toBe(false);
    expect(hasAccessibleName('<Dialog aria-labelledby="">')).toBe(false);
  });

  it('tolerates whitespace around the assignment', () => {
    expect(hasAccessibleName('<Dialog aria-label = "Spaced">')).toBe(true);
  });
});

/**
 * Files whose `<Dialog>` has no accessible name, and HOW MANY in each.
 *
 * A FROZEN BASELINE, in the shape `scripts/ci/backend-domain-tests.sh` already
 * uses for its known-failing suites: it may shrink but never grow. That makes the
 * two useful facts enforceable today —
 *
 *   * no NEW unnamed dialog can be added, which is what stops the count climbing;
 *   * a file that gains a name and is not updated here also fails, so the baseline
 *     cannot quietly rot into a permanent excuse.
 *
 * The COUNT per file is load-bearing, not decoration. A file-only list passes when
 * a file already on it gains a SECOND unnamed dialog — which is a new unnamed
 * dialog, exactly what the baseline exists to refuse. Two files here carry two
 * each (`PermissionSetDetail`, `LifecycleDialogs`), so the shape is reachable, not
 * hypothetical.
 *
 * The 57 outstanding names are not fixed here on purpose. An `aria-label` is
 * user-facing copy, so each needs a translated string in EN and FR (repo rule),
 * and several of these dialogs render their visible title from a variable rather
 * than a literal — picking the right announced name for 55 surfaces is a copy
 * decision, not a mechanical edit, and inventing 57 pairs of strings unreviewed
 * would be worse than recording the debt precisely.
 */
const UNNAMED_DIALOG_BASELINE: Readonly<Record<string, number>> = {
  'src/features/ai/models/components/DeleteAliasDialog.tsx': 1,
  'src/features/ai/models/components/EditAliasDialog.tsx': 1,
  'src/features/ai/models/components/ProviderDetail.tsx': 1,
  'src/features/config/components/TenantCreateModal.tsx': 1,
  'src/features/config/components/TenantDeleteDialog.tsx': 1,
  'src/features/config/components/TenantEditModal.tsx': 1,
  'src/features/connectors/components/UpgradeVersionModal.tsx': 1,
  'src/features/entities/components/CreateEntityDialog.tsx': 1,
  'src/features/entities/components/EntityFilterModal.tsx': 1,
  'src/features/pipelines/components/DeploymentConfirmModal.tsx': 1,
  'src/features/pipelines/components/PipelineList.tsx': 1,
  'src/features/settings/api-keys/components/CreateApiKeyDialog.tsx': 1,
  'src/features/settings/api-keys/components/RotateApiKeyDialog.tsx': 1,
  'src/features/settings/delegation/components/DelegationConsole.tsx': 1,
  'src/features/settings/permissions/components/CopyPermissionsDialog.tsx': 1,
  'src/features/settings/permissions/components/CreatePermissionSetDialog.tsx': 1,
  'src/features/settings/permissions/components/PermissionSetDetail.tsx': 2,
  'src/features/settings/permissions/components/PermissionSetList.tsx': 1,
  'src/features/settings/regions/components/CrossAccountOnboardingDialog.tsx': 1,
  'src/features/settings/regions/components/DecommissionDialog.tsx': 1,
  'src/features/settings/regions/components/EnableRegionDialog.tsx': 1,
  'src/features/settings/regions/components/UpdateRegionsDialog.tsx': 1,
  'src/features/settings/search-indexes/components/CreateIndexModal.tsx': 1,
  'src/features/settings/search-indexes/components/IndexDetailPanel.tsx': 1,
  'src/features/settings/teams/components/AddMemberDialog.tsx': 1,
  'src/features/settings/teams/components/CreateTeamDialog.tsx': 1,
  'src/features/settings/teams/components/DeleteTeamDialog.tsx': 1,
  'src/features/settings/teams/components/EditTeamDialog.tsx': 1,
  'src/features/templates/components/RollbackConfirmDialog.tsx': 1,
  'src/features/theme-management/components/AdminThemeEditor.tsx': 1,
  'src/features/theme-management/components/AdminThemeList.tsx': 1,
  'src/features/uploads/components/UploadModal.tsx': 1,
  'src/features/users/components/CreateUserDialog.tsx': 1,
  'src/features/users/components/DeleteUserDialog.tsx': 1,
  'src/features/workflow-canvas/components/DeploymentConfirmModal.tsx': 1,
  'src/features/workflow-canvas/components/ExecutionOverlay.tsx': 1,
  'src/features/workflow-canvas/components/TestPipelineDialog.tsx': 1,
  'src/features/workflow-canvas/components/VersionHistoryModal.tsx': 1,
  'src/features/workflow-canvas/components/WorkflowHeader.tsx': 1,
  'src/shared/components/modals/ConfirmationModal.tsx': 1,
  'src/shared/components/modals/DeleteConfirmationModal.tsx': 1,
  'src/shared/components/ui/SettingsModal.tsx': 1,
};

describe('Dialog accessible name — repo-wide, against a shrink-only baseline', () => {
  /** file -> number of `<Dialog>` tags in it with no accessible name. */
  const unnamedCounts = (): Record<string, number> => {
    const counts: Record<string, number> = {};
    for (const file of componentFiles(SRC_DIR)) {
      const bare = dialogOpeningTags(readFileSync(file, 'utf8')).filter(
        (tag) => !hasAccessibleName(tag)
      ).length;
      if (bare > 0) counts[asRepoPath(file)] = bare;
    }
    return counts;
  };

  it('adds no NEW unnamed dialog, in a new file or an existing one', () => {
    // Counted per file rather than listed per file: a file already on the baseline
    // gaining a SECOND unnamed dialog is a new unnamed dialog, and a file-only list
    // would pass it.
    const observed = unnamedCounts();
    const added = Object.entries(observed)
      .filter(([file, count]) => count > (UNNAMED_DIALOG_BASELINE[file] ?? 0))
      .map(([file, count]) => `${file}: ${UNNAMED_DIALOG_BASELINE[file] ?? 0} -> ${count}`);

    expect(added).toEqual([]);
  });

  it('keeps the baseline honest — a fixed dialog must be removed from it', () => {
    // Without this the list rots into a permanent excuse: a dialog could gain a
    // name and its entry would sit here forever, hiding how much is left.
    const observed = unnamedCounts();
    const stale = Object.entries(UNNAMED_DIALOG_BASELINE)
      .filter(([file, count]) => count > (observed[file] ?? 0))
      .map(([file, count]) => `${file}: baseline ${count}, actual ${observed[file] ?? 0}`);

    expect(stale).toEqual([]);
  });

  it('the recorded total is 44 across 43 files', () => {
    // Stated as a number so the debt is visible in one line rather than counted by
    // hand from the list above.
    //
    // Dropped from 56/54 when the V1 schema-builder feature was deleted with the rest of the
    // V1 schema surface — four of its dialogs (5 unnamed between them) went with it. That is
    // debt removed rather than debt fixed, which is worth distinguishing: no dialog gained an
    // accessible name here, the files that lacked one stopped existing.
    //
    // Dropped again from 51/50: `SearchInput.tsx` no longer renders a dialog at all. The
    // results filters moved out of the search bar and into `SearchFilterModal`, which the
    // results route owns and which passes an `aria-label` — so this is one fewer unnamed
    // dialog rather than a renamed one. Surfaced by a full-suite run at a merge boundary;
    // directory-scoped runs do not include `src/test/`.
    //
    // Dropped from 50/49 to 48/47: `CreateAliasDialog` and `OnboardProviderDialog` now pass
    // an `aria-label` (the dialog's own title key). This IS debt fixed, not removed — both
    // dialogs still exist and are now named — found when their id fields were taken out.
    //
    // Dropped from 47/46 to 45/44: `NodeSettingsModal` is deleted (its replacement, the
    // node settings panel, names its dialog by the step name), and the connector create
    // wizard (`ConnectorModal`) and edit dialog (`ConnectorEditModal`) now pass an
    // `aria-label` (their title keys), debt fixed when both were rebuilt on the
    // connector type's declared settings.
    //
    // Dropped from 45/44 to 44/43: `DeleteConnectorDialog` passes an `aria-label` (its
    // title key), debt fixed when it gained its cleanup progress state.
    //
    // Dropped from 44/43 to 43/42: the shared confirm dialog (`ConfirmHost`) passes an
    // `aria-label` (its title).
    const counts = Object.values(UNNAMED_DIALOG_BASELINE);
    expect(counts.length).toBe(42);
    expect(counts.reduce((sum, n) => sum + n, 0)).toBe(43);
  });
});

/**
 * A Dialog that opts out of the primitive's scrolling must CLIP, not HIDE.
 *
 * `overflow-hidden` and `overflow-clip` paint identically, and that is the trap:
 * `hidden` still creates a scroll container and only suppresses the scrollbar, so the
 * box stays programmatically scrollable. In the search-profile editor, choosing a sort
 * option or switching the entity lens moved focus, React Aria scrolled the focused
 * element into view, and the browser scrolled THE DIALOG BOX — `scrollTop` 0 → 1140 px,
 * carrying header, body and footer out of sight with no scrollbar to bring them back.
 * The dialog rendered as an empty panel. `clip` creates no scroll container at all.
 */
export function dialogHidesOverflow(tag: string): boolean {
  const m = tag.match(/className=(?:"([^"]*)"|\{`([^`]*)`\}|\{'([^']*)'\})/);
  const cls = m ? (m[1] ?? m[2] ?? m[3] ?? '') : '';
  // Only the all-axis `overflow-hidden` makes the whole box a scroll container; an
  // axis-specific `overflow-x-hidden` is a different, legitimate choice.
  return /(^|\s)overflow-hidden(\s|$)/.test(cls);
}

describe('Dialog overflow — a self-managed dialog clips instead of hiding', () => {
  it('no Dialog in the repo uses overflow-hidden on the dialog box', () => {
    const offenders = componentFiles(SRC_DIR).flatMap((file) => {
      const source = readFileSync(file, 'utf8');
      return dialogOpeningTags(source)
        .filter((tag) => dialogHidesOverflow(tag))
        .map(() => asRepoPath(file));
    });
    expect(
      offenders,
      'A Dialog with `overflow-hidden` is still a scroll container: a focus scroll can ' +
        'move it and leave the whole dialog off-screen with no scrollbar to return. Use ' +
        '`overflow-clip`, which clips the same way and creates no scroll container.'
    ).toEqual([]);
  });

  it('flags overflow-hidden on a dialog box', () => {
    const tag =
      '<Dialog isOpen={o} onClose={c} aria-label="X" className="flex max-h-full flex-col p-0 overflow-hidden">';
    expect(dialogHidesOverflow(tag)).toBe(true);
  });

  it('accepts overflow-clip', () => {
    const tag =
      '<Dialog isOpen={o} onClose={c} aria-label="X" className="flex max-h-full flex-col p-0 overflow-clip">';
    expect(dialogHidesOverflow(tag)).toBe(false);
  });

  it('does not flag an axis-specific overflow-x-hidden', () => {
    const tag = '<Dialog isOpen={o} onClose={c} aria-label="X" className="overflow-x-hidden">';
    expect(dialogHidesOverflow(tag)).toBe(false);
  });

  it('reads className template expressions too', () => {
    const tag =
      '<Dialog isOpen={o} onClose={c} aria-label="X" className={`flex p-0 overflow-hidden`}>';
    expect(dialogHidesOverflow(tag)).toBe(true);
  });
});
