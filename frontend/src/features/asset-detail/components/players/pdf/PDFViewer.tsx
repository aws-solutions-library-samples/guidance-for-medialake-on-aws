/**
 * PDFViewer Component
 *
 * PDF viewer using react-pdf with page navigation, zoom, and search.
 *
 * @requirements 8.1, 8.2, 8.3, 8.4, 8.5, 8.6
 */

import { useState, useCallback, useEffect } from 'react';
import { clsx } from 'clsx';
import { Document, Page, pdfjs } from 'react-pdf';
import { ChevronLeft, ChevronRight, ZoomIn, ZoomOut, Maximize2, Loader2 } from 'lucide-react';
import { useI18n } from '@/i18n';
import {
  isSignedMediaSrc,
  whenMediaRetryIsWorthIt,
  whenMediaSessionReady,
} from '@/shared/api/mediaSession';
import type { PlayerProps } from '../../../types/player.types';

import 'react-pdf/dist/Page/AnnotationLayer.css';
import 'react-pdf/dist/Page/TextLayer.css';

// Set up PDF.js worker — bundle it locally (Vite's `?url` import emits the
// worker as a hashed asset served from our own origin). Loading it from
// unpkg.com breaks in restricted environments and violates the deployed
// app's CSP.
import pdfWorkerSrc from 'pdfjs-dist/build/pdf.worker.min.mjs?url';

pdfjs.GlobalWorkerOptions.workerSrc = pdfWorkerSrc;

const MIN_ZOOM = 0.5;
const MAX_ZOOM = 3;
const ZOOM_STEP = 0.25;

