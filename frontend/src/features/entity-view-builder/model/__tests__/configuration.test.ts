/**
 * The configuration model: bindings, the relationship profile, style presets, editing, the
 * header block, the arrangement and the graph.
 *
 * The rows that matter are the ones about ABSENCE and about INVARIANTS.
 *
 * **Absence**, because in this contract an absent key is a meaning, not a gap: an absent
 * binding is what makes a component draw its designed unbound state, an absent `pageSize`
 * is what makes the registry's default answer, and an absent `visible` is visible. So
 * every setter clears by DELETING, and a round trip has to leave the document byte-identical
 * — otherwise a hide-then-show, or a bind-then-clear, quietly makes the draft dirty forever.
 *
 * **Invariants**, because two of the graph rules are BLOCKING findings the form must not be
 * able to produce: an enabled graph with no launch point (`ENTITYVIEW-015`) and a default
 * depth outside the offered set (`ENTITYVIEW-014`). They live in the model rather than in
 * the form because the wizard composes the same block.
 */

import { describe, expect, it } from 'vitest';
import type { ViewColumns, ViewDefinitionBody } from '@/features/entities/view-renderer';
import { resolveArrangement } from '@/features/entities/view-renderer';
import {
  actionsOf,
  addActionSlot,
  sameJson,
  deleteSection,
  removeActionSlot,
  restoreSection,
  setActionSlot,
  setArrangement,
  setGraph,
  setHeaderAspect,
  setHeaderMediaSize,
  setHeaderBinding,
  setHeaderBindingList,
  setHeaderFlag,
  setRelationshipProfile,
  laneColumnsOf,
  nudgeSection,
  setGroupColumns,
  setPageColumns,
  setSectionBinding,
  setSectionDefault,
  setSectionEmptyFlag,
  setSectionHelpText,
  setSectionInlineEditing,
  setSectionLinking,
  setSectionSpan,
  setSectionZone,
  setSectionStyle,
  sectionById,
  sectionsOf,
} from '../composition';

function body(overrides: Partial<ViewDefinitionBody> = {}): ViewDefinitionBody {
  return {
    schemaVersion: '1',
    entityTypeId: 'person',
    sections: [
      { id: 'meta', component: 'metadata-table' },
      { id: 'credits', component: 'relationship-table' },
      { id: 'gallery', component: 'asset-gallery' },
    ],
    ...overrides,
  } as ViewDefinitionBody;
}

const section = (b: ViewDefinitionBody, id: string) => sectionById(b, id)!;

describe('sameJson — the no-op check every setter is built on', () => {
  /*
    This was `JSON.stringify(a) === JSON.stringify(b)`, which compares SPELLING, not value.
    Key order is not content in a JSON document — the server parses both spellings to the same
    dict — so a patch that rebuilt an object with the same values in a different order read as
    a change: a new body, a dirty draft and a re-render of every consumer, for nothing.

    A `delete` followed by a later re-add is the ordinary way that happens here: clearing the
    renderer and setting it again moves the key to the end of the object.
  */
  it('ignores key ORDER', () => {
    expect(sameJson({ a: 1, b: 2 }, { b: 2, a: 1 })).toBe(true);
    expect(sameJson({ outer: { a: 1, b: 2 } }, { outer: { b: 2, a: 1 } })).toBe(true);
  });

  it('does NOT ignore array order, because a list is ordered content', () => {
    // `subtitleBindings` compose in order and `allowedDepths` is sorted for exactly this
    // reason — two differently-ordered arrays are two different documents.
    expect(sameJson([1, 2], [2, 1])).toBe(false);
    expect(sameJson([1, 2], [1, 2])).toBe(true);
  });

  it('separates a missing key from a present one, whatever the count', () => {
    expect(sameJson({ a: 1 }, { a: 1, b: 2 })).toBe(false);
    expect(sameJson({ a: 1, b: undefined }, { a: 1, c: undefined })).toBe(false);
  });

  it('compares primitives and nulls by value', () => {
    expect(sameJson(null, null)).toBe(true);
    expect(sameJson(null, {})).toBe(false);
    expect(sameJson('a', 'a')).toBe(true);
    expect(sameJson(1, '1')).toBe(false);
    expect(sameJson([], {})).toBe(false);
  });

  it('re-adding a deleted key is still the same document', () => {
    // The concrete path: clear the renderer, set it back, and the key lands at the END.
    const bound = setRelationshipProfile(body(), 'credits', {
      relationshipType: 'performedIn',
      renderer: 'cards',
      pageSize: 10,
    });
    const cleared = setRelationshipProfile(bound, 'credits', { renderer: null });
    const restored = setRelationshipProfile(cleared, 'credits', { renderer: 'cards' });
    const before = section(bound, 'credits').relationshipProfile;
    const after = section(restored, 'credits').relationshipProfile;
    expect(Object.keys(after!)).not.toEqual(Object.keys(before!));
    expect(sameJson(after, before)).toBe(true);
    // Which is why re-applying it is a no-op rather than a fresh body.
    expect(setRelationshipProfile(restored, 'credits', { renderer: 'cards' })).toBe(restored);
  });
});

