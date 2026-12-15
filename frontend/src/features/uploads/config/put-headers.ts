/**
 * Headers for the single-part presigned PUT.
 *
 * The server signs `x-amz-tagging` (the upload's provenance tags) and Content-Length
 * into the URL, so S3 refuses the PUT unless the browser sends exactly what the server
 * returned. `Content-Type` is only a default: the server's value wins. Every header
 * the server returns is forwarded untouched, so a new signed header needs no client
 * change.
 */
export function putHeaders(
  fileType: string,
  signed: Record<string, string> | undefined
): Record<string, string> {
  return { 'Content-Type': fileType, ...signed };
}
