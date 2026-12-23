/**
 * The page's one entry to the identity record: a single compact row that opens the
 * Provenance & activity panel on its Identity tab.
 *
 * The faces, voice, appearances and evidence panels used to be pinned on the page, below the
 * designed content (rail) or after it (stacked). They now live in the panel
 * (`IdentityGovernancePanels`), and this row is what is left where they used to start, so a
 * reader who looked there still finds them.
 *
 * It is drawn for an identity (`isIdentityEntity`) on a surface that has a panel to open
 * (`openActivity`). The view builder's preview has none, so it gets no dead control. It shows
 * no count: the context summary the page already holds carries none for faces or evidence,
 * and a count would be a new request on every page open, which is what moving the panels
 * out was for.
 */

import { ScanFace } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button } from '@/shared/components/ui/primitives';
import type { ContextSummary } from '../api';
import type { Entity } from '../types';
import { isIdentityEntity } from './identity';
import { useViewSurface } from './ViewSurfaceContext';

export interface IdentityPanelEntryProps {
  entity?: Entity;
  summary?: ContextSummary;
  className?: string;
}

export function IdentityPanelEntry({ entity, summary, className }: IdentityPanelEntryProps) {
  const { t } = useI18n('entities');
  const { openActivity } = useViewSurface();
  if (!openActivity || !isIdentityEntity(entity, summary)) return null;

  return (
    <Button
      variant="ghost"
      size="sm"
      onPress={() => openActivity('identity')}
      data-testid="identity-panel-entry"
      className={className ?? 'w-full justify-start gap-1.5 text-[11px] font-bold'}
    >
      <ScanFace aria-hidden="true" className="size-3.5" />
      {t('VIEW_RENDERER.IDENTITY_ENTRY')}
    </Button>
  );
}