describe('setSectionBinding', () => {
  it('writes a binding and clears it by DELETING the key', () => {
    const bound = setSectionBinding(body(), 'meta', 'namespace', 'sch-person');
    expect(section(bound, 'meta').bindings).toEqual({ namespace: 'sch-person' });

    const cleared = setSectionBinding(bound, 'meta', 'namespace', null);
    // Not `{namespace: undefined}` and not `{}` — the whole block goes, so the document is
    // byte-identical to how it started.
    expect(section(cleared, 'meta')).not.toHaveProperty('bindings');
  });

  it('treats an empty string and an empty list as CLEARING, not as a value', () => {
    /*
      The server treats `None` and `[]` as absence deliberately — clearing the last field
      from a field-group leaves `fields: []`, and refusing that would make autosave fail
      mid-edit. Storing it would still be wrong: `{fields: []}` is a claim that someone
      chose emptiness, and it suppresses nothing the absence does not already suppress.
    */
    const withFields = setSectionBinding(body(), 'meta', 'fields', ['a', 'b']);
    expect(
      section(setSectionBinding(withFields, 'meta', 'fields', [])!, 'meta')
    ).not.toHaveProperty('bindings');
    expect(
      section(setSectionBinding(withFields, 'meta', 'fields', '')!, 'meta')
    ).not.toHaveProperty('bindings');
  });

  it('keeps the OTHER keys when one is cleared', () => {
    let next = setSectionBinding(body(), 'meta', 'namespace', 'sch-person');
    next = setSectionBinding(next, 'meta', 'fields', ['a']);
    next = setSectionBinding(next, 'meta', 'namespace', null);
    expect(section(next, 'meta').bindings).toEqual({ fields: ['a'] });
  });

  it('returns the SAME body for a no-op', () => {
    const bound = setSectionBinding(body(), 'meta', 'namespace', 'sch-person');
    expect(setSectionBinding(bound, 'meta', 'namespace', 'sch-person')).toBe(bound);
    // And clearing an absent key changes nothing.
    const base = body();
    expect(setSectionBinding(base, 'meta', 'namespace', null)).toBe(base);
    // Including for a list compared by VALUE, not identity.
    const listed = setSectionBinding(base, 'meta', 'fields', ['a', 'b']);
    expect(setSectionBinding(listed, 'meta', 'fields', ['a', 'b'])).toBe(listed);
  });
});

