/**
 * ArchiveViewer Component
 *
 * Archive viewer showing file listing with names, sizes, and extraction option.
 *
 * @requirements 3.9
 */

import { useState } from 'react';
import { clsx } from 'clsx';
import { Archive, File, Folder, Download, ChevronRight, ChevronDown } from 'lucide-react';
import { useI18n } from '@/i18n';
import { useInPlayerDownload } from '../../../hooks/useInPlayerDownload';
import { formatFileSize } from '../../../utils/metadata-formatters';
import type { PlayerProps } from '../../../types/player.types';

// Mock archive contents (in real implementation, this would come from backend)
interface ArchiveEntry {
  name: string;
  path: string;
  size: number;
  isDirectory: boolean;
  children?: ArchiveEntry[];
}

function generateMockArchiveContents(): ArchiveEntry[] {
  // Generate mock contents based on archive name
  return [
    {
      name: 'src',
      path: 'src/',
      size: 0,
      isDirectory: true,
      children: [
        { name: 'index.ts', path: 'src/index.ts', size: 2048, isDirectory: false },
        { name: 'utils.ts', path: 'src/utils.ts', size: 1536, isDirectory: false },
        {
          name: 'components',
          path: 'src/components/',
          size: 0,
          isDirectory: true,
          children: [
            {
              name: 'Button.tsx',
              path: 'src/components/Button.tsx',
              size: 3072,
              isDirectory: false,
            },
            { name: 'Card.tsx', path: 'src/components/Card.tsx', size: 2560, isDirectory: false },
          ],
        },
      ],
    },
    { name: 'package.json', path: 'package.json', size: 1024, isDirectory: false },
    { name: 'README.md', path: 'README.md', size: 4096, isDirectory: false },
    { name: 'tsconfig.json', path: 'tsconfig.json', size: 512, isDirectory: false },
  ];
}

interface ArchiveEntryRowProps {
  entry: ArchiveEntry;
  depth: number;
  onDownload?: (path: string) => void;
}

function ArchiveEntryRow({ entry, depth, onDownload }: ArchiveEntryRowProps) {
  const [isExpanded, setIsExpanded] = useState(depth < 1);

  const handleToggle = () => {
    if (entry.isDirectory) {
      setIsExpanded(!isExpanded);
    }
  };

  return (
    <>
      <div
        className={clsx(
          'flex items-center gap-2 py-2 px-4 cursor-pointer',
          'hover:bg-[var(--surface-bg-hover)]'
        )}
        style={{ paddingLeft: `${depth * 20 + 16}px` }}
        onClick={handleToggle}
        role="row"
      >
        {/* Expand/collapse icon for directories */}
        {entry.isDirectory ? (
          <button
            type="button"
            className="p-0.5 text-text-secondary"
            aria-label={isExpanded ? 'Collapse' : 'Expand'}
          >
            {isExpanded ? (
              <ChevronDown className="w-4 h-4" />
            ) : (
              <ChevronRight className="w-4 h-4" />
            )}
          </button>
        ) : (
          <span className="w-5" />
        )}

        {/* Icon */}
        {entry.isDirectory ? (
          <Folder className="w-5 h-5 text-status-warning-text" />
        ) : (
          <File className="w-5 h-5 text-text-secondary" />
        )}

        {/* Name */}
        <span className="flex-1 text-sm text-text truncate">{entry.name}</span>

        {/* Size */}
        {!entry.isDirectory && (
          <span className="text-xs text-text-secondary">{formatFileSize(entry.size)}</span>
        )}

        {/* Download button for files */}
        {!entry.isDirectory && onDownload && (
          <button
            type="button"
            onClick={(e) => {
              e.stopPropagation();
              onDownload(entry.path);
            }}
            className={clsx(
              'p-1 rounded opacity-0 group-hover:opacity-100',
              'hover:bg-overlay-light text-text-secondary'
            )}
            aria-label={`Download ${entry.name}`}
          >
            <Download className="w-4 h-4" />
          </button>
        )}
      </div>

      {/* Children */}
      {entry.isDirectory && isExpanded && entry.children && (
        <>
          {entry.children.map((child) => (
            <ArchiveEntryRow
              key={child.path}
              entry={child}
              depth={depth + 1}
              onDownload={onDownload}
            />
          ))}
        </>
      )}
    </>
  );
}

export default function ArchiveViewer({ asset, className }: PlayerProps) {
  const { t } = useI18n(['assets', 'common']);
  const contents = generateMockArchiveContents();

  // Count total files and calculate total size
  const countFiles = (entries: ArchiveEntry[]): { files: number; size: number } => {
    let files = 0;
    let size = 0;
    entries.forEach((entry) => {
      if (entry.isDirectory && entry.children) {
        const childCounts = countFiles(entry.children);
        files += childCounts.files;
        size += childCounts.size;
      } else if (!entry.isDirectory) {
        files += 1;
        size += entry.size;
      }
    });
    return { files, size };
  };

  const { files: totalFiles, size: totalSize } = countFiles(contents);

  // The whole archive, as the player has it. Per-entry downloads would need the server
  // to extract one member, which it does not do, so entries get no download button
  // rather than one that does nothing.
  const { downloadInPlayer, canDownload, isStarting } = useInPlayerDownload(asset.assetId);

  return (
    <div
      className={clsx(
        'flex flex-col h-full',
        'rounded-b-xl overflow-hidden',
        'bg-surface',
        className
      )}
    >
      {/* Header */}
      <div
        className={clsx(
          'flex items-center justify-between px-4 py-3',
          'bg-surface border-b border-border'
        )}
      >
        <div className="flex items-center gap-3">
          <Archive className="w-6 h-6 text-text-secondary" />
          <div>
            <h3 className="font-medium text-text">{asset.name}</h3>
            <p className="text-xs text-text-secondary">
              {t('PLAYER.FILES_UNCOMPRESSED', {
                count: totalFiles,
                size: formatFileSize(totalSize),
              })}
            </p>
          </div>
        </div>

        <button
          type="button"
          onClick={downloadInPlayer}
          disabled={!canDownload || isStarting}
          title={canDownload ? undefined : t('DOWNLOADS.NO_PERMISSION')}
          className={clsx(
            'flex items-center gap-2 px-4 py-2 rounded-lg',
            'bg-primary hover:bg-primary/80 text-text-on-primary',
            'transition-colors duration-150',
            'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary',
            'disabled:opacity-50 disabled:cursor-not-allowed'
          )}
        >
          <Download className="w-4 h-4" />
          {t('PLAYER.DOWNLOAD_ARCHIVE')}
        </button>
      </div>

      {/* File listing */}
      <div className="flex-1 overflow-auto" role="tree">
        {contents.map((entry) => (
          <ArchiveEntryRow key={entry.path} entry={entry} depth={0} />
        ))}
      </div>

      {/* Footer */}
      <div
        className={clsx(
          'px-4 py-2 text-xs',
          'bg-surface border-t border-border text-text-secondary'
        )}
      >
        {t('PLAYER.ARCHIVE_SIZE', { size: formatFileSize(asset.size) })}
      </div>
    </div>
  );
}
