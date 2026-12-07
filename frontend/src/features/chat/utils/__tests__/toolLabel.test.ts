/**
 * Tool identifiers reach the client MCP-qualified (`medialake-api___update_asset_tags`).
 * Post-deployment validation flagged that raw string being shown to users, including on
 * the approval card where it is part of deciding whether to permit a write.
 */
import { describe, expect, it } from 'vitest';

import { stripToolNamespace, toolLabel } from '../toolLabel';

describe('stripToolNamespace', () => {
  it('removes the MCP server prefix', () => {
    expect(stripToolNamespace('medialake-api___update_asset_tags')).toBe('update_asset_tags');
  });

  it('leaves an unqualified name alone', () => {
    expect(stripToolNamespace('propose_ui_action')).toBe('propose_ui_action');
  });
});

describe('toolLabel', () => {
  it('renders the gated write tools readably', () => {
    expect(toolLabel('medialake-api___update_asset_tags')).toBe('Update asset tags');
    expect(toolLabel('medialake-api___run_workflow_on_asset')).toBe('Run workflow on asset');
  });

  it('renders read tools readably', () => {
    expect(toolLabel('medialake-api___list_pipelines')).toBe('List pipelines');
    expect(toolLabel('medialake-api___search_assets')).toBe('Search assets');
  });

  it('keeps acronyms upper-case rather than sentence-casing them', () => {
    // "Propose ui action" would read as a typo.
    expect(toolLabel('propose_ui_action')).toBe('Propose UI action');
    expect(toolLabel('medialake-api___get_asset_id')).toBe('Get asset ID');
  });

  it('is safe on empty and unusual input', () => {
    expect(toolLabel(undefined)).toBe('');
    expect(toolLabel(null)).toBe('');
    expect(toolLabel('')).toBe('');
    // Trailing separator must not produce an empty label.
    expect(toolLabel('server___')).toBe('server___');
  });

  it('does not lose information the user needs to identify the tool', () => {
    // Distinct tools must not collapse to the same label.
    const a = toolLabel('medialake-api___update_asset_tags');
    const b = toolLabel('medialake-api___get_asset_tags');
    expect(a).not.toBe(b);
  });
});