describe('setRelationshipProfile', () => {
  it('needs a relationship type before it will write anything', () => {
    // A profile without `relationshipType` is structurally invalid, so a patch that cannot
    // produce one writes nothing rather than a block the server refuses.
    const base = body();
    expect(setRelationshipProfile(base, 'credits', { pageSize: 10 })).toBe(base);
  });

  it('writes the type, then patches around it', () => {
    let next = setRelationshipProfile(body(), 'credits', { relationshipType: 'performedIn' });
    next = setRelationshipProfile(next, 'credits', { renderer: 'cards', pageSize: 10 });
    expect(section(next, 'credits').relationshipProfile).toEqual({
      relationshipType: 'performedIn',
      renderer: 'cards',
      pageSize: 10,
    });
  });

  it('clearing the TYPE removes the whole block', () => {
    const bound = setRelationshipProfile(body(), 'credits', {
      relationshipType: 'performedIn',
      pageSize: 10,
    });
    const cleared = setRelationshipProfile(bound, 'credits', { relationshipType: null });
    expect(section(cleared, 'credits')).not.toHaveProperty('relationshipProfile');
  });

  it('clears one key without disturbing the others', () => {
    const bound = setRelationshipProfile(body(), 'credits', {
      relationshipType: 'performedIn',
      renderer: 'cards',
      pageSize: 10,
    });
    const cleared = setRelationshipProfile(bound, 'credits', { renderer: null });
    expect(section(cleared, 'credits').relationshipProfile).toEqual({
      relationshipType: 'performedIn',
      pageSize: 10,
    });
  });

  it('returns the SAME body for a no-op patch', () => {
    const bound = setRelationshipProfile(body(), 'credits', { relationshipType: 'performedIn' });
    expect(setRelationshipProfile(bound, 'credits', { relationshipType: 'performedIn' })).toBe(
      bound
    );
  });

  describe('previewSize ≤ pageSize (ENTITYVIEW-018) is held here, not just in the form', () => {
    const bound = () =>
      setRelationshipProfile(body(), 'credits', { relationshipType: 'performedIn' });
    const profile = (b: ViewDefinitionBody) => section(b, 'credits').relationshipProfile!;

    it('measures against the CONTRACT DEFAULT when pageSize is absent', () => {
      /*
        The server substitutes 25 for an absent `pageSize` — that substitution is the whole
        reason the rule stays armed on hand-authored profiles. A form that capped the preview
        at the contract MAXIMUM of 100 instead let an author write `previewSize: 40` on a
        profile with no `pageSize` and reach a blocking finding with two keystrokes.
      */
      const next = setRelationshipProfile(bound(), 'credits', { previewSize: 40 });
      expect(profile(next).pageSize).toBeUndefined();
      expect(profile(next).previewSize).toBe(25);
    });

    it('re-clamps when the PAGE size is lowered afterwards', () => {
      // The order the form cannot control: a legal pair, then a smaller ceiling. Only the
      // setter sees both numbers at once, which is why the rule cannot live in the input.
      let next = setRelationshipProfile(bound(), 'credits', { pageSize: 50, previewSize: 20 });
      expect(profile(next).previewSize).toBe(20);
      next = setRelationshipProfile(next, 'credits', { pageSize: 8 });
      expect(profile(next).previewSize).toBe(8);
    });

    it('leaves a legal pair exactly as authored', () => {
      const next = setRelationshipProfile(bound(), 'credits', { pageSize: 30, previewSize: 6 });
      expect(profile(next)).toEqual({
        relationshipType: 'performedIn',
        pageSize: 30,
        previewSize: 6,
      });
    });

    it('raising the page size does NOT raise the preview', () => {
      // The rule is one-directional. A preview of 6 under a page of 50 is a choice, not a
      // clamp artefact, so widening the page must not rewrite it.
      let next = setRelationshipProfile(bound(), 'credits', { pageSize: 8, previewSize: 8 });
      next = setRelationshipProfile(next, 'credits', { pageSize: 60 });
      expect(profile(next).previewSize).toBe(8);
    });
  });
});

describe('setSectionHelpText', () => {
  const helpBody = () =>
    body({ sections: [{ id: 'help', component: 'help-block' }] } as Partial<ViewDefinitionBody>);

  it('writes a body, and a title beside it', () => {
    let next = setSectionHelpText(helpBody(), 'help', { body: 'Read this first.' });
    expect(section(next, 'help').helpText).toEqual({ body: 'Read this first.' });
    next = setSectionHelpText(next, 'help', { title: 'Before you start' });
    expect(section(next, 'help').helpText).toEqual({
      title: 'Before you start',
      body: 'Read this first.',
    });
  });

  it('refuses a TITLE with no body, because the contract requires the body', () => {
    // `helpText` is `{title?, body}` with `body` required, so a title-only block is not a
    // half-written help block — it is a document that cannot be saved.
    const next = setSectionHelpText(helpBody(), 'help', { title: 'Orphan' });
    expect(section(next, 'help')).not.toHaveProperty('helpText');
  });

  it('clearing the BODY removes the whole key, returning the unbound state', () => {
    const written = setSectionHelpText(helpBody(), 'help', {
      title: 'Before you start',
      body: 'Read this first.',
    });
    const cleared = setSectionHelpText(written, 'help', { body: '   ' });
    expect(section(cleared, 'help')).not.toHaveProperty('helpText');
  });

  it('keeps the author text VERBATIM, trimming only for the emptiness decision', () => {
    // Trimming the stored value looks harmless and is not: the field is controlled off this
    // document, so a per-keystroke trim makes a trailing space impossible to type.
    const next = setSectionHelpText(helpBody(), 'help', { body: 'Two words ' });
    expect(section(next, 'help').helpText?.body).toBe('Two words ');
  });

  it('returns the SAME body for a no-op patch', () => {
    const written = setSectionHelpText(helpBody(), 'help', { body: 'Read this first.' });
    expect(setSectionHelpText(written, 'help', { body: 'Read this first.' })).toBe(written);
  });
});

