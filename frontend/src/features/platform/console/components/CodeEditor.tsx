/**
 * CodeEditor — thin Monaco wrapper with theme + sensible console defaults.
 */

import Editor from '@monaco-editor/react';
import { clsx } from 'clsx';
import { useEffectiveTheme } from '@/stores/themeStore';
import '../lib/monacoSetup';

export interface CodeEditorProps {
  value: string;
  onChange?: (value: string) => void;
  language?: string;
  height?: number;
  readOnly?: boolean;
  ariaLabel?: string;
  className?: string;
}

export function CodeEditor({
  value,
  onChange,
  language = 'json',
  height = 160,
  readOnly = false,
  ariaLabel,
  className,
}: CodeEditorProps) {
  const effectiveTheme = useEffectiveTheme();
  const monacoTheme = effectiveTheme?.colorMode === 'light' ? 'vs' : 'vs-dark';

  return (
    // No aria-label on the wrapper: a roleless div's label never reaches assistive
    // tech, so it silently did nothing. Monaco names its own textarea instead.
    <div className={clsx('overflow-hidden rounded-lg border border-surface-border', className)}>
      <Editor
        height={height}
        language={language}
        theme={monacoTheme}
        value={value}
        onChange={(next) => onChange?.(next ?? '')}
        options={{
          readOnly,
          ariaLabel,
          minimap: { enabled: false },
          fontSize: 13,
          scrollBeyondLastLine: false,
          automaticLayout: true,
          wordWrap: 'on',
          lineNumbers: 'on',
          tabSize: 2,
          renderLineHighlight: 'none',
          padding: { top: 8, bottom: 8 },
          scrollbar: { alwaysConsumeMouseWheel: false },
        }}
      />
    </div>
  );
}
