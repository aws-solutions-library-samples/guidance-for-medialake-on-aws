/**
 * The storage URI of one object a connector reaches, for the registration and trace
 * lookups (`s3://<bucket>/<key>`).
 *
 * The explorer is still S3's (it is offered by the `browse` capability, which only S3
 * declares), so this is the one place outside it that reads an S3 setting
 * (`config.bucketName`). A connector with no bucket setting, or a value that already is
 * a URI, passes through unchanged.
 */

import type { Connector } from '../../types';

export function objectStorageUri(connector: Pick<Connector, 'config'>, keyOrUri: string): string {
  if (/^[a-z][a-z0-9+.-]*:\/\//i.test(keyOrUri)) return keyOrUri;
  const bucket = connector.config?.bucketName;
  return typeof bucket === 'string' && bucket ? `s3://${bucket}/${keyOrUri}` : keyOrUri;
}