describe('setSectionStyle', () => {
  it('writes presets and deletes the block when the last one goes', () => {
    const styled = setSectionStyle(body(), 'gallery', { aspect: '4:5' });
    expect(section(styled, 'gallery').style).toEqual({ aspect: '4:5' });
    const cleared = setSectionStyle(styled, 'gallery', { aspect: null });
    expect(section(cleared, 'gallery')).not.toHaveProperty('style');
  });

  it('never writes `style.span` — Layout owns span through `placement`', () => {
    /*
      Both keys exist in the contract and `layout.ts` resolves `placement.span` FIRST. Story
      3.3 authors placement, so writing `style.span` too would resurrect a tiebreak that
      currently cannot matter. The setter's type does not admit it; this row pins the
      intent so a future widening has to argue with a test.
    */
    const styled = setSectionStyle(body(), 'gallery', { density: 'comfortable', aspect: '2:3' });
    expect(section(styled, 'gallery').style).not.toHaveProperty('span');
  });

  it('returns the SAME body for a no-op', () => {
    const styled = setSectionStyle(body(), 'gallery', { aspect: '4:5' });
    expect(setSectionStyle(styled, 'gallery', { aspect: '4:5' })).toBe(styled);
  });
});

describe('setSectionInlineEditing', () => {
  it('turning it OFF deletes the key rather than writing false', () => {
    const on = setSectionInlineEditing(body(), 'meta', true);
    expect(section(on, 'meta').inlineEditing).toBe(true);
    const off = setSectionInlineEditing(on, 'meta', false);
    expect(section(off, 'meta')).not.toHaveProperty('inlineEditing');
  });

  it('returns the SAME body for a no-op', () => {
    const base = body();
    expect(setSectionInlineEditing(base, 'meta', false)).toBe(base);
  });
});

describe('setSectionStyle — the map size preset', () => {
  it('writes the size and deletes it back to the default', () => {
    const sized = setSectionStyle(body(), 'credits', { size: 'compact' });
    expect(section(sized, 'credits').style).toEqual({ size: 'compact' });
    const cleared = setSectionStyle(sized, 'credits', { size: null });
    expect(section(cleared, 'credits')).not.toHaveProperty('style');
  });
});

describe('setSectionLinking — defaulted ON in code, so OFF is the only written value', () => {
  it('OFF writes `linking: false`; ON deletes the key, because absent IS linked', () => {
    const off = setSectionLinking(body(), 'credits', false);
    expect(section(off, 'credits').linking).toBe(false);
    const on = setSectionLinking(off, 'credits', true);
    expect(section(on, 'credits')).not.toHaveProperty('linking');
  });

  it('returns the SAME body for a no-op in either direction', () => {
    const base = body();
    expect(setSectionLinking(base, 'credits', true)).toBe(base);
    const off = setSectionLinking(base, 'credits', false);
    expect(setSectionLinking(off, 'credits', false)).toBe(off);
  });
});

describe('setSectionEmptyFlag — "Page default" is the key being absent', () => {
  it('writes true and false explicitly and null deletes the key', () => {
    const on = setSectionEmptyFlag(body(), 'credits', 'hideWhenEmpty', true);
    expect(section(on, 'credits').hideWhenEmpty).toBe(true);
    const off = setSectionEmptyFlag(on, 'credits', 'hideWhenEmpty', false);
    expect(section(off, 'credits').hideWhenEmpty).toBe(false);
    expect(
      section(setSectionEmptyFlag(off, 'credits', 'hideWhenEmpty', null), 'credits')
    ).not.toHaveProperty('hideWhenEmpty');
  });

  it('writes the two flags independently and returns the SAME body for a no-op', () => {
    const base = body();
    expect(setSectionEmptyFlag(base, 'credits', 'hideEmptyFields', null)).toBe(base);
    const off = setSectionEmptyFlag(base, 'credits', 'hideEmptyFields', false);
    expect(section(off, 'credits')).toEqual({
      id: 'credits',
      component: 'relationship-table',
      hideEmptyFields: false,
    });
    expect(setSectionEmptyFlag(off, 'credits', 'hideEmptyFields', false)).toBe(off);
  });
});

