import type { Preview } from '@storybook/react';
import React, { useEffect } from 'react';
import { ThemeProvider } from '../src/contexts/ThemeContext';
import { useThemeActions } from '../src/stores/themeStore';
import { BUILT_IN_THEME_IDS } from '../src/config/theme-types';
import type { BuiltInThemeId, ColorMode } from '../src/config/theme-types';
import '../src/index.css';

/**
 * Pushes the toolbar's theme/mode/visualMode globals into the Zustand theme
 * store. ThemeProvider only subscribes to the store (it accepts no props),
 * so without this the toolbar was inert — all themes selectable, none
 * actually applied.
 */
function StoryThemeSync({
  theme,
  mode,
  reduceEffects,
}: {
  theme: BuiltInThemeId;
  mode: ColorMode;
  reduceEffects: boolean;
}) {
  const { selectBuiltInTheme, setColorMode, setReduceEffects } = useThemeActions();

  useEffect(() => {
    selectBuiltInTheme(theme);
  }, [theme, selectBuiltInTheme]);

  useEffect(() => {
    setColorMode(mode);
  }, [mode, setColorMode]);

  useEffect(() => {
    setReduceEffects(reduceEffects);
  }, [reduceEffects, setReduceEffects]);

  return null;
}

const preview: Preview = {
  parameters: {
    controls: {
      matchers: {
        color: /(background|color)$/i,
        date: /Date$/i,
      },
    },
    backgrounds: {
      default: 'dark',
      values: [
        { name: 'dark', value: '#0a0a0a' },
        { name: 'light', value: '#ffffff' },
      ],
    },
  },
  globalTypes: {
    theme: {
      description: 'Theme for components',
      defaultValue: 'aurora',
      toolbar: {
        title: 'Theme',
        icon: 'paintbrush',
        // Derived from the registry — a hand-maintained copy silently
        // dropped newly added themes from the toolbar.
        items: [...BUILT_IN_THEME_IDS],
        dynamicTitle: true,
      },
    },
    mode: {
      description: 'Color mode',
      defaultValue: 'dark',
      toolbar: {
        title: 'Mode',
        icon: 'circlehollow',
        items: ['light', 'dark'],
        dynamicTitle: true,
      },
    },
    reduceEffects: {
      description: 'Reduce effects (flatter surfaces, less blur)',
      defaultValue: 'off',
      toolbar: {
        title: 'Effects',
        icon: 'mirror',
        items: [
          { value: 'off', title: 'Full effects' },
          { value: 'on', title: 'Reduced effects' },
        ],
        dynamicTitle: true,
      },
    },
  },
  decorators: [
    (Story, context) => {
      const theme = (context.globals.theme || 'aurora') as BuiltInThemeId;
      const mode = (context.globals.mode || 'dark') as ColorMode;
      const reduceEffects = context.globals.reduceEffects === 'on';

      return (
        <ThemeProvider>
          <StoryThemeSync theme={theme} mode={mode} reduceEffects={reduceEffects} />
          {/* The 'solid' class follows the RESOLVED surface tier and is set
              on <html> by ThemeProvider — only color mode is mirrored here. */}
          <div className={mode === 'dark' ? 'dark' : 'light'}>
            <Story />
          </div>
        </ThemeProvider>
      );
    },
  ],
};

export default preview;
