- **infra:** When `config_bucket` is set, a deploy now stops if the bucket cannot be read.
  Before, an access error or expired credentials looked the same as a missing file, so
  the deploy went ahead without the bucket's settings. A file that is truly missing is
  still skipped, as before.
