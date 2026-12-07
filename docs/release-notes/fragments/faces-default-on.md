- **entities:** Face recognition is now on by default for every tenant. A tenant that never
  stored the face switch behaves as `persistent` (still inside the deployment's `faces.enabled`
  and `faces.enrollment_enabled` flags), so new environments and tenants get faces without an
  API call. A tenant that stored `off` stays off, and `PUT /entities/settings/faces` still
  accepts `off`.
