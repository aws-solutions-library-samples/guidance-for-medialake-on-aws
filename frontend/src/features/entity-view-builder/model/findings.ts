/**
 * Server findings → the two places they are required to appear.
 *
 * ## The shape on the wire
 *
 * The semantic stage refuses a write with ONE envelope error,
 * `ENTITYVIEW-010` (422), carrying every finding inside it:
 *
 * ```json
 * {"error": {"code": "ENTITYVIEW-010", "details": {
 *   "errors":   [{"code": "ENTITYVIEW-012", "field": "sections.0.relationshipProfile",
 *                 "rule": "inert-configuration", "message": "...", "severity": "blocking"}],
 *   "warnings": [{"code": "ENTITYVIEW-029", "field": "sections.1.bindings.feilds", ...}],
 *   "fieldSetResolved": true}}}
 * ```
 *
 * `field` is a dotted path into the definition — the same addressing convention the
 * structural stage's `FieldError` uses — which is what lets ONE finding anchor to a
 * canvas section AND an inspector control without the server knowing either exists.
 *
 * ## Why the anchor is parsed rather than requested
 *
 * The alternative was asking the server for a `sectionId`. It already sends something
 * better: `sections.2.bindings` names the section by INDEX, and an index is exact even
 * for a section whose id the editor has just changed locally. Parsing it here keeps the
 * server's contract free of client concerns, and the parse is total — an unparseable
 * path yields a view-level finding rather than being dropped, because a finding the
 * author cannot see is worse than one anchored coarsely.
 *
 * ## `fieldSetResolved` is not decoration
 *
 * When it is `false` the server skipped every field-level rule (it could not resolve
 * the type's field set), so "no binding errors" means "unchecked", not "clean". The
 * editor must not present the difference as silence — see {@link FindingsReport}.
 */

/** One finding, exactly as `SemanticFinding.to_dict()` sends it. */
export interface ServerFinding {
  code: string;
  field: string;
  rule: string;
  message: string;
  severity?: 'blocking' | 'warning';
}

/** Where a finding points in the editor. */
export type FindingAnchor =
  | { kind: 'section'; sectionIndex: number; path: string }
  | { kind: 'header'; path: string }
  | { kind: 'group'; groupIndex: number; path: string }
  | { kind: 'action'; actionIndex: number; path: string }
  | { kind: 'view'; path: string };

/** A finding plus its resolved anchor. */
export interface AnchoredFinding extends ServerFinding {
  anchor: FindingAnchor;
  severity: 'blocking' | 'warning';
}

/** Everything the editor bar chip, the canvas and the inspector read. */
export interface FindingsReport {
  blocking: AnchoredFinding[];
  warnings: AnchoredFinding[];
  /**
   * Whether the server could resolve the bound type's field set.
   *
   * `false` means the field-level rules SKIPPED. A clean report is then "not checked",
   * and the editor says so rather than claiming zero issues.
   */
  fieldSetResolved: boolean;
  /**
   * The section ids, in definition order, of the document this report describes.
   *
   * An index is exact for the document the server saw and for no other. Remembering the
   * ids the indices pointed AT is what lets {@link reanchorFindings} follow a section
   * through the inserts, deletes and reorders an author performs while fixing the
   * findings — without it, deleting a section above a flagged one slides the marker onto
   * an innocent neighbour, and the author fixes the wrong thing.
   */
  atSectionIds: string[];
}

/** An empty report — the state before any write has been attempted. */
export const NO_FINDINGS: FindingsReport = {
  blocking: [],
  warnings: [],
  fieldSetResolved: true,
  atSectionIds: [],
};

/**
 * Re-resolve a report's section anchors against the document as it is NOW.
 *
 * A finding whose section still exists is re-anchored to its current index. A finding
 * whose section has been deleted becomes view-level rather than being dropped: the
 * server refused the document for it, and an author who cannot see the refusal cannot
 * answer it. Header, group, action and view anchors are index-free and pass through.
 */
export function reanchorFindings(
  report: FindingsReport,
  currentSectionIds: readonly string[]
): FindingsReport {
  if (report.atSectionIds.length === 0) return report;
  const stillSame =
    report.atSectionIds.length === currentSectionIds.length &&
    report.atSectionIds.every((id, index) => id === currentSectionIds[index]);
  if (stillSame) return report;

  const move = (finding: AnchoredFinding): AnchoredFinding => {
    if (finding.anchor.kind !== 'section') return finding;
    const id = report.atSectionIds[finding.anchor.sectionIndex];
    const next = id === undefined ? -1 : currentSectionIds.indexOf(id);
    if (next === finding.anchor.sectionIndex) return finding;
    return {
      ...finding,
      anchor:
        next < 0
          ? { kind: 'view', path: finding.field }
          : { kind: 'section', sectionIndex: next, path: finding.field },
    };
  };

  return {
    ...report,
    blocking: report.blocking.map(move),
    warnings: report.warnings.map(move),
    atSectionIds: [...currentSectionIds],
  };
}

