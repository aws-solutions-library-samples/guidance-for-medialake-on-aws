/**
 * The editor's field pickers must be fed by the projection CATALOG, not by a
 * profile's own coverage report.
 *
 * This shipped wrong once and was invisible in the happy path: the editor sourced
 * options from `GET .../{profileId}/dependencies`, which enumerates the fields a
 * profile ALREADY binds. The result looked like a working picker when editing the
 * seeded profile (it offered exactly that profile's 6 fields) but was actually
 * circular — a brand-new profile has no fields, so every picker rendered empty,
 * and an existing profile could only ever re-pick what it already had. No field
 * the projection supports but the profile had not yet bound was reachable.
 */

import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';
import { describe, expect, it } from 'vitest';

const HERE = path.dirname(fileURLToPath(import.meta.url));
const EDITOR = fs.readFileSync(
  path.resolve(HERE, '../components/ProfileEditorDialog.tsx'),
  'utf-8'
);
const API = fs.readFileSync(path.resolve(HERE, '../api/index.ts'), 'utf-8');
const PANEL = fs.readFileSync(path.resolve(HERE, '../components/SearchProfilesPanel.tsx'), 'utf-8');

describe('bindable field catalog', () => {
  it('exposes a hook that reads the projection catalog', () => {
    expect(API).toContain('export function useBindableFields');
    expect(API).toContain("'config/settings/search/fields'");
  });

  it('unwraps the response envelope', () => {
    const block = API.slice(
      API.indexOf('export function useBindableFields'),
      API.indexOf('export function useDefaultProfile')
    );
    expect(block).toContain('return response.data;');
  });
});

describe('ProfileEditorDialog field options', () => {
  it('sources options from the catalog, NOT from profile dependencies', () => {
    expect(EDITOR).toContain('useBindableFields');
    // The circular source. Reintroducing it makes a new profile's pickers empty.
    expect(EDITOR).not.toContain('useProfileDependencies');
    expect(EDITOR).not.toContain('bindingSourceProfileId');
  });

  it('shows every field Schema DECLARES, selectable only when bound', () => {
    // Visibility follows Schema's declared ceiling so a declared-but-unbound
    // field is visible-and-disabled rather than absent — hiding it makes a real
    // capability look nonexistent, while enabling it would bind a control that
    // renders against nothing.
    expect(EDITOR).toContain('field.declaredCeiling.keyword');
    expect(EDITOR).toContain('field.declaredCeiling.facet');
    expect(EDITOR).toContain('field.declaredCeiling.sort');
    // Selectability is the intersection with binding state.
    expect(EDITOR).toContain('selectable: field.keywordEligible');
    expect(EDITOR).toContain('selectable: field.facetEligible');
    expect(EDITOR).toContain('selectable: field.sortable');
  });

  it('names WHY an unbound field cannot be picked', () => {
    // A disabled row with no explanation reads as a broken control.
    expect(EDITOR).toContain('isDisabled={!item.selectable}');
    expect(EDITOR).toContain('unboundLabel');
    expect(EDITOR).toContain('SEARCH_PROFILES.EDITOR.NOT_BOUND');
  });

  it('shows the physical target FOR THAT OPERATION', () => {
    // One logical field resolves differently per operation (`title` for keyword,
    // `title.keyword` for sort). Showing a single physical value would mislabel
    // at least one picker.
    expect(EDITOR).toContain('field.physicalFields.keyword');
    expect(EDITOR).toContain('field.physicalFields.facet');
    expect(EDITOR).toContain('field.physicalFields.sort');
  });

  it('no longer requires a donor profile to render its pickers', () => {
    // The panel used to derive a "binding source" profile purely to feed the
    // editor — a workaround that only existed because of the circular source.
    expect(PANEL).not.toContain('bindingSourceProfileId');
  });
});
