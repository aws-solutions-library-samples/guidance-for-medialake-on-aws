/**
 * Extension → MIME resolution tests.
 *
 * Browsers leave `File.type` empty for professional media formats, which used to
 * make them unselectable in the uploader even though the pipeline can process them.
 */

import { describe, expect, it } from 'vitest';

import {
  EXTENSION_FILE_TYPES,
  EXTENSION_MIME_TYPES,
  fileExtension,
  resolveFileType,
} from '../config/mime-types';
import { ASSET_UPLOAD_CONFIG, validateFile } from '../config/upload-configs';

const ONE_MB = 1024 * 1024;

describe('fileExtension', () => {
  it('extracts a lowercase extension', () => {
    expect(fileExtension('plate.EXR')).toBe('exr');
    expect(fileExtension('a/b/c/shot.cr3')).toBe('cr3');
  });

  it('handles multiple dots', () => {
    expect(fileExtension('shot.v003.exr')).toBe('exr');
  });

  it('returns empty for no extension', () => {
    expect(fileExtension('noextension')).toBe('');
    expect(fileExtension('trailing.')).toBe('');
    expect(fileExtension('.hiddenfile')).toBe('');
  });
});

describe('resolveFileType', () => {
  it.each([
    ['plate.exr', 'image/x-exr'],
    ['stereo.sxr', 'image/x-exr'],
    ['scan.dpx', 'image/x-dpx'],
    ['probe.hdr', 'image/vnd.radiance'],
    ['art.tga', 'image/x-tga'],
    ['frame.jp2', 'image/jp2'],
    ['photo.jxl', 'image/jxl'],
    ['shot.cr3', 'image/x-canon-cr3'],
    ['shot.rwl', 'image/x-leica-rwl'],
    ['depth.pfm', 'image/x-portable-floatmap'],
    ['poster.psd', 'image/vnd.adobe.photoshop'],
  ])('resolves %s from the extension when the browser gives no type', (name, expected) => {
    expect(resolveFileType({ name, type: '' })).toBe(expected);
  });

  it('claims .psb (Photoshop Big, decoded via psd-tools)', () => {
    expect(resolveFileType({ name: 'huge.psb', type: '' })).toBe('image/vnd.adobe.photoshop');
  });

  it('treats octet-stream as unknown', () => {
    expect(resolveFileType({ name: 'plate.exr', type: 'application/octet-stream' })).toBe(
      'image/x-exr'
    );
    expect(resolveFileType({ name: 'plate.exr', type: 'binary/octet-stream' })).toBe('image/x-exr');
  });

  it('never overrides a type the browser did supply', () => {
    expect(resolveFileType({ name: 'plate.exr', type: 'image/tiff' })).toBe('image/tiff');
    expect(resolveFileType({ name: 'photo.jpg', type: 'image/jpeg' })).toBe('image/jpeg');
  });

  it('lowercases and trims the reported type', () => {
    expect(resolveFileType({ name: 'photo.jpg', type: '  IMAGE/JPEG ' })).toBe('image/jpeg');
  });

  it('falls back to octet-stream for unknown extensions', () => {
    expect(resolveFileType({ name: 'mystery.zzz', type: '' })).toBe('application/octet-stream');
  });

  it('tolerates a missing type field', () => {
    expect(resolveFileType({ name: 'plate.exr' })).toBe('image/x-exr');
  });

  it('does not claim ambiguous extensions', () => {
    for (const name of ['dump.raw', 'old.pic', 'scan.cin', 'data.rgb', 'mask.bw']) {
      expect(resolveFileType({ name, type: '' })).toBe('application/octet-stream');
    }
  });
});

describe('EXTENSION_FILE_TYPES', () => {
  it('produces dot-prefixed entries for Uppy', () => {
    expect(EXTENSION_FILE_TYPES).toContain('.exr');
    expect(EXTENSION_FILE_TYPES).toContain('.cr3');
    expect(EXTENSION_FILE_TYPES.length).toBe(Object.keys(EXTENSION_MIME_TYPES).length);
    for (const entry of EXTENSION_FILE_TYPES) {
      expect(entry.startsWith('.')).toBe(true);
    }
  });

  it('maps every extension to an image type', () => {
    for (const mime of Object.values(EXTENSION_MIME_TYPES)) {
      expect(mime.startsWith('image/')).toBe(true);
    }
  });
});

describe('validateFile with untyped professional formats', () => {
  it.each(['plate.exr', 'scan.dpx', 'probe.hdr', 'art.tga', 'shot.cr3', 'photo.jxl'])(
    'accepts %s despite an empty browser type',
    (name) => {
      expect(validateFile({ name, type: '', size: ONE_MB }, ASSET_UPLOAD_CONFIG)).toBeNull();
    }
  );

  it('still accepts ordinary media', () => {
    expect(
      validateFile({ name: 'photo.jpg', type: 'image/jpeg', size: ONE_MB }, ASSET_UPLOAD_CONFIG)
    ).toBeNull();
    expect(
      validateFile({ name: 'clip.mp4', type: 'video/mp4', size: ONE_MB }, ASSET_UPLOAD_CONFIG)
    ).toBeNull();
  });

  it('still rejects non-media', () => {
    expect(
      validateFile(
        { name: 'notes.pdf', type: 'application/pdf', size: ONE_MB },
        ASSET_UPLOAD_CONFIG
      )
    ).toMatch(/not allowed/);
  });

  it('does not become a blanket octet-stream allow', () => {
    expect(
      validateFile(
        { name: 'mystery.zzz', type: 'application/octet-stream', size: ONE_MB },
        ASSET_UPLOAD_CONFIG
      )
    ).toMatch(/not allowed/);
  });

  it('still enforces size limits', () => {
    expect(validateFile({ name: 'plate.exr', type: '', size: 0 }, ASSET_UPLOAD_CONFIG)).toMatch(
      /empty/
    );
    expect(
      validateFile(
        { name: 'plate.exr', type: '', size: ASSET_UPLOAD_CONFIG.maxFileSize + 1 },
        ASSET_UPLOAD_CONFIG
      )
    ).toMatch(/exceeds maximum size/);
  });
});
