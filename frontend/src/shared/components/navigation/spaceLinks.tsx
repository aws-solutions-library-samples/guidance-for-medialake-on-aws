/**
 * Links and navigation that follow the Space they are drawn in.
 *
 * The page components Console and Library share (search, assets, asset detail, collections,
 * entities) name their targets as Console's root addresses (`/assets/$assetId`). Inside Library
 * those addresses are Library's (`/s/library/assets/$assetId`), and a Viewer cannot open
 * Console's. One mechanism covers every call site: `Link`, `useNavigate` and `useMappedNavigate`
 * here wrap the router's own, and read a path map from context. With no map (Console, tests,
 * stories) they pass everything through unchanged. A Space that re-hosts the shared pages wraps
 * them in `PathMapProvider`.
 *
 * An address the map does not name (settings, workflows, review) passes through unchanged.
 *
 * shortcut: the wrappers are typed as the router's own so the call sites keep their route-tree
 * checking; the mapped path is built as a plain string at run time.
 */
import type * as React from 'react';
import { createContext, forwardRef, useCallback, useContext, type ReactNode } from 'react';
import {
  Link as RouterLink,
  useNavigate as useRouterNavigate,
  useRouter,
  type NavigateOptions,
} from '@tanstack/react-router';

/** One address pair: `from` is the shared page's own address, `to` the host Space's. */
export interface PathMapEntry {
  from: string;
  to: string;
  /** Last segments that are pages of their own, not an id (`/assets/duplicate-review`). */
  reserved?: readonly string[];
}
export type PathMap = readonly PathMapEntry[];

const PathMapContext = createContext<PathMap | null>(null);

export function PathMapProvider({ map, children }: { map: PathMap; children: ReactNode }) {
  return <PathMapContext.Provider value={map}>{children}</PathMapContext.Provider>;
}

export function usePathMap(): PathMap | null {
  return useContext(PathMapContext);
}

const trimSlash = (path: string) => (path.length > 1 ? path.replace(/\/+$/, '') : path);
const PARAM = /\$([A-Za-z_]\w*)/g;

function fill(pattern: string, values: (name: string) => string | undefined): string | null {
  let missing = false;
  const out = pattern.replace(PARAM, (_m, name: string) => {
    const value = values(name);
    if (value === undefined) missing = true;
    return value === undefined ? '' : encodeURIComponent(value);
  });
  return missing ? null : out;
}

/** The host address for a route pattern (`/assets/$assetId`) and its params; null when unmapped. */
export function mapRoute(
  map: PathMap,
  to: string,
  params?: Record<string, unknown>
): string | null {
  const wanted = trimSlash(to).toLowerCase();
  const entry = map.find((e) => trimSlash(e.from).toLowerCase() === wanted);
  if (!entry) return null;
  return fill(entry.to, (name) => {
    const value = params?.[name];
    return value === undefined || value === null ? undefined : String(value);
  });
}

const escapeRe = (s: string) => s.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');

/** The host address for a concrete address (`/assets/a1?x=1#top`); null when unmapped. */
export function mapHref(map: PathMap, href: string): string | null {
  const cut = href.search(/[?#]/);
  const path = trimSlash(cut === -1 ? href : href.slice(0, cut));
  const rest = cut === -1 ? '' : href.slice(cut);
  for (const entry of map) {
    const names: string[] = [];
    const source = trimSlash(entry.from)
      .split(PARAM)
      .map((part, i) => {
        if (i % 2 === 1) {
          names.push(part);
          return '([^/]+)';
        }
        return escapeRe(part);
      })
      .join('');
    const match = new RegExp(`^${source}$`, 'i').exec(path);
    if (!match) continue;
    const captured = match.slice(1);
    if (captured.some((v) => entry.reserved?.includes(v.toLowerCase()))) continue;
    // A captured segment is already encoded as the address holds it.
    const target = entry.to.replace(
      PARAM,
      (_m, name: string) => captured[names.indexOf(name)] ?? ''
    );
    return `${target}${rest}`;
  }
  return null;
}

/**
 * The shared page's own address for a host address (`/s/library/assets/a1` -> `/assets/a1`),
 * for code that reads the address bar. An address the map does not name comes back as given.
 */
export function unmapHref(map: PathMap | null, href: string): string {
  if (!map) return href;
  const inverse = map.map((e) => ({ from: e.to, to: e.from, reserved: e.reserved }));
  return mapHref(inverse, href) ?? href;
}

type Mappable = { to?: unknown; params?: unknown; href?: unknown };

/** The options with `to` / `href` moved into the host Space; unchanged when unmapped. */
export function mapOptions<T extends Mappable>(map: PathMap | null, options: T): T {
  if (!map) return options;
  if (typeof options.to === 'string') {
    const mapped = mapRoute(map, options.to, options.params as Record<string, unknown> | undefined);
    if (mapped) return { ...options, to: mapped, params: undefined };
  }
  if (typeof options.href === 'string') {
    const mapped = mapHref(map, options.href);
    if (mapped) return { ...options, href: mapped };
  }
  return options;
}

/** The router's `Link`, with its target moved into the host Space when the map names it. */
export const Link = forwardRef<HTMLAnchorElement, Record<string, unknown>>(
  function SpaceLink(props, ref) {
    const map = usePathMap();
    const Anchor = RouterLink as unknown as React.ComponentType<Record<string, unknown>>;
    return <Anchor ref={ref} {...mapOptions(map, props)} />;
  }
) as unknown as typeof RouterLink;

/** The router's `useNavigate`, with every target moved into the host Space when mapped. */
export const useNavigate: typeof useRouterNavigate = ((defaults?: object) => {
  const map = usePathMap();
  const navigate = useRouterNavigate(defaults as never) as (o: NavigateOptions) => Promise<void>;
  return useCallback(
    (options: NavigateOptions) => navigate(mapOptions(map, options as Mappable) as NavigateOptions),
    [map, navigate]
  );
}) as never;

/**
 * `router.navigate`, for code that holds the router rather than a hook result (an effect
 * callback, a ref). Returns a function with the same mapping.
 */
export function useMappedNavigate(): (options: NavigateOptions) => Promise<void> {
  const map = usePathMap();
  const router = useRouter({ warn: false });
  return useCallback(
    (options) => router.navigate(mapOptions(map, options as Mappable) as NavigateOptions),
    [map, router]
  );
}
