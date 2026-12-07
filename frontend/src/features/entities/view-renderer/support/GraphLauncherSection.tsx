/**
 * `graph-launcher` — the invitation strip that opens the Graph Modal.
 *
 * ## It publishes an opener. It does not build the modal.
 *
 * **The Graph Modal is separate work**, and the existing `RelationshipGraphModal` cannot be
 * reused: it takes `{assetId, isOpen, onClose}`, calls `useAssetGraph(assetId, …)` →
 * `GET entities/assets/{id}/graph`, centres an ASSET node and links its nodes to
 * `/assets/$assetId`. An entity graph centres an entity and links to
 * `/metadata/entities/$entityId`. The entity endpoint **does** exist
 * (`GET /entities/<entity_id>/graph`, `hops` 1–5 default 3 —
 * `entities/api/routes/get_entity_graph.py:21`) with **no frontend hook**.
 *
 * So this story publishes {@link ViewSurface.openGraph} and stops there. Building a
 * minimal entity graph modal here would mean a new hook plus a node layout the Graph Modal
 * replaces, and it would put a graph read on a page that does not need one.
 *
 * ## And the button is therefore NOT rendered until there is something behind it
 *
 * `ViewSurface.graphLaunch.available` is `false` while no page-level graph surface
 * exists, and the strip then renders its anatomy with an honest pending line **instead
 * of a button**. A button that opens nothing is the one outcome five stories of this
 * epic have refused, and hiding the whole section instead would hide a section the
 * author placed. One boolean flips when the modal is mounted.
 *
 * ## Three states
 *
 * | State | testid | Means |
 * |---|---|---|
 * | not placed | `graph-launcher-unbound-{id}` | `graph.enabled` / `launchPoints.launcherSection` is off — the authoring gap. |
 * | placed, no surface | `graph-launcher-pending-{id}` | The modal is not mounted. The strip renders; no button. |
 * | placed, surface ready | `graph-launcher-cta-{id}` | a real button through `ViewSurfaceContext`. |
 *
 * The gate is `=== true` on BOTH flags, defaulted in code
 * (`supportSectionModel.isGraphLauncherEnabled`): the contract's `default: false` on
 * each is a JSON-Schema ANNOTATION and no validator in this stack applies defaults.
 *
 * **No capability gate**, deliberately — the graph block carries presentation
 * constraints only, never access control.
 *
 * ## The header's `⊞ Explore graph` reads the SAME flag, through the other launch point
 *
 * It used not to. `HeaderActions` rendered it on `graph.enabled &&
 * launchPoints.headerAction` alone and called `onExploreGraph`, which `EntityViewRoute`
 * does not pass — so a press fell through to a logged intent and the button was inert
 * for the length of the epic. Hiding this section's button while leaving that one
 * shipped was the inconsistency, so the header now reads `graphLaunch.available` off the
 * same provider: one boolean, two launch points, and neither can claim a graph the other
 * knows is absent. Mounting the modal flips it once, for both.
 */

import { Network } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button } from '@/shared/components/ui/primitives';
import type { ViewComponentProps } from '../componentContract';
import { useViewSurface } from '../ViewSurfaceContext';
import { SupportEmptyBlock, SupportGapBlock } from './SupportChrome';

export function GraphLauncherSection({ section }: ViewComponentProps) {
  const { t } = useI18n('entities');
  // The definition's graph block reaches a section through the surface, because
  // `ViewComponentProps` is frozen and `summary.view` carries no graph echo.
  const { graphLaunch, openGraph } = useViewSurface();

  if (!graphLaunch.launcherSection) {
    return (
      <SupportGapBlock
        testId={`graph-launcher-unbound-${section.id}`}
        title={t('VIEW_RENDERER.GRAPH_LAUNCHER_UNBOUND')}
        description={t('VIEW_RENDERER.GRAPH_LAUNCHER_UNBOUND_DESC')}
      />
    );
  }

  return (
    <div data-testid={`graph-launcher-${section.id}`} data-graph-available={graphLaunch.available}>
      <SupportEmptyBlock
        testId={
          graphLaunch.available
            ? `graph-launcher-ready-${section.id}`
            : `graph-launcher-pending-${section.id}`
        }
        title={t('VIEW_RENDERER.GRAPH_LAUNCHER_TITLE')}
        description={
          graphLaunch.available
            ? t('VIEW_RENDERER.GRAPH_LAUNCHER_DESC')
            : t('VIEW_RENDERER.GRAPH_LAUNCHER_PENDING')
        }
      >
        {graphLaunch.available ? (
          // Reuses the header action's own label key rather than duplicating the
          // string: one graph, two launch points, one name for it.
          <Button
            variant="ghost"
            size="sm"
            onPress={() => openGraph()}
            data-testid={`graph-launcher-cta-${section.id}`}
            className="h-7 min-w-0 gap-1.5 px-2 text-micro-1"
          >
            <Network aria-hidden="true" className="size-3" />
            {t('VIEW_RENDERER.EXPLORE_GRAPH')}
          </Button>
        ) : null}
      </SupportEmptyBlock>
    </div>
  );
}