/**
 * Resolve a dotted definition path to an editor anchor.
 *
 * Total by construction: anything unrecognised is a `view` anchor, which the editor
 * bar still counts and the canvas background still surfaces.
 */
export function anchorForPath(path: string): FindingAnchor {
  const segments = (path || '').split('.');
  const [head, second] = segments;

  if (head === 'sections') {
    const index = Number.parseInt(second ?? '', 10);
    // `sections` alone is the whole-composition finding (the budget rule, the
    // no-content rule), not a section finding.
    if (Number.isInteger(index) && index >= 0)
      return { kind: 'section', sectionIndex: index, path };
    return { kind: 'view', path };
  }
  if (head === 'groups') {
    const index = Number.parseInt(second ?? '', 10);
    if (Number.isInteger(index) && index >= 0) return { kind: 'group', groupIndex: index, path };
    return { kind: 'view', path };
  }
  if (head === 'actions') {
    const index = Number.parseInt(second ?? '', 10);
    if (Number.isInteger(index) && index >= 0) return { kind: 'action', actionIndex: index, path };
    return { kind: 'view', path };
  }
  if (head === 'header') return { kind: 'header', path };
  return { kind: 'view', path };
}

/**
 * The inspector control a finding points at: the path BELOW the anchor.
 *
 * `sections.2.relationshipProfile.edgeFields.1` → `relationshipProfile.edgeFields.1`,
 * which is what an inspector field registers itself under. `sections.2` alone yields
 * `null`: the finding is about the section, not about one of its controls.
 */
export function inspectorPathForFinding(finding: ServerFinding): string | null {
  const anchor = anchorForPath(finding.field);
  if (anchor.kind === 'view') return null;
  const segments = finding.field.split('.');
  const skip = anchor.kind === 'header' ? 1 : 2;
  const rest = segments.slice(skip).join('.');
  return rest === '' ? null : rest;
}

/**
 * Read a 422 envelope's details into a report.
 *
 * Tolerant of every shape it can receive, because the alternative to tolerance here is
 * an editor that shows an author nothing at all: `details` is typed `unknown` on the
 * client's `ApiError`, a warning may arrive without a `severity`, and a proxy could
 * truncate the arrays. Anything unreadable is skipped rather than thrown on.
 */
export function readFindings(
  details: unknown,
  atSectionIds: readonly string[] = []
): FindingsReport {
  const record = isRecord(details) ? details : {};
  const blocking = readFindingList(record.errors).map((finding) => anchor(finding, 'blocking'));
  const warnings = readFindingList(record.warnings).map((finding) => anchor(finding, 'warning'));
  return {
    blocking,
    warnings,
    // Absent means the server did not say. Treated as RESOLVED, because the alternative
    // is telling an author their bindings went unchecked on every unrelated error.
    fieldSetResolved: record.fieldSetResolved !== false,
    atSectionIds: [...atSectionIds],
  };
}

function anchor(finding: ServerFinding, fallbackSeverity: 'blocking' | 'warning'): AnchoredFinding {
  return {
    ...finding,
    severity: finding.severity ?? fallbackSeverity,
    anchor: anchorForPath(finding.field),
  };
}

function readFindingList(value: unknown): ServerFinding[] {
  if (!Array.isArray(value)) return [];
  const out: ServerFinding[] = [];
  for (const item of value) {
    if (!isRecord(item)) continue;
    const code = typeof item.code === 'string' ? item.code : '';
    const message = typeof item.message === 'string' ? item.message : '';
    // A finding with neither a code nor a message says nothing an author can act on.
    if (code === '' && message === '') continue;
    out.push({
      code,
      field: typeof item.field === 'string' ? item.field : '',
      rule: typeof item.rule === 'string' ? item.rule : '',
      message,
      severity:
        item.severity === 'blocking' || item.severity === 'warning' ? item.severity : undefined,
    });
  }
  return out;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

/** Findings anchored to one section index, blocking first. */
export function findingsForSection(
  report: FindingsReport,
  sectionIndex: number
): AnchoredFinding[] {
  return [...report.blocking, ...report.warnings].filter(
    (finding) => finding.anchor.kind === 'section' && finding.anchor.sectionIndex === sectionIndex
  );
}

/** Findings anchored to the header. */
export function findingsForHeader(report: FindingsReport): AnchoredFinding[] {
  return [...report.blocking, ...report.warnings].filter(
    (finding) => finding.anchor.kind === 'header'
  );
}

/** Whether anything at all was reported. */
export function hasFindings(report: FindingsReport): boolean {
  return report.blocking.length > 0 || report.warnings.length > 0;
}
