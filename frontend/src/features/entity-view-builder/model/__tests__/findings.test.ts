/**
 * Server findings → editor anchors.
 *
 * The fixtures here are the SHAPES the semantic stage actually sends, taken from its live
 * verification against a dev environment rather than invented — including the exact `field` paths
 * (`sections.0.relationshipProfile`, `sections.0.relationshipProfile.edgeFields.1`,
 * `header.titleBinding`, bare `sections`) and the two advisory codes.
 */

import { describe, expect, it } from 'vitest';
import {
  NO_FINDINGS,
  anchorForPath,
  findingsForHeader,
  findingsForSection,
  hasFindings,
  inspectorPathForFinding,
  readFindings,
} from '../findings';

/** A 422 envelope's `details`, as the wire carries it. */
const LIVE_DETAILS = {
  errors: [
    {
      code: 'ENTITYVIEW-012',
      field: 'sections.0.relationshipProfile',
      rule: 'inert-configuration',
      message: "component 'timeline' does not read relationshipProfile",
      severity: 'blocking',
    },
    {
      code: 'ENTITYVIEW-026',
      field: 'header.titleBinding',
      rule: 'title-resolves',
      message: "the title binding names 'nope', which this entity type does not have",
      severity: 'blocking',
    },
    {
      code: 'ENTITYVIEW-025',
      field: 'sections',
      rule: 'content-section-required',
      message: 'a published view needs at least one visible content section',
      severity: 'blocking',
    },
  ],
  warnings: [
    {
      code: 'ENTITYVIEW-029',
      field: 'sections.1.bindings.feilds',
      rule: 'unknown-binding-key',
      message: "component 'field-group' does not declare a binding named 'feilds'",
      severity: 'warning',
    },
  ],
  fieldSetResolved: true,
};

describe('anchorForPath', () => {
  it('anchors a section path to its INDEX', () => {
    expect(anchorForPath('sections.2.bindings')).toEqual({
      kind: 'section',
      sectionIndex: 2,
      path: 'sections.2.bindings',
    });
  });

  it('anchors the deepest section path to the same section', () => {
    const anchor = anchorForPath('sections.0.relationshipProfile.edgeFields.1');
    expect(anchor).toMatchObject({ kind: 'section', sectionIndex: 0 });
  });

  it('treats a bare `sections` as a VIEW-level finding, not section 0', () => {
    // The budget rule and the no-content rule are about the composition. Anchoring
    // them to the first section would point an author at an innocent section.
    expect(anchorForPath('sections')).toEqual({ kind: 'view', path: 'sections' });
  });

  it('anchors the header', () => {
    expect(anchorForPath('header.titleBinding')).toEqual({
      kind: 'header',
      path: 'header.titleBinding',
    });
  });

  it('anchors groups and actions by index', () => {
    expect(anchorForPath('groups.1.label')).toMatchObject({ kind: 'group', groupIndex: 1 });
    expect(anchorForPath('actions.3.sectionId')).toMatchObject({ kind: 'action', actionIndex: 3 });
  });

  it('is TOTAL — an unrecognised or empty path is view-level, never dropped', () => {
    // A finding the author cannot see is worse than one anchored coarsely.
    expect(anchorForPath('graph.defaultDepth')).toEqual({
      kind: 'view',
      path: 'graph.defaultDepth',
    });
    expect(anchorForPath('')).toEqual({ kind: 'view', path: '' });
    expect(anchorForPath('sections.nope.bindings')).toMatchObject({ kind: 'view' });
    expect(anchorForPath('sections.-1')).toMatchObject({ kind: 'view' });
  });
});

describe('inspectorPathForFinding', () => {
  it('strips the section prefix, leaving the control path', () => {
    expect(
      inspectorPathForFinding({
        code: 'ENTITYVIEW-028',
        field: 'sections.0.relationshipProfile.edgeFields.1',
        rule: 'edge-field-exists',
        message: '',
      })
    ).toBe('relationshipProfile.edgeFields.1');
  });

  it('strips only the `header` segment for a header finding', () => {
    expect(
      inspectorPathForFinding({
        code: 'ENTITYVIEW-026',
        field: 'header.titleBinding',
        rule: 'title-resolves',
        message: '',
      })
    ).toBe('titleBinding');
  });

  it('is null when the finding is about the section itself', () => {
    expect(
      inspectorPathForFinding({ code: 'x', field: 'sections.2', rule: '', message: 'm' })
    ).toBeNull();
  });

  it('is null for a view-level finding', () => {
    expect(
      inspectorPathForFinding({ code: 'x', field: 'sections', rule: '', message: 'm' })
    ).toBeNull();
  });
});

