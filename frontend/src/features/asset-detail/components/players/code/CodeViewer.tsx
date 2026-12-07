/**
 * CodeViewer Component
 *
 * Code viewer with syntax highlighting based on file extension.
 * Uses a simple syntax highlighting approach without heavy dependencies.
 *
 * @requirements 3.8
 */

import { useState, useEffect } from 'react';
import { clsx } from 'clsx';
import { Copy, Check, Loader2 } from 'lucide-react';
import { useI18n } from '@/i18n';
import { logger } from '@/utils/logger';
import type { PlayerProps } from '../../../types/player.types';

// Language detection based on file extension
function getLanguageFromFilename(filename: string): string {
  const ext = filename.split('.').pop()?.toLowerCase() || '';
  const languageMap: Record<string, string> = {
    js: 'javascript',
    jsx: 'javascript',
    ts: 'typescript',
    tsx: 'typescript',
    py: 'python',
    rb: 'ruby',
    java: 'java',
    cpp: 'cpp',
    c: 'c',
    h: 'c',
    hpp: 'cpp',
    cs: 'csharp',
    go: 'go',
    rs: 'rust',
    php: 'php',
    swift: 'swift',
    kt: 'kotlin',
    scala: 'scala',
    html: 'html',
    htm: 'html',
    css: 'css',
    scss: 'scss',
    sass: 'sass',
    less: 'less',
    json: 'json',
    xml: 'xml',
    yaml: 'yaml',
    yml: 'yaml',
    md: 'markdown',
    sql: 'sql',
    sh: 'bash',
    bash: 'bash',
    zsh: 'bash',
    ps1: 'powershell',
    dockerfile: 'dockerfile',
    makefile: 'makefile',
  };
  return languageMap[ext] || 'plaintext';
}

// Token types for syntax highlighting
type TokenType = 'keyword' | 'string' | 'comment' | 'number' | 'text';

interface Token {
  type: TokenType;
  value: string;
}

// Keywords for different languages
const KEYWORDS: Record<string, string[]> = {
  javascript: [
    'const',
    'let',
    'var',
    'function',
    'return',
    'if',
    'else',
    'for',
    'while',
    'class',
    'import',
    'export',
    'from',
    'async',
    'await',
    'try',
    'catch',
    'throw',
    'new',
    'this',
    'true',
    'false',
    'null',
    'undefined',
  ],
  typescript: [
    'const',
    'let',
    'var',
    'function',
    'return',
    'if',
    'else',
    'for',
    'while',
    'class',
    'import',
    'export',
    'from',
    'async',
    'await',
    'try',
    'catch',
    'throw',
    'new',
    'this',
    'true',
    'false',
    'null',
    'undefined',
    'interface',
    'type',
    'enum',
    'implements',
    'extends',
  ],
  python: [
    'def',
    'class',
    'return',
    'if',
    'elif',
    'else',
    'for',
    'while',
    'import',
    'from',
    'as',
    'try',
    'except',
    'raise',
    'with',
    'True',
    'False',
    'None',
    'and',
    'or',
    'not',
    'in',
    'is',
    'lambda',
    'yield',
    'async',
    'await',
  ],
  json: [],
};

// Token class names for styling (using Tailwind classes directly is safe)
const TOKEN_CLASSES: Record<TokenType, string> = {
  keyword: 'text-secondary font-medium',
  string: 'text-status-success-text',
  comment: 'text-text-secondary italic',
  number: 'text-status-warning-text',
  text: '',
};

/**
 * Tokenize a line of code for safe rendering
 * Returns an array of tokens that can be rendered as React elements
 */