describe('setSectionDefault — the page-wide defaults', () => {
  it('writes body.sectionDefaults and drops the object with its last key', () => {
    const one = setSectionDefault(body(), 'hideEmptyFields', false);
    expect(one.sectionDefaults).toEqual({ hideEmptyFields: false });
    const two = setSectionDefault(one, 'hideWhenEmpty', true);
    expect(two.sectionDefaults).toEqual({ hideEmptyFields: false, hideWhenEmpty: true });
    const cleared = setSectionDefault(
      setSectionDefault(two, 'hideEmptyFields', null),
      'hideWhenEmpty',
      null
    );
    expect(cleared).not.toHaveProperty('sectionDefaults');
  });

  it('returns the SAME body for a no-op', () => {
    const base = body();
    expect(setSectionDefault(base, 'hideWhenEmpty', null)).toBe(base);
  });
});

describe('the header block', () => {
  it('writes and clears a single binding, dropping the block with the last key', () => {
    const titled = setHeaderBinding(body(), 'titleBinding', 'fullName');
    expect(titled.header).toEqual({ titleBinding: 'fullName' });
    expect(setHeaderBinding(titled, 'titleBinding', null)).not.toHaveProperty('header');
  });

  it('keeps ORDER in a binding list, and drops the key when it empties', () => {
    const listed = setHeaderBindingList(body(), 'badgeBindings', ['status', 'role']);
    expect(listed.header?.badgeBindings).toEqual(['status', 'role']);
    // Order is content: badges render in it, so a reorder is a real edit.
    const reordered = setHeaderBindingList(listed, 'badgeBindings', ['role', 'status']);
    expect(reordered.header?.badgeBindings).toEqual(['role', 'status']);
    expect(setHeaderBindingList(listed, 'badgeBindings', [])).not.toHaveProperty('header');
  });

  it('respects each flag’s OWN contract default when turning it off', () => {
    /*
      `keyArt` defaults to false and `breadcrumb` to true, so "off" is a deleted key for one
      and a written `false` for the other. Assuming one default for both is how a document
      acquires a redundant key that a round trip can never remove.
    */
    const keyArtOn = setHeaderFlag(body(), 'keyArt', true);
    expect(keyArtOn.header).toEqual({ keyArt: true });
    expect(setHeaderFlag(keyArtOn, 'keyArt', false)).not.toHaveProperty('header');

    const crumbOff = setHeaderFlag(body(), 'breadcrumb', false);
    expect(crumbOff.header).toEqual({ breadcrumb: false });
    expect(setHeaderFlag(crumbOff, 'breadcrumb', true)).not.toHaveProperty('header');
  });

  it('sets and clears the header aspect', () => {
    const aspected = setHeaderAspect(body(), '4:5');
    expect(aspected.header).toEqual({ aspect: '4:5' });
    expect(setHeaderAspect(aspected, null)).not.toHaveProperty('header');
  });

  it('sets and clears the header media size, with the absent key as the compact default', () => {
    const featured = setHeaderMediaSize(body(), 'feature');
    expect(featured.header).toEqual({ mediaSize: 'feature' });
    expect(setHeaderMediaSize(featured, 'feature')).toBe(featured);
    expect(setHeaderMediaSize(featured, null)).not.toHaveProperty('header');
    expect(setHeaderMediaSize(body(), null)).toEqual(body());
  });
});

