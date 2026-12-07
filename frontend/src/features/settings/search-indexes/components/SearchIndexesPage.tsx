/**
 * SearchIndexesPage
 *
 * Full search index management page at /settings/search-indexes.
 * Composes IndexList, CreateIndexModal, and IndexDetailPanel.
 * Manages selected index state and modal open state.
 * Wrapped with FeatureErrorBoundary + QueryErrorResetBoundary.
 */

import { useState, useCallback } from 'react';
import { QueryErrorResetBoundary } from '@tanstack/react-query';
import { Plus } from 'lucide-react';
import { useI18n } from '@/i18n';
import { Button, Surface } from '@/shared/components/ui/primitives';
import { FeatureErrorBoundary } from '@/shared/components/errors';
import { IndexList } from './IndexList';
import { VectorIndexList } from './VectorIndexList';
import { CreateIndexModal } from './CreateIndexModal';
import { IndexDetailPanel } from './IndexDetailPanel';

export function SearchIndexesPage() {
  const { t } = useI18n('settings');

  const [selectedIndexId, setSelectedIndexId] = useState<string | null>(null);
  const [isCreateModalOpen, setIsCreateModalOpen] = useState(false);

  const handleSelectIndex = useCallback((indexId: string) => {
    setSelectedIndexId(indexId);
  }, []);

  const handleCloseDetail = useCallback(() => {
    setSelectedIndexId(null);
  }, []);

  return (
    <QueryErrorResetBoundary>
      {({ reset }) => (
        <FeatureErrorBoundary feature="SearchIndexes" onReset={reset}>
          <div className="mx-auto max-w-screen-2xl px-6 py-6 space-y-6">
            <Surface variant="panel">
              <Surface.Header>
                <div className="flex items-center justify-between">
                  <div>
                    <h1 className="text-2xl font-semibold text-[var(--color-text)]">
                      {t('INDEXES.TITLE')}
                    </h1>
                    <p className="text-sm text-[var(--color-text-secondary)] mt-1">
                      {t('INDEXES.DESC')}
                    </p>
                  </div>
                  <Button variant="primary" size="sm" onPress={() => setIsCreateModalOpen(true)}>
                    <Plus className="w-4 h-4 mr-1" />
                    {t('INDEXES.CREATE')}
                  </Button>
                </div>
              </Surface.Header>
              <Surface.Body className="p-0">
                <IndexList onSelectIndex={handleSelectIndex} />
              </Surface.Body>
            </Surface>

            {/*
              The vector registry, as a SECOND panel rather than a tab or a merged
              grid. Two panels because these are two different kinds of thing, and
              flattening them would have to lie about one of them: a lexical
              projection has no modality or geometry, and a vector space has no
              schema and cannot be created from this page. A tab would hide one of
              them behind a click for no benefit — there are three rows and nine.
            */}
            <Surface variant="panel">
              <Surface.Header>
                <div>
                  <h2 className="text-lg font-semibold text-[var(--color-text)]">
                    {t('INDEXES.VECTOR.TITLE')}
                  </h2>
                  <p className="text-sm text-[var(--color-text-secondary)] mt-1">
                    {t('INDEXES.VECTOR.DESC')}
                  </p>
                </div>
              </Surface.Header>
              <Surface.Body className="p-0">
                <VectorIndexList />
              </Surface.Body>
            </Surface>
          </div>

          {/* Overlays */}
          <CreateIndexModal
            isOpen={isCreateModalOpen}
            onClose={() => setIsCreateModalOpen(false)}
          />

          <IndexDetailPanel indexId={selectedIndexId} onClose={handleCloseDetail} />
        </FeatureErrorBoundary>
      )}
    </QueryErrorResetBoundary>
  );
}