describe('readFindings', () => {
  it('reads the live envelope', () => {
    const report = readFindings(LIVE_DETAILS);
    expect(report.blocking.map((f) => f.code)).toEqual([
      'ENTITYVIEW-012',
      'ENTITYVIEW-026',
      'ENTITYVIEW-025',
    ]);
    expect(report.warnings.map((f) => f.code)).toEqual(['ENTITYVIEW-029']);
    expect(report.fieldSetResolved).toBe(true);
  });

  it('anchors every finding it reads', () => {
    const report = readFindings(LIVE_DETAILS);
    expect(report.blocking.map((f) => f.anchor.kind)).toEqual(['section', 'header', 'view']);
  });

  it('defaults a severity the server omitted, by which list it came from', () => {
    const report = readFindings({
      errors: [{ code: 'A', field: 'sections.0', rule: 'r', message: 'm' }],
      warnings: [{ code: 'B', field: 'sections.1', rule: 'r', message: 'm' }],
    });
    expect(report.blocking[0].severity).toBe('blocking');
    expect(report.warnings[0].severity).toBe('warning');
  });

  it('treats an ABSENT fieldSetResolved as resolved', () => {
    // Saying "your bindings went unchecked" on every unrelated error would train an
    // author to ignore the notice.
    expect(readFindings({ errors: [] }).fieldSetResolved).toBe(true);
  });

  it('carries fieldSetResolved: false through, because a clean report then means UNCHECKED', () => {
    const report = readFindings({ errors: [], warnings: [], fieldSetResolved: false });
    expect(hasFindings(report)).toBe(false);
    expect(report.fieldSetResolved).toBe(false);
  });

  it('survives every malformed shape rather than throwing into the editor', () => {
    for (const details of [
      null,
      undefined,
      'nope',
      42,
      [],
      { errors: 'nope' },
      { errors: [null, 7] },
    ]) {
      const report = readFindings(details);
      expect(report.blocking).toEqual([]);
      expect(report.warnings).toEqual([]);
    }
  });

  it('skips a finding that says nothing actionable', () => {
    const report = readFindings({ errors: [{ field: 'sections.0' }, { code: 'A', message: 'm' }] });
    expect(report.blocking.map((f) => f.code)).toEqual(['A']);
  });
});

describe('selecting findings for a surface', () => {
  const report = readFindings(LIVE_DETAILS);

  it('gives a section its own findings only', () => {
    expect(findingsForSection(report, 0).map((f) => f.code)).toEqual(['ENTITYVIEW-012']);
    expect(findingsForSection(report, 1).map((f) => f.code)).toEqual(['ENTITYVIEW-029']);
    expect(findingsForSection(report, 5)).toEqual([]);
  });

  it('orders blocking before warnings on one section', () => {
    const mixed = readFindings({
      errors: [{ code: 'B', field: 'sections.0', rule: '', message: 'm' }],
      warnings: [{ code: 'W', field: 'sections.0', rule: '', message: 'm' }],
    });
    expect(findingsForSection(mixed, 0).map((f) => f.code)).toEqual(['B', 'W']);
  });

  it('gives the header its own', () => {
    expect(findingsForHeader(report).map((f) => f.code)).toEqual(['ENTITYVIEW-026']);
  });

  it('the empty report is empty in every direction', () => {
    expect(hasFindings(NO_FINDINGS)).toBe(false);
    expect(findingsForSection(NO_FINDINGS, 0)).toEqual([]);
    expect(findingsForHeader(NO_FINDINGS)).toEqual([]);
    expect(NO_FINDINGS.fieldSetResolved).toBe(true);
  });
});
