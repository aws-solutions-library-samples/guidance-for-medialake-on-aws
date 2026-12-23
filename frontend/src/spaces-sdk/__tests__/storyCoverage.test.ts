/**
 * Every export of every SDK entry point has a story in the one "Spaces SDK" section of
 * Storybook. The helper reads the source; these tests pin how it decides, then run it on the
 * real entry points and story files.
 */
import { describe, expect, it } from 'vitest';
import {
  ENTRY_POINTS,
  allExports,
  exportedValues,
  sectionProblems,
  storyFiles,
  uncovered,
} from './sdkSurface';

const exportsOf = (over: Partial<Record<(typeof ENTRY_POINTS)[number], string[]>> = {}) => ({
  ui: [],
  media: [],
  data: [],
  shell: [],
  agents: [],
  ...over,
});

const story = (title: string, imports: string, body: string) => ({
  file: 'stories/x.stories.tsx',
  source: `${imports}\nexport default { title: '${title}' };\nexport const Basic = { render: () => ${body} };\n`,
});

describe('story coverage check (fixtures)', () => {
  const button = story(
    'Spaces SDK/UI/Buttons',
    "import { Button } from '@medialake/spaces-sdk/ui';",
    '<Button />'
  );

  it('passes when every export is imported from its alias and used', () => {
    expect(uncovered(exportsOf({ ui: ['Button'] }), [button])).toEqual([]);
  });

  it('fails an export with no story', () => {
    expect(uncovered(exportsOf({ ui: ['Button', 'Chip'] }), [button])).toEqual(['ui:Chip']);
  });

  it('fails an export that is imported but never used', () => {
    const unused = story(
      'Spaces SDK/UI/Buttons',
      "import { Button } from '@medialake/spaces-sdk/ui';",
      '<div />'
    );
    expect(uncovered(exportsOf({ ui: ['Button'] }), [unused])).toEqual(['ui:Button']);
  });

  it('fails a story that takes the component from the application, not the alias', () => {
    const direct = story(
      'Spaces SDK/UI/Buttons',
      "import { Button } from '@/shared/components/ui/primitives';",
      '<Button />'
    );
    expect(uncovered(exportsOf({ ui: ['Button'] }), [direct])).toEqual(['ui:Button']);
  });

  it('fails a story filed under the wrong entry point group', () => {
    const wrong = story(
      'Spaces SDK/Media/Buttons',
      "import { Button } from '@medialake/spaces-sdk/ui';",
      '<Button />'
    );
    expect(uncovered(exportsOf({ ui: ['Button'] }), [wrong])).toEqual(['ui:Button']);
  });

  it('does not count a name imported from another entry point', () => {
    const other = story(
      'Spaces SDK/UI/Buttons',
      "import { Button } from '@medialake/spaces-sdk/media';",
      '<Button />'
    );
    expect(uncovered(exportsOf({ ui: ['Button'] }), [other])).toEqual(['ui:Button']);
  });

  it('fails a story file with no exported story', () => {
    const empty = {
      file: 'stories/e.stories.tsx',
      source:
        "import { Button } from '@medialake/spaces-sdk/ui';\nexport default { title: 'Spaces SDK/UI/B' };\nconst x = <Button />;",
    };
    expect(uncovered(exportsOf({ ui: ['Button'] }), [empty])).toEqual(['ui:Button']);
    expect(sectionProblems([empty]).join()).toMatch(/no exported story/);
  });

  it('counts a renamed import by its exported name', () => {
    const renamed = story(
      'Spaces SDK/UI/Buttons',
      "import { Button as B } from '@medialake/spaces-sdk/ui';",
      '<B />'
    );
    expect(uncovered(exportsOf({ ui: ['Button'] }), [renamed])).toEqual([]);
  });

  it('keeps every story file inside the one section', () => {
    expect(sectionProblems([button])).toEqual([]);
    const outside = story(
      'UI/Buttons',
      "import { Button } from '@medialake/spaces-sdk/ui';",
      '<Button />'
    );
    expect(sectionProblems([outside]).join()).toMatch(/not under "Spaces SDK\/"/);
    const odd = story(
      'Spaces SDK/Other/B',
      "import { Button } from '@medialake/spaces-sdk/ui';",
      '<Button />'
    );
    expect(sectionProblems([odd]).join()).toMatch(/not an entry point group/);
  });
});

