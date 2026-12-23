/**
 * The Space registry: lazy imports over the generated copy in `src/spaces/`.
 *
 * The three tables (entry, manifest, language files) come from `import.meta.glob` WITHOUT
 * `eager`, so no Space (code, manifest or strings) is bundled with the code that imports this
 * module. Listing ids reads only the glob keys.
 * Default chunking applies; there is no chunking rule.
 *
 * shortcut: the entry glob is fixed at `src/index.tsx` (the manifest model pins `entry` to
 * that path). To allow other entry paths, widen the glob here and the model's `entry` pattern
 * together, then regenerate the schema.
 */
import type { LoadedSpace, SpaceLocales, SpaceManifest } from './types';
import { isValidSpaceId } from '@/authorization/utils/spaceAccess';

type EntryModule = {
  default?: LoadedSpace['Component'];
  perPageNotice?: boolean;
  fullHeight?: boolean;
};
type Importer<T> = () => Promise<T>;

const ENTRY_PATH = /^\/src\/spaces\/([^/]+)\/src\/index\.tsx$/;
const MANIFEST_PATH = /^\/src\/spaces\/([^/]+)\/space-manifest\.json$/;
const LOCALE_PATH = /^\/src\/spaces\/([^/]+)\/locales\/([a-z]{2,3}(?:-[A-Za-z0-9]+)*)\.json$/;

function idFrom(re: RegExp, path: string): string | null {
  const id = re.exec(path)?.[1];
  return isValidSpaceId(id) ? id : null;
}

export function spaceIdFromEntryPath(path: string): string | null {
  return idFrom(ENTRY_PATH, path);
}

export interface SpaceRegistry {
  /** Ids of the Spaces in this build, sorted. */
  ids(): string[];
  has(id: string): boolean;
  /** Imports only a Space's manifest (the launcher's tiles), never its code. */
  manifest(id: string): Promise<SpaceManifest>;
  /** Imports a Space's manifest and root component. Rejects when either import fails. */
  load(id: string): Promise<LoadedSpace>;
}

export function createSpaceRegistry(
  entries: Record<string, Importer<EntryModule>>,
  manifests: Record<string, Importer<SpaceManifest>>,
  locales: Record<string, Importer<Record<string, unknown>>> = {}
): SpaceRegistry {
  const entryById = new Map<string, Importer<EntryModule>>();
  for (const [path, importer] of Object.entries(entries)) {
    const id = idFrom(ENTRY_PATH, path);
    if (id) entryById.set(id, importer);
  }
  const manifestById = new Map<string, Importer<SpaceManifest>>();
  for (const [path, importer] of Object.entries(manifests)) {
    const id = idFrom(MANIFEST_PATH, path);
    if (id) manifestById.set(id, importer);
  }
  const localesById = new Map<string, Map<string, Importer<Record<string, unknown>>>>();
  for (const [path, importer] of Object.entries(locales)) {
    const m = LOCALE_PATH.exec(path);
    if (!m || !isValidSpaceId(m[1])) continue;
    if (!localesById.has(m[1])) localesById.set(m[1], new Map());
    localesById.get(m[1])!.set(m[2], importer);
  }
  // A Space needs both files; a folder with only one is not in the registry.
  const ids = [...entryById.keys()].filter((id) => manifestById.has(id)).sort();
  const known = new Set(ids);

  return {
    ids: () => [...ids],
    has: (id) => known.has(id),
    async manifest(id) {
      if (!known.has(id)) throw new Error(`unknown Space "${id}"`);
      return manifestById.get(id)!();
    },
    async load(id) {
      if (!known.has(id)) throw new Error(`unknown Space "${id}"`);
      const files = [...(localesById.get(id) ?? [])];
      const [manifest, module, strings] = await Promise.all([
        manifestById.get(id)!(),
        entryById.get(id)!(),
        Promise.all(files.map(async ([lang, importer]) => [lang, await importer()] as const)),
      ]);
      if (manifest.id !== id) {
        throw new Error(`Space "${id}": manifest id "${manifest.id}" does not match its folder`);
      }
      if (typeof module.default !== 'function') {
        throw new Error(`Space "${id}": the entry module has no default export component`);
      }
      return {
        manifest,
        Component: module.default,
        perPageNotice: module.perPageNotice === true,
        fullHeight: module.fullHeight === true,
        locales: Object.fromEntries(strings) as SpaceLocales,
      };
    },
  };
}

/** The registry of this build. */
export const spaceRegistry: SpaceRegistry = createSpaceRegistry(
  import.meta.glob<EntryModule>('/src/spaces/*/src/index.tsx'),
  import.meta.glob<SpaceManifest>('/src/spaces/*/space-manifest.json', { import: 'default' }),
  import.meta.glob<Record<string, unknown>>('/src/spaces/*/locales/*.json', { import: 'default' })
);
