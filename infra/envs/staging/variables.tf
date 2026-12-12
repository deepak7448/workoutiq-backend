variable "api_domain" {
  type = string
}

variable "media_domain" {
  type = string
}

variable "admin_origin" {
  type = string
}

variable "app_public_url" {
  type    = string
  default = ""
}

variable "smtp_host" {
  type = string
}

variable "smtp_from" {
  type = string
}

variable "alarm_email" {
  type = string
}

variable "provided_secret_keys" {
  type    = list(string)
  default = ["SMTP_USERNAME", "SMTP_PASSWORD", "SENTRY_DSN"]
}

variable "extra_environment" {
  type    = map(string)
  default = {}
}
