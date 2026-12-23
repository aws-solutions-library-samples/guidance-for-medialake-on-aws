/**
 * Every story in the "Spaces SDK" section renders, and the stories that read data show the
 * fixture they were given (so a wrong fixture shape, which would leave a hook on its error
 * state, fails here and not in a reviewer's browser).
 */
import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { composeStories } from '@storybook/react';
import { describe, expect, it } from 'vitest';

type StoryModule = Parameters<typeof composeStories>[0];
const modules = import.meta.glob<StoryModule>('../stories/*.stories.tsx', { eager: true });
const byName = (name: string) => {
  const entry = Object.entries(modules).find(([path]) => path.endsWith(`/${name}.stories.tsx`));
  if (!entry) throw new Error(`no story file ${name}`);
  return composeStories(entry[1]) as Record<string, React.ComponentType>;
};

describe('Spaces SDK stories render', () => {
  it.each(Object.keys(modules))(
    '%s: every story renders without throwing',
    (path) => {
      const stories = composeStories(modules[path]) as Record<string, React.ComponentType>;
      expect(Object.keys(stories).length).toBeGreaterThan(0);
      for (const [name, Story] of Object.entries(stories)) {
        const { container, unmount } = render(<Story />);
        expect(container, `${path} ${name}`).toBeTruthy();
        unmount();
      }
    },
    60_000
  );
});

describe('Spaces SDK stories show their fixtures', () => {
  const line = (label: RegExp) => screen.getByText(label).parentElement?.textContent ?? '';

  it('data: read hooks reach "ready" on their fixtures', async () => {
    const { Overview } = byName('data.library');
    render(<Overview />);
    await waitFor(() => expect(line(/useAsset:/)).toMatch(/ready a-1/));
    await waitFor(() => {
      expect(line(/useCollections:/)).toMatch(/ready 1/);
      expect(line(/useCollection:/)).toMatch(/ready Travel Photos/);
      expect(line(/useEntities:/)).toMatch(/ready 1/);
      expect(line(/useEntity:/)).toMatch(/ready Ada Lovelace/);
      expect(line(/useAssetBrowse:/)).toMatch(/ready/);
      expect(line(/useContentSearch:/)).toMatch(/ready/);
      expect(line(/useCollectionItems:/)).toMatch(/ready/);
    });
  });

  it('data: the client and the resource hooks answer from the fixtures', async () => {
    const { Overview } = byName('data.client');
    render(<Overview />);
    await waitFor(() => expect(screen.getByText(/List hook: First note/)).toBeTruthy());
    await waitFor(() => expect(screen.getByText(/Direct call: First note/)).toBeTruthy());
  });

  it('data: permissions follow the made-up viewer', async () => {
    const { Overview } = byName('data.permissions');
    render(<Overview />);
    expect(screen.getByText('Can read assets: true')).toBeTruthy();
    expect(screen.getByText('Can delete assets: false')).toBeTruthy();
    expect(screen.getByText(/Hidden by the gate/)).toBeTruthy();
  });

  it('shell: the Space hooks bind the story Space and its preferences', async () => {
    const { Overview } = byName('shell.space');
    render(<Overview />);
    expect(await screen.findByText('Hello from the story Space')).toBeTruthy();
    await waitFor(() => expect(screen.getByText(/Density: comfortable/)).toBeTruthy());
    await waitFor(() => expect(screen.getByText(/Stored items: 1/)).toBeTruthy());
  });

  it('shell: openIn opens a resource through the resolver', async () => {
    const { Overview } = byName('shell.openin');
    render(<Overview />);
    fireEvent.click(screen.getByRole('button', { name: /Open asset a1 in Library/ }));
    await waitFor(() => expect(screen.getByText('Opened: /s/library/assets/a1')).toBeTruthy());
    fireEvent.click(screen.getByRole('button', { name: /not there/ }));
    await waitFor(() => expect(screen.getByText(/Opened: \/s\/library\/assets\/a1/)).toBeTruthy());
  });

  it('shell: the slot shows its children in the bar', () => {
    const { Overview } = byName('shell.topbar');
    render(<Overview />);
    expect(screen.getByText('New')).toBeTruthy();
  });

  it('media: the cards show their data', () => {
    const { Overview } = byName('media.cards');
    render(<Overview />);
    expect(screen.getAllByText(/interview-take-2/).length).toBeGreaterThan(0);
    expect(screen.getByText('Travel Photos')).toBeTruthy();
    expect(screen.getByText('Ada Lovelace')).toBeTruthy();
  });

  it('media: comments show the fixture', async () => {
    const { Overview } = byName('media.comments');
    render(<Overview />);
    await waitFor(() => expect(screen.getByText(/second take is the keeper/)).toBeTruthy());
  });

  it('agents: the Bin lists the made-up assets', async () => {
    const { Overview } = byName('agents.chat');
    render(<Overview />);
    await waitFor(() => expect(screen.getAllByText(/interview-take-2/).length).toBeGreaterThan(0));
  });
});
