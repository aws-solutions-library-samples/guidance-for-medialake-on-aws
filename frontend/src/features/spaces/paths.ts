/**
 * Which frame a path renders in. Three results:
 *
 * - `space`: every path under `/s/` is a Space's and renders in the Space frame.
 * - `shell`: the root pages that belong to the shell and stay open to every signed-in user
 *   (`/spaces`, `/me`, `/me/agents`, `/help`, `/chat/<id>`, `/interrupts/<id>` and both sign-in
 *   callbacks) render under the shell top bar alone, with no Space's sidebar.
 * - `console`: every other path renders in Console's frame, gated on Console's entry permission.
 *
 * The router matches path segments without case (its default, kept for the whole app), so
 * `/S/agents/` reaches the Space route. The `/s` segment is therefore matched without case
 * here too, so the frame and the route never disagree. The Space id keeps its case: the
 * entry check and the registry treat `Agents` and `agents` as different ids.
 */
export const SPACE_PREFIX = '/s/';

const SPACE_PATH = /^\/s(?:\/|$)/i;

export function isSpacePath(pathname: string): boolean {
  return SPACE_PATH.test(pathname);
}

/** Console's Space id: its routes are the root routes, and its tile opens `/`. */
export const CONSOLE_SPACE_ID = 'console';

export type Frame = 'space' | 'shell' | 'console';

// One segment of a path, not empty, no slash.
const SEG = '[^/]+';
// Without case and with an optional trailing slash, as the router matches.
const SHELL_PATHS = new RegExp(
  `^/(?:spaces|me|me/agents|help(?:/.*)?|chat/${SEG}|interrupts/${SEG}|oauth/callback|integrations/oauth/callback)/?$`,
  'i'
);

export function frameFor(pathname: string): Frame {
  if (SPACE_PATH.test(pathname)) return 'space';
  if (SHELL_PATHS.test(pathname)) return 'shell';
  return 'console';
}

/** The Space id segment of a Space path (`/s/<id>/...`), or null for `/s` and `/s/`. */
export function spaceIdFromPath(pathname: string): string | null {
  if (!SPACE_PATH.test(pathname)) return null;
  const segment = pathname.slice(SPACE_PREFIX.length).split('/')[0];
  return segment ? segment : null;
}

/**
 * The path below `/s/<id>/` as the address holds it. The router's splat is decoded, which
 * turns `%2F` into a slash and `%25` into a bare `%`; the address keeps both encoded, so an
 * id with a slash or a percent sign stays one segment. Read the address, not the splat, when
 * a segment is an id.
 */
export function rawSubpath(pathname: string): string {
  return pathname.replace(/^\/s\/[^/]*\/?/i, '');
}

/** The path of a Space's own route `subpath` (no leading slash). */
export function spaceHref(spaceId: string, subpath = ''): string {
  return `${SPACE_PREFIX}${spaceId}/${subpath.replace(/^\/+/, '')}`;
}
