/** Types for generate-player-light-icons.mjs, imported by its guard test. */
export declare const LIBRARY_CSS: string;
export declare const OUTPUT_CSS: string;
export declare const ICON_CLASSES: readonly string[];
export declare function readDefaultIcons(
  libraryCss: string
): { cls: string; variable: string; uri: string }[];
export declare function renderLightIconsCss(libraryCss: string): string;
