- **infra:** The app-wide CloudFront context values `-c custom_domain_name`, `-c hosted_zone_id`,
  `-c hosted_zone_name`, `-c certificate_arn` and `-c web_acl_arn` are removed. Passing one now
  fails the synth and names the setting to use. Set `cloudfront.custom_domain` and
  `cloudfront.waf.web_acl_arn` per environment in `deploy-config.yaml` instead.