describe('setArrangement', () => {
  it('is lossless: a rail placement survives a round trip through stacked', () => {
    /*
      A `{rail: true}` placement in a stacked view is inert but PERSISTED — the renderer
      keeps it in the leading flow. Stripping rail placements on the way to stacked would
      destroy an author's rail on a toggle they expect to be reversible.
    */
    const railed = body({
      arrangement: 'rail',
      sections: [{ id: 'ident', component: 'metadata-table', placement: { rail: true } }],
    });
    const stacked = setArrangement(railed, 'stacked');
    expect(section(stacked, 'ident').placement).toEqual({ rail: true });
    const back = setArrangement(stacked, 'rail');
    // The RESOLVED arrangement and the placement both come back. The key itself comes back
    // absent rather than as an explicit `'rail'`, which is the same document —
    // `resolveArrangement` maps both to `rail` and no reader distinguishes them.
    expect(resolveArrangement(back)).toBe('rail');
    expect(section(back, 'ident').placement).toEqual({ rail: true });
    expect(sectionsOf(back)).toEqual(sectionsOf(railed));
  });

  it('round-trips a body that never DECLARED an arrangement', () => {
    /*
      The fixture above states `arrangement: 'rail'` explicitly, which is the one case where
      writing the default back is indistinguishable from restoring it. Most documents omit
      the key — it carries a schema default — so the interesting round trip is the one that
      starts silent. Going back to `rail` deletes the key rather than writing the default,
      or a there-and-back switch would leave an author's document dirty over nothing.
    */
    const silent = body();
    expect(silent).not.toHaveProperty('arrangement');
    const stacked = setArrangement(silent, 'stacked');
    expect(stacked.arrangement).toBe('stacked');
    const back = setArrangement(stacked, 'rail');
    expect(back).not.toHaveProperty('arrangement');
    expect(JSON.stringify(back)).toBe(JSON.stringify(silent));
  });

  it('normalises an EXPLICIT rail key to absent, which is the same document', () => {
    /*
      Preserving which of the two spellings was written would need the setter to remember a
      key it just overwrote — impossible in a pure function over the current body, and worth
      nothing: `resolveArrangement` reads both as `rail`.
    */
    const explicit = body({ arrangement: 'rail' });
    const stacked = setArrangement(explicit, 'stacked');
    const back = setArrangement(stacked, 'rail');
    expect(back).not.toHaveProperty('arrangement');
    expect(resolveArrangement(back)).toBe(resolveArrangement(explicit));
  });

  it('returns the SAME body when the arrangement already holds — including by default', () => {
    const base = body();
    // Absent means `rail`, so setting `rail` on a body that omits the key is a no-op.
    expect(setArrangement(base, 'rail')).toBe(base);
  });
});

describe('setGraph holds the two rules the form must not be able to break', () => {
  it('enabling with no launch point turns the header action on', () => {
    // ENTITYVIEW-015: an enabled graph nothing can open is refused. The model answers the
    // rule rather than letting the form write a document the server rejects.
    const enabled = setGraph(body(), { enabled: true });
    expect(enabled.graph).toEqual({ enabled: true, launchPoints: { headerAction: true } });
  });

  it('turning the LAST launch point off leaves the graph enabled with one on', () => {
    let next = setGraph(body(), { enabled: true, launchPoints: { launcherSection: true } });
    next = setGraph(next, { launchPoints: { launcherSection: false } });
    const launch = next.graph?.launchPoints ?? {};
    expect(launch.headerAction === true || launch.launcherSection === true).toBe(true);
  });

  it('narrowing the allowed depths moves the default onto an offered one', () => {
    // ENTITYVIEW-014: a default outside the subset would open the modal at a depth the view
    // does not offer.
    let next = setGraph(body(), { enabled: true, allowedDepths: [1, 2, 3], defaultDepth: 3 });
    expect(next.graph?.defaultDepth).toBe(3);
    next = setGraph(next, { allowedDepths: [1, 2] });
    expect(next.graph?.defaultDepth).toBe(2);
  });

  it('an EMPTY allowed set disables the subset rule rather than clamping', () => {
    // The server only applies the rule when `allowedDepths` is non-empty, so an empty set
    // means "every depth" and must not drag the default anywhere.
    const next = setGraph(body(), { enabled: true, defaultDepth: 4, allowedDepths: [] });
    expect(next.graph?.defaultDepth).toBe(4);
    expect(next.graph).not.toHaveProperty('allowedDepths');
  });

  it('sorts the allowed depths, so two equal sets are one document', () => {
    const next = setGraph(body(), { allowedDepths: [3, 1, 2] });
    expect(next.graph?.allowedDepths).toEqual([1, 2, 3]);
  });

  it('enable then disable returns the document it started from', () => {
    /*
      `enabled: false` is the contract's own default, so it is deleted rather than written —
      and because enabling SYNTHESISES a launch point to hold ENTITYVIEW-015, a block left
      holding nothing but launch points is residue from that synthesis rather than a
      configuration. Both go, or a toggle the author flips twice leaves a diff to save.
    */
    const base = body();
    const enabled = setGraph(base, { enabled: true });
    expect(enabled.graph).toEqual({ enabled: true, launchPoints: { headerAction: true } });
    const off = setGraph(enabled, { enabled: false });
    expect(off).not.toHaveProperty('graph');
    expect(JSON.stringify(off)).toBe(JSON.stringify(base));
  });

  it('disabling KEEPS a block that is a real configuration', () => {
    // Depths and an allow-list are choices an author made, not synthesis — so they survive
    // the graph being switched off, launch points included, and re-enabling restores them.
    let next = setGraph(body(), { enabled: true, allowedDepths: [1, 2], defaultDepth: 2 });
    next = setGraph(next, { enabled: false });
    expect(next.graph).toEqual({
      launchPoints: { headerAction: true },
      allowedDepths: [1, 2],
      defaultDepth: 2,
    });
    expect(setGraph(next, { enabled: true }).graph?.allowedDepths).toEqual([1, 2]);
  });

  it('returns the SAME body for a no-op patch', () => {
    const enabled = setGraph(body(), { enabled: true });
    expect(setGraph(enabled, { enabled: true })).toBe(enabled);
  });

  it('returns the SAME body when a patch only reorders keys', () => {
    /*
      The equality check used to be `JSON.stringify`, which is ORDER-SENSITIVE: rebuilding
      the launch points with the same two values in the other order read as a change, so a
      no-op patch returned a new body and marked the draft dirty.
    */
    const start = setGraph(body(), {
      enabled: true,
      launchPoints: { headerAction: true, launcherSection: true },
    });
    const same = setGraph(start, { launchPoints: { launcherSection: true, headerAction: true } });
    expect(same).toBe(start);
  });
});