function tokenizeLine(line: string, language: string): Token[] {
  const keywords = KEYWORDS[language] || [];
  const tokens: Token[] = [];
  let remaining = line;

  while (remaining.length > 0) {
    // Check for single-line comments
    const commentMatch = remaining.match(/^(\/\/.*|#.*)/);
    if (commentMatch) {
      tokens.push({ type: 'comment', value: commentMatch[0] });
      remaining = remaining.slice(commentMatch[0].length);
      continue;
    }

    // Check for strings
    const stringMatch = remaining.match(/^(["'`])(?:(?!\1)[^\\]|\\.)*\1/);
    if (stringMatch) {
      tokens.push({ type: 'string', value: stringMatch[0] });
      remaining = remaining.slice(stringMatch[0].length);
      continue;
    }

    // Check for numbers
    const numberMatch = remaining.match(/^\b\d+\.?\d*\b/);
    if (numberMatch) {
      tokens.push({ type: 'number', value: numberMatch[0] });
      remaining = remaining.slice(numberMatch[0].length);
      continue;
    }

    // Check for keywords
    if (keywords.length > 0) {
      const keywordRegex = new RegExp(`^\\b(${keywords.join('|')})\\b`);
      const keywordMatch = remaining.match(keywordRegex);
      if (keywordMatch) {
        tokens.push({ type: 'keyword', value: keywordMatch[0] });
        remaining = remaining.slice(keywordMatch[0].length);
        continue;
      }
    }

    // Check for word boundaries to collect plain text efficiently
    const wordMatch = remaining.match(/^[a-zA-Z_][a-zA-Z0-9_]*/);
    if (wordMatch) {
      tokens.push({ type: 'text', value: wordMatch[0] });
      remaining = remaining.slice(wordMatch[0].length);
      continue;
    }

    // Take one character as plain text
    tokens.push({ type: 'text', value: remaining[0] });
    remaining = remaining.slice(1);
  }

  return tokens;
}

/**
 * Render a line of code as React elements (safe - no dangerouslySetInnerHTML)
 */
function CodeLine({
  line,
  language,
  lineNumber,
}: {
  line: string;
  language: string;
  lineNumber: number;
}) {
  const tokens = tokenizeLine(line, language);

  return (
    <div className="leading-6">
      {tokens.map((token, index) => (
        <span key={`${lineNumber}-${index}`} className={TOKEN_CLASSES[token.type]}>
          {token.value}
        </span>
      ))}
      {tokens.length === 0 && '\u00A0'} {/* Non-breaking space for empty lines */}
    </div>
  );
}

export default function CodeViewer({ asset, className }: PlayerProps) {
  const { t } = useI18n(['assets']);
  const [code, setCode] = useState<string>('');
  const [isLoading, setIsLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [copied, setCopied] = useState(false);

  const language = getLanguageFromFilename(asset.name);

  // Fetch code content
  useEffect(() => {
    let mounted = true;

    const fetchCode = async () => {
      // No playable URL — a timed_text/code asset whose bytes only exist at a
      // connector location has no managed proxy to fetch. fetch('') would GET
      // the SPA's own index.html and "render" it as code, which is worse than
      // an honest error.
      if (!asset.url) {
        setError(t('PLAYER.NO_PREVIEWABLE_FILE'));
        setIsLoading(false);
        return;
      }

      try {
        setIsLoading(true);
        setError(null);

        const response = await fetch(asset.url);
        if (!response.ok) {
          throw new Error(`Failed to fetch: ${response.statusText}`);
        }

        const text = await response.text();
        if (mounted) {
          setCode(text);
          setIsLoading(false);
        }
      } catch (err) {
        if (mounted) {
          setError(err instanceof Error ? err.message : 'Failed to load file');
          setIsLoading(false);
        }
      }
    };

    fetchCode();

    return () => {
      mounted = false;
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps -- t is stable per locale; refetch on URL change only
  }, [asset.url]);

  // Copy to clipboard
  const handleCopy = async () => {
    try {
      await navigator.clipboard.writeText(code);
      setCopied(true);
      setTimeout(() => setCopied(false), 2000);
    } catch {
      logger.error('[CodeViewer] Failed to copy');
    }
  };

  if (error) {
    return (
      <div
        className={clsx(
          'flex flex-col items-center justify-center h-full p-8',
          'bg-status-error-bg',
          className
        )}
      >
        <p className="text-status-error-text mb-2">{t('PLAYER.FAILED_TO_LOAD_FILE')}</p>
        <p className="text-sm text-text-secondary">{error}</p>
      </div>
    );
  }

  if (isLoading) {
    return (
      <div className={clsx('flex items-center justify-center h-full', 'bg-surface', className)}>
        <Loader2 className="w-8 h-8 animate-spin text-text-secondary" />
      </div>
    );
  }

  const lines = code.split('\n');

  return (
    <div
      className={clsx(
        'relative flex flex-col h-full',
        'rounded-b-xl overflow-hidden',
        'bg-surface',
        className
      )}
    >
      {/* Header */}
      <div
        className={clsx(
          'flex items-center justify-between px-4 py-2',
          'bg-surface border-b border-border'
        )}
      >
        <div className="flex items-center gap-2">
          <span className="text-sm font-medium text-text">{asset.name}</span>
          <span
            className={clsx('px-2 py-0.5 text-xs rounded', 'bg-overlay-light text-text-secondary')}
          >
            {language}
          </span>
        </div>

        <button
          type="button"
          onClick={handleCopy}
          className={clsx(
            'flex items-center gap-1 px-3 py-1.5 rounded-lg text-sm',
            'transition-colors duration-150',
            'focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-primary',
            'hover:bg-overlay-light text-text-secondary'
          )}
          aria-label={copied ? t('PLAYER.COPIED') : t('PLAYER.COPY_CODE')}
        >
          {copied ? (
            <>
              <Check className="w-4 h-4 text-success" />
              {t('PLAYER.COPIED')}
            </>
          ) : (
            <>
              <Copy className="w-4 h-4" />
              {t('PLAYER.COPY')}
            </>
          )}
        </button>
      </div>

      {/* Code content */}
      <div className="flex-1 overflow-auto">
        <div className="flex min-w-max">
          {/* Line numbers */}
          <div
            className={clsx(
              'flex-shrink-0 py-4 pr-4 text-right select-none',
              'bg-surface/50 text-text-secondary'
            )}
          >
            {lines.map((_, index) => (
              <div key={index} className="px-4 text-sm font-mono leading-6">
                {index + 1}
              </div>
            ))}
          </div>

          {/* Code - using React elements instead of dangerouslySetInnerHTML for XSS safety */}
          <pre
            className={clsx('flex-1 py-4 px-4 overflow-x-auto', 'text-sm font-mono', 'text-text')}
          >
            {lines.map((line, index) => (
              <CodeLine key={index} line={line} language={language} lineNumber={index} />
            ))}
          </pre>
        </div>
      </div>

      {/* Footer */}
      <div
        className={clsx(
          'flex items-center justify-between px-4 py-2 text-xs',
          'bg-surface border-t border-border text-text-secondary'
        )}
      >
        <span>{t('PLAYER.LINES_COUNT', { count: lines.length })}</span>
        <span>{t('PLAYER.CHARS_COUNT', { count: code.length })}</span>
      </div>
    </div>
  );
}
