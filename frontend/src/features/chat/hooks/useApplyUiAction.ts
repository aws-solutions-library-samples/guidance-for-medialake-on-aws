/**
 * Apply a UI action the agent proposed (an AG-UI `ui_action` card), the same
 * way in the chat panel and on the expanded chat page.
 */
import { useCallback } from 'react';
import { useNavigate } from '@/shared/components/navigation/spaceLinks';
import { logger } from '@/utils/logger';
import { normaliseChangeSetPayload } from '@/features/workflow-canvas/agent/normaliseChangeSet';
import { setPendingCanvasChangeSet } from '@/features/workflow-canvas/agent/pendingChangeSet';
import { navigateTarget } from '../actionPolicy';
import type { UiActionData } from '../runtime/AssistantActionRenderers';

export function useApplyUiAction() {
  const navigate = useNavigate();
  // Apply a UI action proposed by the agent via an AG-UI `ui_action` card.
  // Reuses the same deterministic navigation the legacy handler used; the
  // action shape (type + payload) is identical, only the transport changed.
  return useCallback(
    (action: UiActionData) => {
      const payload = action.payload || {};
      switch (action.actionType) {
        case 'navigate': {
          const path = navigateTarget(payload);
          if (!path) {
            logger.warn('[Chat] navigate action has no usable app path', {
              actionId: action.actionId,
            });
            break;
          }
          const [pathname, queryString] = path.split('?');
          if (queryString) {
            const search = Object.fromEntries(new URLSearchParams(queryString));
            void navigate({ to: pathname, search } as never);
          } else {
            void navigate({ to: pathname });
          }
          break;
        }
        case 'apply_search_filter': {
          const query = (payload.query as string) || '';
          if (query) void navigate({ to: '/search', search: { q: query } });
          break;
        }
        case 'set_filter': {
          const field = (payload.field as string) || '';
          const value = payload.value;
          const search: Record<string, unknown> = {};
          if (field) {
            search[field] = value as never;
          }
          void navigate({ to: '/search', search } as never);
          break;
        }
        case 'open_drawer': {
          const target = (payload.target as string) || 'asset';
          const id = (payload.id as string) || '';
          const base = target === 'asset' ? '/assets' : `/${target}s`;
          void navigate({ to: id ? `${base}/${id}` : base } as never);
          break;
        }
        case 'apply_canvas_change_set': {
          // Hand the change set to the canvas and go there — the canvas applies it
          // once it has mounted. Deliberately not applied here: WorkflowCanvas calls
          // resetWorkflow() on mount in create mode, so anything written before the
          // route changed would be wiped by the page meant to show it.
          const proposed = normaliseChangeSetPayload(payload);
          if (!proposed) {
            logger.warn('[Chat] canvas change set had no usable nodes', {
              actionType: action.actionType,
            });
            break;
          }
          setPendingCanvasChangeSet(proposed);
          void navigate({ to: '/workflows/canvas' });
          break;
        }
        default:
          logger.info('[Chat] ui_action applied (no client handler)', {
            actionType: action.actionType,
          });
      }
    },
    [navigate]
  );
}