export default function PDFViewer({ asset, className }: PlayerProps) {
  const { t } = useI18n(['assets']);
  const [numPages, setNumPages] = useState<number>(0);
  const [pageNumber, setPageNumber] = useState(1);
  const [scale, setScale] = useState(1);
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [pageInputValue, setPageInputValue] = useState('1');

  // pdf.js reads the file with XHR, which the media-session healer cannot retry
  // (it re-requests only <img> and <video>). Opening a document asset's link
  // directly raced the cookie mint: the /media/proxy read went out without the
  // CloudFront cookies, was rejected at the edge with 403, and the viewer showed
  // "Failed to load PDF" for good. So wait for the
  // mint before the first read, and retry once behind it, as OsdViewer does.
  const url = asset.url ?? '';
  const signed = url !== '' && isSignedMediaSrc(url);
  // The url whose cookies are known to be in place, and the retry count for it.
  // Both are keyed by url so a new asset starts clean without resetting state in
  // an effect.
  const [readyUrl, setReadyUrl] = useState<string | null>(null);
  const [retried, setRetried] = useState<{ url: string; n: number }>({ url: '', n: 0 });
  const attempt = retried.url === url ? retried.n : 0;
  const file = !signed || readyUrl === url ? asset.url : null;
  const waiting = signed && file === null;

  useEffect(() => {
    if (!signed) return;
    let cancelled = false;
    void whenMediaSessionReady().then(() => {
      if (!cancelled) setReadyUrl(url);
    });
    return () => {
      cancelled = true;
    };
  }, [url, signed]);

  // Handle document load success
  const handleDocumentLoadSuccess = useCallback(({ numPages }: { numPages: number }) => {
    setNumPages(numPages);
    setIsLoading(false);
    setError(null);
  }, []);

  // Handle document load error
  const handleDocumentLoadError = useCallback(
    (err: Error) => {
      // Once, behind the mint: "the cookies were not there yet" can only be true
      // one time, and a second failure is a real one (missing object, wrong tenant).
      if (signed && attempt === 0) {
        // Remounting <Document> (its key carries the attempt) re-reads the file.
        void whenMediaRetryIsWorthIt().then(() => setRetried({ url, n: 1 }));
        return;
      }
      setError(err.message || 'Failed to load PDF');
      setIsLoading(false);
    },
    [signed, attempt, url]
  );

  // Page navigation
  const goToPreviousPage = useCallback(() => {
    setPageNumber((prev) => {
      const newPage = Math.max(1, prev - 1);
      setPageInputValue(String(newPage));
      return newPage;
    });
  }, []);

  const goToNextPage = useCallback(() => {
    setPageNumber((prev) => {
      const newPage = Math.min(numPages, prev + 1);
      setPageInputValue(String(newPage));
      return newPage;
    });
  }, [numPages]);

  const goToPage = useCallback(
    (page: number) => {
      const validPage = Math.max(1, Math.min(numPages, page));
      setPageNumber(validPage);
      setPageInputValue(String(validPage));
    },
    [numPages]
  );

  // Handle page input
  const handlePageInputChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    setPageInputValue(e.target.value);
  };

  const handlePageInputBlur = () => {
    const page = parseInt(pageInputValue, 10);
    if (!isNaN(page)) {
      goToPage(page);
    } else {
      setPageInputValue(String(pageNumber));
    }
  };

  const handlePageInputKeyDown = (e: React.KeyboardEvent) => {
    if (e.key === 'Enter') {
      handlePageInputBlur();
    }
  };

  // Zoom controls
  const handleZoomIn = useCallback(() => {
    setScale((prev) => Math.min(MAX_ZOOM, prev + ZOOM_STEP));
  }, []);

  const handleZoomOut = useCallback(() => {
    setScale((prev) => Math.max(MIN_ZOOM, prev - ZOOM_STEP));
  }, []);

  const handleFitToWidth = useCallback(() => {
    setScale(1);
  }, []);

  // Keyboard shortcuts
  const handleKeyDown = useCallback(
    (e: React.KeyboardEvent) => {
      switch (e.key) {
        case 'ArrowLeft':
        case 'PageUp':
          e.preventDefault();
          goToPreviousPage();
          break;
        case 'ArrowRight':
        case 'PageDown':
          e.preventDefault();
          goToNextPage();
          break;
        case '+':
        case '=':
          e.preventDefault();
          handleZoomIn();
          break;
        case '-':
          e.preventDefault();
          handleZoomOut();
          break;
      }
    },
    [goToPreviousPage, goToNextPage, handleZoomIn, handleZoomOut]
  );

  const buttonClass = clsx(
    'p-2 rounded-lg transition-colors duration-150',
    'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary',
    'hover:bg-overlay-light text-text disabled:text-text-secondary',
    'disabled:cursor-not-allowed'
  );

  if (error) {
    return (
      <div
        className={clsx(
          'flex flex-col items-center justify-center h-full p-8',
          'bg-status-error-bg',
          className
        )}
      >
        <p className="text-status-error-text mb-2">{t('PLAYER.FAILED_TO_LOAD_PDF')}</p>
        <p className="text-sm text-text-secondary">{error}</p>
      </div>
    );
  }

  return (
    <div
      className={clsx('relative flex flex-col h-full rounded-b-xl overflow-hidden', className)}
      onKeyDown={handleKeyDown}
      tabIndex={0}
    >
      {/* Toolbar */}
      <div
        className={clsx(
          'flex items-center justify-between gap-4 px-4 py-2',
          'bg-surface border-b border-border'
        )}
      >
        {/* Page navigation */}
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={goToPreviousPage}
            disabled={pageNumber <= 1}
            className={buttonClass}
            aria-label={t('PLAYER.PREVIOUS_PAGE')}
            title={`${t('PLAYER.PREVIOUS_PAGE')} (←)`}
          >
            <ChevronLeft className="w-5 h-5" />
          </button>

          <div className="flex items-center gap-1">
            <input
              type="text"
              value={pageInputValue}
              onChange={handlePageInputChange}
              onBlur={handlePageInputBlur}
              onKeyDown={handlePageInputKeyDown}
              className={clsx(
                'w-12 px-2 py-1 text-center text-sm rounded',
                'bg-overlay-light text-text border-border',
                'border focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary'
              )}
              aria-label={t('PLAYER.PAGE_NUMBER')}
            />
            <span className="text-sm text-text-secondary">/ {numPages}</span>
          </div>

          <button
            type="button"
            onClick={goToNextPage}
            disabled={pageNumber >= numPages}
            className={buttonClass}
            aria-label={t('PLAYER.NEXT_PAGE')}
            title={`${t('PLAYER.NEXT_PAGE')} (→)`}
          >
            <ChevronRight className="w-5 h-5" />
          </button>
        </div>

        {/* Zoom controls */}
        <div className="flex items-center gap-2">
          <button
            type="button"
            onClick={handleZoomOut}
            disabled={scale <= MIN_ZOOM}
            className={buttonClass}
            aria-label={t('PLAYER.ZOOM_OUT')}
            title={`${t('PLAYER.ZOOM_OUT')} (-)`}
          >
            <ZoomOut className="w-5 h-5" />
          </button>

          <span className="text-sm text-text-secondary min-w-[4rem] text-center">
            {Math.round(scale * 100)}%
          </span>

          <button
            type="button"
            onClick={handleZoomIn}
            disabled={scale >= MAX_ZOOM}
            className={buttonClass}
            aria-label={t('PLAYER.ZOOM_IN')}
            title={`${t('PLAYER.ZOOM_IN')} (+)`}
          >
            <ZoomIn className="w-5 h-5" />
          </button>

          <button
            type="button"
            onClick={handleFitToWidth}
            className={buttonClass}
            aria-label={t('PLAYER.FIT_TO_WIDTH')}
            title={t('PLAYER.FIT_TO_WIDTH')}
          >
            <Maximize2 className="w-5 h-5" />
          </button>
        </div>
      </div>

      {/* PDF Document */}
      <div className={clsx('flex-1 overflow-auto', 'bg-surface')}>
        <div className="flex justify-center p-4">
          {!waiting && (
            <Document
              key={`${file}#${attempt}`}
              file={file}
              onLoadSuccess={handleDocumentLoadSuccess}
              onLoadError={handleDocumentLoadError}
              loading={
                <div className="flex items-center justify-center p-8">
                  <Loader2 className="w-8 h-8 animate-spin text-text-secondary" />
                </div>
              }
            >
              <Page
                pageNumber={pageNumber}
                scale={scale}
                loading={
                  <div className="flex items-center justify-center p-8">
                    <Loader2 className="w-8 h-8 animate-spin text-text-secondary" />
                  </div>
                }
                className="shadow-lg"
              />
            </Document>
          )}
        </div>
      </div>

      {/* Loading overlay */}
      {isLoading && (
        <div className="absolute inset-0 flex items-center justify-center bg-overlay-backdrop">
          <Loader2 className="w-12 h-12 text-overlay-text animate-spin" />
        </div>
      )}
    </div>
  );
}
