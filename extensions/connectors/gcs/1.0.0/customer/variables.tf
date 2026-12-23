variable "medialake_setup" {
  description = "One value from Media Lake: base64 of a JSON document with the keys aws_account_id, aws_role_name, endpoint_url, bucket_name, connector_short_id, project_id. Copy it whole from the Media Lake setup screen."
  type        = string

  validation {
    condition     = can(base64decode(var.medialake_setup))
    error_message = "medialake_setup is not valid base64. Copy the whole value from the Media Lake setup screen; it may have been cut short."
  }

  validation {
    condition     = can(jsondecode(base64decode(var.medialake_setup)))
    error_message = "medialake_setup decodes, but the result is not JSON. Copy the whole value from the Media Lake setup screen; it may have been cut short."
  }

  validation {
    condition = (
      can(jsondecode(base64decode(var.medialake_setup))) &&
      alltrue([
        for k in ["aws_account_id", "aws_role_name", "endpoint_url", "bucket_name", "connector_short_id", "project_id"] :
        can(lookup(jsondecode(base64decode(var.medialake_setup)), k))
      ])
    )
    error_message = "medialake_setup is missing one of these keys: aws_account_id, aws_role_name, endpoint_url, bucket_name, connector_short_id, project_id. Copy the whole value again from the Media Lake setup screen."
  }
}