/** Stories that import a name and look as if they show it, and do not. */
describe('a story counts only when it really shows the export', () => {
  const file = (body: string, meta = "export default { title: 'Spaces SDK/UI/Kbd' };") => ({
    file: 'stories/k.stories.tsx',
    source: `import { Kbd } from '@medialake/spaces-sdk/ui';\n${meta}\n${body}`,
  });
  const missing = (body: string, meta?: string) =>
    uncovered(exportsOf({ ui: ['Kbd'] }), [file(body, meta)]);

  it('counts a JSX tag in a story', () => {
    expect(missing('export const A = { render: () => <Kbd /> };')).toEqual([]);
  });

  it('counts a call in a story, and a member of the name', () => {
    expect(missing('export const A = { render: () => <div>{Kbd()}</div> };')).toEqual([]);
    expect(missing('export const A = { render: () => <Kbd.Sub /> };')).toEqual([]);
  });

  it('counts a name shown through a helper component that a story renders', () => {
    expect(
      missing('function Demo() { return <Kbd />; }\nexport const A = { render: () => <Demo /> };')
    ).toEqual([]);
  });

  it('S4: a bare reference does not count', () => {
    expect(missing('const _unused = Kbd;\nexport const A = { render: () => <div /> };')).toEqual([
      'ui:Kbd',
    ]);
  });

  it('S16: a name passed as an argument does not count', () => {
    expect(missing('export const A = { render: () => <div>{String(Kbd)}</div> };')).toEqual([
      'ui:Kbd',
    ]);
  });

  it('a helper that no story renders does not count', () => {
    expect(
      missing('function Unused() { return <Kbd />; }\nexport const A = { render: () => <div /> };')
    ).toEqual(['ui:Kbd']);
  });

  it('S5: the title comes from the default export, not from another object', () => {
    const decoy =
      "const decoy = { title: 'Spaces SDK/UI/Kbd' };\nexport default { title: 'Elsewhere/Kbd' };";
    expect(missing('export const A = { render: () => <Kbd /> };', decoy)).toEqual(['ui:Kbd']);
    expect(
      sectionProblems([file('export const A = { render: () => <Kbd /> };', decoy)]).join()
    ).toMatch(/not under/);
  });

  it('reads the title when the default export is a named meta object', () => {
    const named = "const meta = { title: 'Spaces SDK/UI/Kbd' };\nexport default meta;";
    expect(missing('export const A = { render: () => <Kbd /> };', named)).toEqual([]);
  });

  it('S7: a story hidden with a !dev tag does not count', () => {
    expect(missing("export const A = { tags: ['!dev'], render: () => <Kbd /> };")).toEqual([
      'ui:Kbd',
    ]);
  });

  it('S7: a meta hidden with a !dev tag does not count', () => {
    const hidden = "export default { title: 'Spaces SDK/UI/Kbd', tags: ['!dev', '!autodocs'] };";
    expect(missing('export const A = { render: () => <Kbd /> };', hidden)).toEqual(['ui:Kbd']);
  });

  it('a story excluded by excludeStories does not count', () => {
    const excluded = "export default { title: 'Spaces SDK/UI/Kbd', excludeStories: /.*/ };";
    expect(missing('export const A = { render: () => <Kbd /> };', excluded)).toEqual(['ui:Kbd']);
    const some = "export default { title: 'Spaces SDK/UI/Kbd', excludeStories: ['A'] };";
    expect(missing('export const A = { render: () => <Kbd /> };', some)).toEqual(['ui:Kbd']);
  });

  it('a story left out by includeStories does not count', () => {
    const only = "export default { title: 'Spaces SDK/UI/Kbd', includeStories: ['B'] };";
    expect(missing('export const A = { render: () => <Kbd /> };', only)).toEqual(['ui:Kbd']);
  });

  it('an exported value that is not a story object does not count', () => {
    expect(missing('export const FIXTURE = <Kbd />;')).toEqual(['ui:Kbd']);
  });

  it('a story shown only in a comment or a string does not count', () => {
    expect(
      missing("export const A = { render: () => <div>{'<Kbd />'}</div> }; // <Kbd />")
    ).toEqual(['ui:Kbd']);
  });
});

describe('entry point exports that would hide names', () => {
  const names = (source: string) => exportedValues('x.ts', source);

  it('S1: a namespace re-export is reported', () => {
    expect(names("export * as everything from '@/config/design-system';")).toEqual([
      '* as everything from ' + "'@/config/design-system'",
    ]);
  });

  it('a star re-export and a default export are reported', () => {
    expect(names("export * from 'x';")[0]).toMatch(/^\* from/);
    expect(names('export default function Thing() {}')).toContain('default');
    expect(names('const a = 1; export default a;')).toContain('default');
  });

  it('enums and destructured exports are named', () => {
    expect(names('export enum Mode { A }')).toEqual(['Mode']);
    expect(names('export const { x: Extra } = { x: 1 };')).toEqual(['Extra']);
  });

  it('type-only exports are left out', () => {
    expect(names("export type { A } from 'x'; export { type B, c } from 'x';")).toEqual(['c']);
  });
});

describe('story coverage of the real entry points', () => {
  it('every export has a story, and every story file is in the "Spaces SDK" section', () => {
    const stories = storyFiles();
    expect(sectionProblems(stories)).toEqual([]);
    expect(uncovered(allExports(), stories)).toEqual([]);
  });
});