describe('action slots', () => {
  it('adds a row with an EMPTY workflow id, on purpose', () => {
    /*
      There is no workflow catalogue on either side — the server's own known-workflow set is
      `None` — so the author types the id. An empty id is structurally
      invalid, which is the point: the row exists to be filled, and the save that refuses it
      names the row.
    */
    const { body: next, index } = addActionSlot(body(), 'header');
    expect(index).toBe(0);
    expect(actionsOf(next)[0]).toEqual({
      placement: 'header',
      actionType: 'workflow-trigger',
      workflowId: '',
    });
  });

  it('a section slot carries its owner', () => {
    const { body: next } = addActionSlot(body(), 'section', 'gallery');
    expect(actionsOf(next)[0].sectionId).toBe('gallery');
  });

  it('patches a row, clearing the label by deleting it', () => {
    let next = addActionSlot(body(), 'header').body;
    next = setActionSlot(next, 0, { workflowId: 'wf-1', label: 'Re-run' });
    expect(actionsOf(next)[0]).toMatchObject({ workflowId: 'wf-1', label: 'Re-run' });
    next = setActionSlot(next, 0, { label: '  ' });
    expect(actionsOf(next)[0]).not.toHaveProperty('label');
  });

  it('removing the last row deletes the array', () => {
    const next = addActionSlot(body(), 'header').body;
    expect(removeActionSlot(next, 0)).not.toHaveProperty('actions');
  });

  it('ignores an out-of-range index rather than throwing', () => {
    const base = body();
    expect(setActionSlot(base, 3, { workflowId: 'x' })).toBe(base);
    expect(removeActionSlot(base, 3)).toBe(base);
  });
});

describe('deleting a section takes its action slots — and the undo brings them back', () => {
  it('drops the slots the section owned', () => {
    /*
      A `section` slot naming a section that no longer exists is ENTITYVIEW-016, which is
      BLOCKING. Leaving one behind would turn a delete into a document that cannot be saved,
      with the finding pointing at a section the author can no longer see.
    */
    let next = addActionSlot(body(), 'section', 'gallery').body;
    next = setActionSlot(next, 0, { workflowId: 'wf-1' });
    next = addActionSlot(next, 'header').body;
    next = setActionSlot(next, 1, { workflowId: 'wf-header' });

    const result = deleteSection(next, 'gallery');
    expect(actionsOf(result.body).map((slot) => slot.workflowId)).toEqual(['wf-header']);
    expect(result.removed?.actions?.map((entry) => entry.slot.workflowId)).toEqual(['wf-1']);
  });

  it('the undo restores the slot at its original position', () => {
    let next = addActionSlot(body(), 'header').body;
    next = setActionSlot(next, 0, { workflowId: 'wf-header' });
    next = addActionSlot(next, 'section', 'gallery').body;
    next = setActionSlot(next, 1, { workflowId: 'wf-owned' });

    const result = deleteSection(next, 'gallery');
    const restored = restoreSection(result.body, result.removed!);
    expect(actionsOf(restored).map((slot) => slot.workflowId)).toEqual(['wf-header', 'wf-owned']);
    // And the section itself is back where it was.
    expect(restored.sections?.map((s) => s.id)).toEqual(next.sections?.map((s) => s.id));
  });
});

