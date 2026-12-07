/**
 * shared/imaging/crop-select — public API.
 *
 * react-easy-crop wrapper (rect adapter today; the avatar/cover export
 * adapter lands with the app-media phase). No viewer-* or image-adjust
 * imports.
 */

export { CropSelect, type CropSelectProps } from './CropSelect';
export { toMasterRect, type PixelRect } from './rect';
