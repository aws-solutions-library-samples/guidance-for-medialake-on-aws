/**
 * The agent's navigation actions, read as results tabs (R 22a).
 *
 * In Agents, an action that would go to a search or to an asset opens or focuses a tab
 * instead of leaving the Space. Only those two kinds of page exist as tabs; any other
 * action (a list of collections, the pipeline canvas) is not a tab and returns null, so the
 * caller applies it as everywhere else.
 */
import { navigateTarget } from '@/features/chat/actionPolicy';
import type { UiActionData } from '@/features/chat/runtime/AssistantActionRenderers';
import { canStoreRequest, isAssetId, type TabRequest } from './tabRules';

const ASSET_PATH = /^\/assets\/([^/?#]+)\/?$/;

/** The id is checked after decoding (`isAssetId`, the backend's shape): `%2F` or `..` fail. */
const asset = (id: string): TabRequest | null =>
  isAssetId(id) ? { tool: 'get_asset', args: { asset_id: id } } : null;
const search = (q: string): TabRequest => ({
  tool: 'search_assets',
  args: { q },
});

/**
 * The tab an action stands for, or null. Null also when the tab could not be stored (a search
 * text too large for the stored item): a tab that vanishes on reload is worse than the usual way.
 */
export function tabRequestOfAction(action: UiActionData): TabRequest | null {
  const request = requestOfAction(action);
  return request && canStoreRequest(request) ? request : null;
}

function requestOfAction(action: UiActionData): TabRequest | null {
  const payload = action.payload ?? {};
  switch (action.actionType) {
    case 'navigate': {
      const path = navigateTarget(payload);
      if (!path) return null;
      const [pathname, query = ''] = path.split('?');
      const assetMatch = ASSET_PATH.exec(pathname);
      if (assetMatch) {
        try {
          return asset(decodeURIComponent(assetMatch[1]));
        } catch {
          return null;
        }
      }
      if (pathname.replace(/\/$/, '') === '/search') {
        return search(new URLSearchParams(query).get('q') ?? '');
      }
      return null;
    }
    case 'apply_search_filter': {
      const q = typeof payload.query === 'string' ? payload.query : '';
      return q ? search(q) : null;
    }
    case 'open_drawer': {
      const target = typeof payload.target === 'string' ? payload.target : 'asset';
      const id = typeof payload.id === 'string' ? payload.id : '';
      return target === 'asset' ? asset(id) : null;
    }
    default:
      return null;
  }
}
