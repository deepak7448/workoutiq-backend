# Two secrets per environment, read by the tasks at start (never in an image, a file or a log):
# - `<name>/generated`: made here (database and Redis URLs, JWT key, OTP pepper, log salt, the three database
#   roles' passwords). They live in the state too, so the state bucket is private, encrypted, TLS-only and
#   readable by the admin role only (docs/DEPLOY.md step 2). Write-only arguments, which would keep them out
#   of the state, need OpenTofu 1.11; this code targets 1.10 (pending.md).
# - `<name>/provided`: filled by hand (SMTP login, Sentry DSN, later the AI and store keys; docs/DEPLOY.md).
# The RDS admin password is RDS' own secret; only the one-off roles task reads it.

resource "random_password" "generated" {
  for_each = toset(["jwt_key", "otp_pepper", "log_hash_salt", "db_owner", "db_app", "db_backup"])
  length   = 48
  special  = false # they go into URLs and JSON unescaped
}

locals {
  db_host = aws_db_instance.main.address
  # ssl=verify-full (asyncpg's name for sslmode): the server's certificate and name are checked against the
  # RDS CA bundle in the image (PGSSLROOTCERT). RDS refuses connections without TLS (rds.force_ssl).
  db_url = {
    for role in ["owner", "app"] :
    role => "postgresql+asyncpg://workoutiq_${role}:${random_password.generated["db_${role}"].result}@${local.db_host}:5432/workoutiq?ssl=verify-full"
  }
  redis_url = {
    for name, group in aws_elasticache_replication_group.redis :
    name => "rediss://:${random_password.redis[name].result}@${group.primary_endpoint_address}:6379/0"
  }
}

resource "aws_secretsmanager_secret" "generated" {
  name                    = "${local.name}/generated"
  recovery_window_in_days = 7
}

resource "aws_secretsmanager_secret_version" "generated" {
  secret_id = aws_secretsmanager_secret.generated.id
  secret_string = jsonencode({
    DATABASE_URL           = local.db_url["app"]
    MIGRATION_DATABASE_URL = local.db_url["owner"]
    REDIS_URL              = local.redis_url["main"]
    CACHE_REDIS_URL        = local.redis_url["cache"]
    JWT_KEYS               = jsonencode([{ kid = "k1", secret = random_password.generated["jwt_key"].result }])
    OTP_PEPPER             = random_password.generated["otp_pepper"].result
    LOG_HASH_SALT          = random_password.generated["log_hash_salt"].result
    DB_OWNER_PASSWORD      = random_password.generated["db_owner"].result
    DB_APP_PASSWORD        = random_password.generated["db_app"].result
    DB_BACKUP_PASSWORD     = random_password.generated["db_backup"].result
  })
}

resource "aws_secretsmanager_secret" "provided" {
  name                    = "${local.name}/provided"
  recovery_window_in_days = 7
}

locals {
  generated = aws_secretsmanager_secret.generated.arn
  provided  = aws_secretsmanager_secret.provided.arn
  rds_admin = aws_db_instance.main.master_user_secret[0].secret_arn

  # What the API and workers read; `DATABASE_URL` is the app role's.
  app_secrets = concat(
    [for key in ["DATABASE_URL", "REDIS_URL", "CACHE_REDIS_URL", "JWT_KEYS", "OTP_PEPPER", "LOG_HASH_SALT"] :
    { name = key, valueFrom = "${local.generated}:${key}::" }],
    [for key in var.provided_secret_keys : { name = key, valueFrom = "${local.provided}:${key}::" }],
  )
  # The migration task: the same, but as the owner role.
  owner_secrets = [
    for secret in local.app_secrets :
    secret.name == "DATABASE_URL" ? { name = "DATABASE_URL", valueFrom = "${local.generated}:MIGRATION_DATABASE_URL::" } : secret
  ]
  # The one-off roles task (scripts/db_roles.py create).
  roles_secrets = [
    { name = "DB_ADMIN_USER", valueFrom = "${local.rds_admin}:username::" },
    { name = "DB_ADMIN_PASSWORD", valueFrom = "${local.rds_admin}:password::" },
    { name = "DB_OWNER_PASSWORD", valueFrom = "${local.generated}:DB_OWNER_PASSWORD::" },
    { name = "DB_APP_PASSWORD", valueFrom = "${local.generated}:DB_APP_PASSWORD::" },
    { name = "DB_BACKUP_PASSWORD", valueFrom = "${local.generated}:DB_BACKUP_PASSWORD::" },
  ]
}
