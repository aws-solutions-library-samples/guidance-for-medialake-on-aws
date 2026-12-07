/**
 * DocumentViewer — PDF viewer with page navigation.
 *
 * Reuses the asset-detail react-pdf integration pattern (worker bundling, CSS)
 * without modifying asset-detail files. Paged, not timed: `seekToPage(page)` /
 * `seekTo(page)` navigate to a 1-based page (document segment anchors are
 * PAGE_RANGE). `getContentRect()` returns the rendered page's pixel box so page
 * notes / text-selection highlights project against the page, not the DOM
 * scroll container.
 */

import { useCallback, useEffect, useImperativeHandle, useRef, useState } from 'react';
import { clsx } from 'clsx';
import { Document, Page, pdfjs } from 'react-pdf';
import { ChevronLeft, ChevronRight } from 'lucide-react';
import { Button, Spinner } from '@/shared/components/ui/primitives';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import { fromNormalized, toNormalized } from './geometry';
import { createContentRectNotifier } from './contentRectNotifier';
import type { AssetViewerHandle, AssetViewerProps, ContentRect, ViewerCapabilities } from './types';

import 'react-pdf/dist/Page/AnnotationLayer.css';
import 'react-pdf/dist/Page/TextLayer.css';
import pdfWorkerSrc from 'pdfjs-dist/build/pdf.worker.min.mjs?url';

pdfjs.GlobalWorkerOptions.workerSrc = pdfWorkerSrc;

const CAPABILITIES: ViewerCapabilities = {
  timeline: false,
  zoomPan: false,
  pages: true,
  frameStepping: false,
  regionDrawing: false,
  textSelection: true,
  anchorKinds: ['PAGE_RANGE'],
};

export function DocumentViewer({ asset, events, handleRef, className }: AssetViewerProps) {
  const { t } = useI18n('review');
  const pageRef = useRef<HTMLDivElement | null>(null);
  const [numPages, setNumPages] = useState(0);
  const [pageNumber, setPageNumber] = useState(1);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState(false);

  const goToPage = useCallback(
    (page: number) => {
      setPageNumber((prev) => {
        const next = numPages > 0 ? Math.max(1, Math.min(numPages, page)) : Math.max(1, page);
        if (next !== prev) events?.onPageChange?.(next);
        return next;
      });
    },
    [numPages, events]
  );

  const computeContentRect = useCallback((): ContentRect | null => {
    const el = pageRef.current?.querySelector('.react-pdf__Page');
    if (!el) return null;
    const cb = el.getBoundingClientRect();
    return { left: cb.left, top: cb.top, width: cb.width, height: cb.height };
  }, []);

  const latest = useRef({ computeContentRect, goToPage });
  useEffect(() => {
    latest.current = { computeContentRect, goToPage };
  }, [computeContentRect, goToPage]);

  // The page box only exists (and changes size) once react-pdf has rendered the
  // page; announce it so overlays re-project. Wired to Page.onRenderSuccess.
  const [rectNotifier] = useState(createContentRectNotifier);

  useImperativeHandle(
    handleRef,
    (): AssetViewerHandle => ({
      capabilities: CAPABILITIES,
      getContentRect: () => latest.current.computeContentRect(),
      toNormalized: (point) => {
        const rect = latest.current.computeContentRect();
        return rect ? toNormalized(rect, point) : { x: 0, y: 0 };
      },
      fromNormalized: (point) => {
        const rect = latest.current.computeContentRect();
        return rect ? fromNormalized(rect, point) : { x: 0, y: 0 };
      },
      // `positionMs` is a 1-based page for paged viewers (see interface docs).
      seekTo: (page) => latest.current.goToPage(page),
      seekToPage: (page) => latest.current.goToPage(page),
      getFrameContext: () => null,
      subscribeContentRect: rectNotifier.subscribe,
    }),
    [rectNotifier]
  );

  return (
    <div className={clsx('relative flex h-full w-full flex-col', className)}>
      <div className="flex flex-1 items-start justify-center overflow-auto p-4">
        <div ref={pageRef}>
          <Document
            file={asset.url}
            onLoadSuccess={({ numPages: n }) => {
              setNumPages(n);
              setIsLoading(false);
              setError(false);
              events?.onReady?.();
            }}
            onLoadError={(err) => {
              logger.warn('[DocumentViewer] PDF load error', { error: err?.message });
              setError(true);
              setIsLoading(false);
            }}
            loading={
              <div className="flex items-center justify-center py-16" role="status">
                <Spinner size="lg" />
                <span className="sr-only">{t('WORKSPACE.VIEWER.LOADING')}</span>
              </div>
            }
          >
            <Page
              pageNumber={pageNumber}
              renderTextLayer
              renderAnnotationLayer={false}
              onRenderSuccess={rectNotifier.notify}
            />
          </Document>
          {error && (
            <p className="py-16 text-center text-sm text-text-secondary">
              {t('WORKSPACE.VIEWER.LOAD_ERROR')}
            </p>
          )}
        </div>
      </div>
      {!isLoading && !error && (
        <div className="flex items-center justify-center gap-3 border-t border-border px-3 py-2">
          <Button
            variant="ghost"
            size="sm"
            onPress={() => goToPage(pageNumber - 1)}
            isDisabled={pageNumber <= 1}
            aria-label={t('WORKSPACE.VIEWER.PREV_PAGE')}
          >
            <ChevronLeft size={16} />
          </Button>
          <span className="text-sm text-text-secondary">
            {t('WORKSPACE.VIEWER.PAGE_OF', { page: pageNumber, total: numPages })}
          </span>
          <Button
            variant="ghost"
            size="sm"
            onPress={() => goToPage(pageNumber + 1)}
            isDisabled={pageNumber >= numPages}
            aria-label={t('WORKSPACE.VIEWER.NEXT_PAGE')}
          >
            <ChevronRight size={16} />
          </Button>
        </div>
      )}
    </div>
  );
}

export default DocumentViewer;
