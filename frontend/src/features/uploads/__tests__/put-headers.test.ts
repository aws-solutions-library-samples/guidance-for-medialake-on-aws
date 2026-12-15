import { describe, expect, it } from 'vitest';
import { putHeaders } from '../config/put-headers';

describe('putHeaders', () => {
  it('sends the signed x-amz-tagging header the server returned, unchanged', () => {
    const tagging = 'medialake-upload-session=up-1&medialake-uploaded-by=u-1';
    const headers = putHeaders('video/mp4', {
      'Content-Type': 'video/mp4',
      'Content-Length': '10',
      'x-amz-tagging': tagging,
    });
    expect(headers['x-amz-tagging']).toBe(tagging);
    expect(headers['Content-Length']).toBe('10');
  });

  it('lets the server value of a header win over the default', () => {
    expect(putHeaders('video/mp4', { 'Content-Type': 'video/x-custom' })['Content-Type']).toBe(
      'video/x-custom'
    );
  });

  it('works when the server returns no headers', () => {
    expect(putHeaders('image/png', undefined)).toEqual({ 'Content-Type': 'image/png' });
  });
});
