/**
 * The missing-scope notice for one page: shown only when the page depends on a scope the user
 * lacks. A Space that shows it per page exports `perPageNotice = true` from its entry module,
 * and each page names the scopes it needs, so a page that needs none of the missing ones shows
 * nothing.
 */
import { useSpace } from '../context';
import { SpaceMissingScopesNotice } from './SpaceScreens';

export function PageScopeNotice({ needs }: { needs: readonly string[] }) {
  const { missingScopes } = useSpace();
  const lacking = needs.filter((scope) => missingScopes.includes(scope));
  return lacking.length > 0 ? <SpaceMissingScopesNotice scopes={lacking} /> : null;
}