describe('region column presets', () => {
  const grouped = (columns?: ViewColumns): ViewDefinitionBody =>
    ({
      schemaVersion: '1',
      entityTypeId: 'person',
      arrangement: 'stacked',
      groups: [{ id: 'g', label: 'G', ...(columns ? { columns } : {}) }],
      sections: [
        { id: 'a1', component: 'map', placement: { group: 'g', zone: 'a' } },
        { id: 'b1', component: 'timeline', placement: { group: 'g', zone: 'b' } },
        { id: 'a2', component: 'help-block', placement: { group: 'g', zone: 'a' } },
      ],
    }) as ViewDefinitionBody;

  it('resolves a lane the way the page does: stacked defaults to two, rail to one', () => {
    expect(laneColumnsOf(grouped(), 'g')).toBe('two');
    expect(laneColumnsOf(grouped('three'), 'g')).toBe('three');
    const rail = { ...body(), sections: [{ id: 'x', component: 'map' }] } as ViewDefinitionBody;
    expect(laneColumnsOf(rail, null)).toBe('one');
    expect(laneColumnsOf({ ...rail, columns: 'two' }, null)).toBe('two');
  });

  it('setGroupColumns writes the preset and null clears it', () => {
    const three = setGroupColumns(grouped(), 'g', 'three');
    expect(three.groups?.[0].columns).toBe('three');
    expect(setGroupColumns(three, 'g', null).groups?.[0]).not.toHaveProperty('columns');
  });

  it('setGroupColumns changes the preset and nothing else: no section is moved or rewritten', () => {
    const before = grouped();
    const after = setGroupColumns(before, 'g', 'one');
    expect(after.sections).toBe(before.sections);
  });

  it('setGroupColumns is a no-op for a preset the group already resolves to', () => {
    const base = grouped();
    expect(setGroupColumns(base, 'g', 'two')).toBe(base);
    expect(setGroupColumns(base, 'g', null)).toBe(base);
    expect(setGroupColumns(base, 'missing', 'three')).toBe(base);
    const three = grouped('three');
    expect(setGroupColumns(three, 'g', 'three')).toBe(three);
  });

  it('setPageColumns writes body.columns; choosing the rail default two is real, not a no-op', () => {
    const rail = { ...body(), sections: [{ id: 'x', component: 'map' }] } as ViewDefinitionBody;
    const two = setPageColumns(rail, 'two');
    expect(two.columns).toBe('two');
    expect(setPageColumns(two, null)).not.toHaveProperty('columns');
    const stacked = { ...rail, arrangement: 'stacked' } as ViewDefinitionBody;
    expect(setPageColumns(stacked, 'two')).toBe(stacked);
  });

  it('writes zone c and span 3', () => {
    const next = setSectionSpan(setSectionZone(grouped('three'), 'a1', 'c'), 'a1', 3);
    expect(section(next, 'a1').placement).toEqual({ group: 'g', zone: 'c', span: 3 });
  });

  it('nudges within the column the author sees, not across columns', () => {
    const down = nudgeSection(grouped(), 'a1', 1);
    expect(sectionsOf(down).map((s) => s.id)).toEqual(['b1', 'a2', 'a1']);
    // `a1` is last in column a now; nothing below it in its column.
    expect(nudgeSection(down, 'a1', 1)).toBe(down);
  });

  it('nudges across the whole lane when the preset has one column', () => {
    const one = grouped('one');
    expect(sectionsOf(nudgeSection(one, 'a1', 1)).map((s) => s.id)).toEqual(['b1', 'a1', 'a2']);
  });
});
