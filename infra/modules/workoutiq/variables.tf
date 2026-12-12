variable "env" {
  description = "staging or prod"
  type        = string
  validation {
    condition     = contains(["staging", "prod"], var.env)
    error_message = "env is staging or prod"
  }
}

variable "api_domain" {
  description = "The API's host name, e.g. api.example.com (its DNS record and certificate check: docs/DEPLOY.md)"
  type        = string
}

variable "media_domain" {
  description = "The catalogue media CDN's host name, e.g. media.example.com (its certificate check: docs/DEPLOY.md)"
  type        = string
}

variable "admin_origin" {
  description = "The admin web app's origin (CORS, and the private bucket's CORS for its uploads)"
  type        = string
  validation {
    condition     = startswith(var.admin_origin, "https://")
    error_message = "admin_origin is an https:// origin (the API refuses anything else in staging and prod)"
  }
}

variable "app_public_url" {
  description = "Optional https:// URL for the button in emails; empty = no button"
  type        = string
  default     = ""
}

variable "smtp_host" {
  type = string
}

variable "smtp_from" {
  description = "e.g. workoutIQ <no-reply@example.com>"
  type        = string
}

variable "alarm_email" {
  description = "Where alarms go (confirm the SNS email after the first apply)"
  type        = string
}

variable "provided_secret_keys" {
  description = "Keys of the <name>/provided secret (filled by hand, docs/DEPLOY.md) given to the API and workers"
  type        = list(string)
  default     = ["SMTP_USERNAME", "SMTP_PASSWORD", "SENTRY_DSN"]
}

variable "extra_environment" {
  description = "More plain settings for the API and workers, e.g. AI_MODEL, PLAY_PACKAGE_NAME, APPSTORE_BUNDLE_ID"
  type        = map(string)
  default     = {}
}

variable "image_tag" {
  description = "Only for the first apply; every deploy registers new task definitions with the git SHA"
  type        = string
  default     = "bootstrap"
}

variable "vpc_cidr" {
  type    = string
  default = "10.20.0.0/16"
}

# --- sizes ---

variable "db_instance_class" {
  type = string
}

variable "db_allocated_gb" {
  type = number
}

variable "db_multi_az" {
  type = bool
}

variable "redis_node_type" {
  type = string
}

variable "redis_replicas" {
  description = "Read replicas per Redis (0 = one node; 1 or more turns on automatic failover)"
  type        = number
}

variable "api_count" {
  type = number
}

variable "api_cpu" {
  type = number
}

variable "api_memory" {
  type = number
}

variable "deletion_protection" {
  description = "On in prod: the database and load balancer can't be deleted by an apply"
  type        = bool
}
